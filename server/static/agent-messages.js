(() => {
  const $ = (id) => document.getElementById(id);
  if (!$('tab-agent')) return;
  const profileId = document.documentElement.dataset.profileId;
  const labels = { normal: 'Обычный', high: 'Важный', urgent: 'Срочный' };
  const status = $('agentMessageStatus');
  let revision = null;
  let offset = 0;
  let requestNumber = 0;
  let busy = false;

  async function api(url, body) {
    const response = await fetch(url, {
      method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-Profile-ID': profileId },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await response.json();
    if (response.status === 401 || data.code === 'profile_changed') {
      window.location.replace('/login');
      throw new Error('Выберите профиль');
    }
    if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось выполнить действие');
    return data;
  }

  function content(message) {
    return (message.blocks || []).map((block) => {
      let lines = [];
      if (block.title) lines.push(block.title);
      if (block.text) lines.push(block.text);
      for (const item of block.items || []) {
        if (typeof item === 'string') lines.push('• ' + item);
        else if ('value' in item) lines.push(`${item.label}: ${item.value}`);
        else lines.push(`${item.done ? '☑' : '☐'} ${item.text}`);
      }
      if (block.headers) lines.push(block.headers.join(' | '));
      for (const row of block.rows || []) lines.push(row.join(' | '));
      return lines.join('\n');
    }).join('\n\n');
  }

  function card(message, opened) {
    const box = document.createElement('details');
    box.className = 'agent-message';
    box.dataset.id = message.id;
    box.dataset.priority = message.priority;
    box.open = opened;
    const title = document.createElement('summary');
    title.textContent = message.title;
    const meta = document.createElement('div');
    meta.className = 'agent-message-meta';
    const date = new Date(message.created_at * 1000).toLocaleString('ru-RU');
    const ending = message.status === 'archived' ? (message.archive_reason === 'expired' ? ' · Срок показа завершён' : ' · Прочитано') : '';
    meta.textContent = `${labels[message.priority]} · ${message.source} · ${date}${ending}`;
    const text = document.createElement('div');
    text.className = 'agent-message-content';
    text.textContent = [message.subtitle, content(message), message.footer_note].filter(Boolean).join('\n\n');
    const actions = document.createElement('div');
    actions.className = 'agent-toolbar';
    const show = document.createElement('button');
    show.type = 'button'; show.className = 'btn btn-secondary';
    show.textContent = message.status === 'archived' ? 'Показать снова' : 'Показать';
    show.onclick = () => act(message.id, 'show');
    actions.append(show);
    if (message.status !== 'archived') {
      const done = document.createElement('button');
      done.type = 'button'; done.className = 'btn btn-primary';
      done.textContent = message.status === 'active' ? 'Прочитано' : 'В историю';
      done.onclick = () => act(message.id, 'acknowledge');
      actions.append(done);
    }
    box.append(title, meta, text, actions);
    return box;
  }

  function fill(id, messages, active = false) {
    const target = $(id);
    const opened = new Set(Array.from(target.querySelectorAll('details[open]'), (x) => x.dataset.id));
    target.replaceChildren();
    if (!messages.length) {
      const empty = document.createElement('div'); empty.className = 'agent-empty';
      empty.textContent = id === 'agentHistory' ? 'Здесь сохраняются прочитанные сообщения.' : 'Новых сообщений нет.';
      target.append(empty);
    }
    for (const message of messages) target.append(card(message, active || opened.has(message.id)));
  }

  async function load() {
    const number = ++requestNumber;
    try {
      const data = await api(`/api/agent/messages?offset=${offset}&limit=20`);
      if (number !== requestNumber) return;
      if (offset && offset >= data.history_total) { offset = 0; return load(); }
      revision = data.revision;
      fill('agentCurrent', data.active ? [data.active] : [], true);
      fill('agentQueue', data.queued);
      fill('agentHistory', data.history);
      $('agentQueueHeading').textContent = `Очередь · ${data.queued.length}`;
      $('agentHistoryHeading').textContent = `История · ${data.history_total}`;
      $('agentHistoryPrev').disabled = offset === 0;
      $('agentHistoryNext').disabled = offset + 20 >= data.history_total;
    } catch (error) {
      status.textContent = error.message; status.dataset.error = 'true';
    }
  }

  async function perform(operation, success) {
    if (busy) return;
    busy = true;
    status.dataset.error = 'false'; status.textContent = 'Сохраняю…';
    try { await operation(); await load(); status.textContent = success; }
    catch (error) { status.textContent = error.message; status.dataset.error = 'true'; }
    finally { busy = false; }
  }

  function act(id, action) {
    return perform(() => api(`/api/agent/messages/${encodeURIComponent(id)}/${action}`, {}),
      action === 'show' ? 'Карточка открыта. Остальные сообщения сохранены в очереди.' : 'Сообщение сохранено в истории.');
  }

  $('btnOpenAgent').onclick = () => perform(() => api('/api/mode', { mode: 'agent', source: 'web:agent' }), 'Экран «Агент» открыт.');
  $('btnReloadAgent').onclick = load;
  $('agentHistoryPrev').onclick = () => { offset = Math.max(0, offset - 20); load(); };
  $('agentHistoryNext').onclick = () => { offset += 20; load(); };
  $('agentMessageForm').onsubmit = (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    perform(async () => {
      await api('/api/agent/screen', {
        title: $('agentMessageTitle').value.trim(), source: 'Панель',
        blocks: [{ type: 'text', text: $('agentMessageText').value.trim() }],
        priority: $('agentMessagePriority').value, ttl_sec: Number($('agentMessageTtl').value), switch_now: true,
      });
      form.reset();
    }, 'Сообщение добавлено в очередь.');
  };
  window.addEventListener('trmnl:state', (event) => {
    if (revision !== event.detail.agentRevision) load();
  });
  load();
})();
