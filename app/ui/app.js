(() => {
  const $ = (id) => document.getElementById(id);

  const rawInvoke = window.__TAURI__?.core?.invoke;
  const pendingCommands = new Set();
  let profileChanging = false;
  const invoke = rawInvoke && ((command, args) => {
    const promise = rawInvoke(command, args);
    pendingCommands.add(promise);
    promise.then(() => pendingCommands.delete(promise), () => pendingCommands.delete(promise));
    return promise;
  });
  const listen = window.__TAURI__?.event?.listen;

  const LIST_COLORS = ["#2564cf", "#1f7a54", "#8a4b08", "#6f42c1", "#c4314b", "#0d7490"];
  const VIEW_ACCENTS = {
    my_day: "#2564cf",
    important: "#c4314b",
    planned: "#1f7a54",
    tasks: "#3b5998",
  };
  const WEEKDAYS_RU = ["Воскресенье", "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота"];
  const MONTHS_GEN_RU = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
  ];

  const APP_VERSION = "1.5.0";
  const EMPTY_CAT_QUOTES = [
    ["Все делюги порешаны!", "Кот официально разрешает выпить кофе и почиллить."],
    ["Чисто, как у босса!", "Ни одной горящей задачи. Можно накинуть планов или отдыхать."],
    ["Список пуст — настрой топ", "Если что, даже без сети заметка сохранится локально и улетит на E-Ink."],
  ];
  const CAT_DONE_TOASTS = [
    "Кот одобряет! Важная делюга закрыта",
    "Красавчик! +1 к авторитету босса",
    "Чётко порешано! Так держать",
  ];

  let state = {
    settings: {
      server_url: "http://192.168.100.64:8090",
      poll_interval_sec: 5,
      device_name: "Делюги",
      theme: "light",
      github_repo: "sixset666/trmnl",
      github_token: "",
      auto_check_updates: true,
    },
    lists: [],
    todos: [],
    sync_status: { online: false, syncing: false, pending_count: 0, last_sync_ms: null, last_error: null, server_url: "" },
    stats: { total_completed: 0, streak_days: 0, rank_level: 1, rank_title: "Стажёр по делюгам", rank_short: "Стажёр", next_rank_at: 5 },
    focus: { active: false, phase: "work", task_id: null, task_text: "", work_sec: 1500, break_sec: 300, ends_at: null, remaining_sec: 1500 },
  };
  let lastRankLevel = null;
  let focusTickTimer = null;
  let latestUpdateInfo = null;
  let activeView = "my_day";
  let selectedTodoId = null;
  let searchQuery = "";
  let completedExpanded = false;
  let quickOpts = { my_day: true, important: false, due_date: null };
  let noteSaveTimer = null;
  let titleSaveTimer = null;

  function todayStr() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function tomorrowStr() {
    const d = new Date();
    d.setDate(d.getDate() + 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function formatDatePretty(dateStr) {
    if (!dateStr) return "";
    const today = todayStr();
    const tom = tomorrowStr();
    if (dateStr === today) return "Сегодня";
    if (dateStr === tom) return "Завтра";
    const [y, m, d] = dateStr.split("-");
    if (!y || !m || !d) return dateStr;
    return `${Number(d)} ${MONTHS_GEN_RU[Number(m) - 1]}`;
  }

  function formatTime(ms) {
    if (!ms) return "—";
    const d = new Date(ms);
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 2400);
  }

  function checkSvg() {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="5 12.5 10 17.5 19 7.5"></polyline></svg>`;
  }

  function starSvg() {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>`;
  }

  function applyTheme(theme) {
    const isDark = theme === "dark";
    document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
    const moon = $("themeIconMoon");
    const sun = $("themeIconSun");
    if (moon && sun) {
      moon.style.display = isDark ? "none" : "block";
      sun.style.display = isDark ? "block" : "none";
    }
  }

  function applyAccentForView() {
    let color = VIEW_ACCENTS[activeView] || "#2564cf";
    if (activeView.startsWith("list:")) {
      const id = activeView.slice(5);
      const lst = state.lists.find((l) => l.id === id);
      if (lst?.color) color = lst.color;
    }
    document.documentElement.style.setProperty("--accent", color);
  }

  function getFilteredTodos() {
    const q = searchQuery.trim().toLowerCase();
    return state.todos.filter((t) => {
      if (q) {
        const hay = `${t.text} ${t.note || ""} ${(t.steps || []).map((s) => s.text).join(" ")}`.toLowerCase();
        return hay.includes(q);
      }
      if (activeView === "my_day") return !!t.my_day;
      if (activeView === "important") return !!t.important;
      if (activeView === "planned") return !!t.due_date;
      if (activeView === "tasks") return true;
      if (activeView.startsWith("list:")) return t.list_id === activeView.slice(5);
      return true;
    });
  }

  function renderSidebarCounts() {
    const active = state.todos.filter((t) => !t.done);
    $("count-my_day").textContent = active.filter((t) => t.my_day).length;
    $("count-important").textContent = active.filter((t) => t.important).length;
    $("count-planned").textContent = active.filter((t) => !!t.due_date).length;
    $("count-tasks").textContent = active.length;

    const customNav = $("customListsNav");
    customNav.innerHTML = "";
    const customLists = state.lists.filter((l) => l.id !== "tasks");
    for (const lst of customLists) {
      const btn = document.createElement("button");
      const viewKey = `list:${lst.id}`;
      btn.className = `nav-item ${activeView === viewKey ? "active" : ""}`;
      const dot = document.createElement("span");
      dot.className = "list-dot";
      dot.style.background = lst.color || "#2564cf";
      const title = document.createElement("span");
      title.className = "nav-label";
      title.textContent = lst.title;
      const cnt = document.createElement("span");
      cnt.className = "nav-count";
      cnt.textContent = active.filter((t) => t.list_id === lst.id).length;
      btn.appendChild(dot);
      btn.appendChild(title);
      btn.appendChild(cnt);
      btn.addEventListener("click", () => selectView(viewKey));
      customNav.appendChild(btn);
    }

    document.querySelectorAll("#smartNav .nav-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.view === activeView);
    });
  }

  function renderHeader() {
    applyAccentForView();
    const deleteListBtn = $("btnDeleteList");
    deleteListBtn.style.display = "none";

    if (searchQuery.trim()) {
      $("viewTitle").textContent = "Поиск";
      $("viewSubtitle").textContent = `Запрос: «${searchQuery.trim()}»`;
      return;
    }

    if (activeView === "my_day") {
      const now = new Date();
      $("viewTitle").textContent = "Мой день";
      $("viewSubtitle").textContent = `${WEEKDAYS_RU[now.getDay()]}, ${now.getDate()} ${MONTHS_GEN_RU[now.getMonth()]}`;
    } else if (activeView === "important") {
      $("viewTitle").textContent = "Важно";
      $("viewSubtitle").textContent = "Отмеченные звёздочкой задачи";
    } else if (activeView === "planned") {
      $("viewTitle").textContent = "Запланировано";
      $("viewSubtitle").textContent = "Задачи с датой срока";
    } else if (activeView === "tasks") {
      $("viewTitle").textContent = "Задачи";
      $("viewSubtitle").textContent = "Все локальные задачи";
    } else if (activeView.startsWith("list:")) {
      const lst = state.lists.find((l) => l.id === activeView.slice(5));
      $("viewTitle").textContent = lst ? lst.title : "Список";
      $("viewSubtitle").textContent = lst?.pending_sync ? "Ожидает синхронизации" : "Пользовательский список";
      if (lst && lst.id !== "tasks") {
        deleteListBtn.style.display = "inline-flex";
      }
    }
  }

  function renderQuickChips() {
    $("chipMyDay").classList.toggle("active", quickOpts.my_day);
    $("chipImportant").classList.toggle("active", quickOpts.important);
    $("chipDueToday").classList.toggle("active", quickOpts.due_date === todayStr());
    $("chipDueTomorrow").classList.toggle("active", quickOpts.due_date === tomorrowStr());
    const custom = quickOpts.due_date && quickOpts.due_date !== todayStr() && quickOpts.due_date !== tomorrowStr();
    $("chipDueCustomWrap").classList.toggle("active", !!custom);
    $("chipDueLabel").textContent = custom ? formatDatePretty(quickOpts.due_date) : "Срок";
    $("btnQuickSubmit").disabled = !$("quickAddInput").value.trim();
  }

  function createTaskCard(todo) {
    const card = document.createElement("div");
    card.className = `task-card ${todo.done ? "done" : ""} ${todo.id === selectedTodoId ? "selected" : ""}`;

    const check = document.createElement("button");
    check.type = "button";
    check.className = `task-check ${todo.done ? "checked" : ""}`;
    check.innerHTML = checkSvg();
    check.addEventListener("click", async (e) => {
      e.stopPropagation();
      await updateTodo({ id: todo.id, done: !todo.done });
    });

    const main = document.createElement("div");
    main.className = "task-main";

    const title = document.createElement("div");
    title.className = "task-title";
    title.textContent = todo.text;
    main.appendChild(title);

    const meta = document.createElement("div");
    meta.className = "task-meta";

    if (activeView !== "my_day" && todo.my_day) {
      const m = document.createElement("span");
      m.className = "meta-item";
      m.textContent = "Мой день";
      meta.appendChild(m);
    }

    if (!activeView.startsWith("list:")) {
      const lst = state.lists.find((l) => l.id === todo.list_id);
      if (lst && lst.id !== "tasks") {
        const m = document.createElement("span");
        m.className = "meta-item";
        m.textContent = lst.title;
        meta.appendChild(m);
      }
    }

    if (todo.steps && todo.steps.length) {
      const m = document.createElement("span");
      m.className = "meta-item";
      const d = todo.steps.filter((s) => s.done).length;
      m.textContent = `Шаги ${d}/${todo.steps.length}`;
      meta.appendChild(m);
    }

    if (todo.due_date) {
      const m = document.createElement("span");
      const overdue = !todo.done && todo.due_date < todayStr();
      m.className = `meta-item ${overdue ? "overdue" : ""}`;
      m.textContent = formatDatePretty(todo.due_date);
      meta.appendChild(m);
    }

    if (todo.note && todo.note.trim()) {
      const m = document.createElement("span");
      m.className = "meta-item";
      m.textContent = "Заметка";
      meta.appendChild(m);
    }

    if (todo.pending_sync) {
      const p = document.createElement("span");
      p.className = "meta-pending";
      p.textContent = "Ждёт сеть";
      meta.appendChild(p);
    }

    if (meta.childNodes.length > 0) main.appendChild(meta);

    const star = document.createElement("button");
    star.type = "button";
    star.className = `star-btn ${todo.important ? "active" : ""}`;
    star.innerHTML = starSvg();
    star.addEventListener("click", async (e) => {
      e.stopPropagation();
      await updateTodo({ id: todo.id, important: !todo.important });
    });

    card.appendChild(check);
    card.appendChild(main);
    card.appendChild(star);
    card.addEventListener("click", () => openDetail(todo.id));
    return card;
  }

  function renderTasks() {
    const items = getFilteredTodos();
    const pending = items.filter((t) => !t.done);
    const done = items.filter((t) => t.done);

    pending.sort((a, b) => {
      if (a.important !== b.important) return a.important ? -1 : 1;
      if (activeView === "planned" && a.due_date && b.due_date) {
        return a.due_date.localeCompare(b.due_date);
      }
      return b.updated_at - a.updated_at;
    });

    const activeBox = $("activeTasksList");
    activeBox.innerHTML = "";
    pending.forEach((t) => activeBox.appendChild(createTaskCard(t)));

    const doneSection = $("completedSection");
    const doneBox = $("completedTasksList");
    doneBox.innerHTML = "";
    if (done.length) {
      doneSection.style.display = "block";
      $("completedCount").textContent = done.length;
      $("btnToggleCompleted").classList.toggle("collapsed", !completedExpanded);
      doneBox.style.display = completedExpanded ? "flex" : "none";
      done.forEach((t) => doneBox.appendChild(createTaskCard(t)));
    } else {
      doneSection.style.display = "none";
    }

    const empty = $("emptyState");
    if (!pending.length && !done.length) {
      empty.style.display = "block";
      const catImg = $("emptyCatImg");
      const emptySub = $("emptySub");
      if (searchQuery.trim()) {
        if (catImg) catImg.src = "cat/search.png";
        $("emptyTitle").textContent = "Кот искал, но ничего не нашёл";
        if (emptySub) emptySub.textContent = "Попробуйте другой запрос или проверьте остальные списки.";
      } else {
        if (catImg) catImg.src = "cat/chill.png";
        const idx = (new Date().getHours() + activeView.length) % EMPTY_CAT_QUOTES.length;
        $("emptyTitle").textContent = EMPTY_CAT_QUOTES[idx][0];
        if (emptySub) emptySub.textContent = EMPTY_CAT_QUOTES[idx][1];
      }
    } else {
      empty.style.display = "none";
    }
  }

  function renderDetail() {
    const shell = $("appShell");
    const todo = state.todos.find((t) => t.id === selectedTodoId);
    if (!todo) {
      selectedTodoId = null;
      shell.classList.remove("detail-open");
      return;
    }

    shell.classList.add("detail-open");
    const badge = $("detailSyncBadge");
    if (todo.pending_sync) {
      badge.textContent = "Ожидает синхронизации";
      badge.className = "detail-sync-badge pending";
    } else {
      badge.textContent = "Синхронизировано";
      badge.className = "detail-sync-badge";
    }

    const check = $("detailCheck");
    check.className = `task-check ${todo.done ? "checked" : ""}`;
    check.innerHTML = checkSvg();

    if (document.activeElement !== $("detailTitle")) {
      $("detailTitle").value = todo.text;
    }
    $("detailStar").className = `star-btn ${todo.important ? "active" : ""}`;

    const myDayBtn = $("btnDetailMyDay");
    myDayBtn.classList.toggle("active", !!todo.my_day);
    $("detailMyDayLabel").textContent = todo.my_day ? "В «Моём дне»" : "Добавить в «Мой день»";

    $("detailDueDate").value = todo.due_date || "";

    const sel = $("detailListSelect");
    sel.innerHTML = "";
    for (const lst of state.lists) {
      const opt = document.createElement("option");
      opt.value = lst.id;
      opt.textContent = lst.title;
      sel.appendChild(opt);
    }
    sel.value = todo.list_id || "tasks";

    if (document.activeElement !== $("detailNote")) {
      $("detailNote").value = todo.note || "";
    }

    const stepsBox = $("stepsList");
    stepsBox.innerHTML = "";
    (todo.steps || []).forEach((step) => {
      const row = document.createElement("div");
      row.className = "step-row";
      const sCheck = document.createElement("button");
      sCheck.type = "button";
      sCheck.className = `task-check ${step.done ? "checked" : ""}`;
      sCheck.innerHTML = checkSvg();
      sCheck.addEventListener("click", async () => {
        const nextSteps = todo.steps.map((s) => (s.id === step.id ? { ...s, done: !s.done } : s));
        await updateTodo({ id: todo.id, steps: nextSteps });
      });

      const sText = document.createElement("span");
      sText.className = `step-text ${step.done ? "done" : ""}`;
      sText.textContent = step.text;

      const sDel = document.createElement("button");
      sDel.type = "button";
      sDel.className = "step-del";
      sDel.textContent = "✕";
      sDel.addEventListener("click", async () => {
        const nextSteps = todo.steps.filter((s) => s.id !== step.id);
        await updateTodo({ id: todo.id, steps: nextSteps });
      });

      row.appendChild(sCheck);
      row.appendChild(sText);
      row.appendChild(sDel);
      stepsBox.appendChild(row);
    });

    $("detailCreatedAt").textContent = `Создано: ${todo.created_at || "—"}`;
  }

  function renderSyncStatus() {
    const st = state.sync_status || {};
    const dot = $("syncDot");
    const dotM = $("syncDotMobile");
    const icon = $("syncIcon");
    const cls = st.syncing ? "syncing" : st.online ? "online" : "offline";
    dot.className = `sync-dot ${cls}`;
    dotM.className = `sync-dot ${cls}`;
    icon.classList.toggle("spinning", !!st.syncing);

    const pending = st.pending_count || 0;
    if (st.syncing) {
      $("syncTitle").textContent = "Синхронизация…";
      $("syncSub").textContent = st.server_url || "";
      $("syncPillText").textContent = "Синхр…";
    } else if (st.online) {
      $("syncTitle").textContent = pending ? `В сети • ${pending} в очереди` : "В сети • синхронизировано";
      $("syncSub").textContent = `Обновлено в ${formatTime(st.last_sync_ms)}`;
      $("syncPillText").textContent = pending ? `Очередь: ${pending}` : "В сети";
    } else {
      $("syncTitle").textContent = pending ? `Офлайн • ${pending} к синхр.` : "Офлайн";
      $("syncSub").textContent = st.last_error || "Сохранено локально";
      $("syncPillText").textContent = pending ? `Ждёт: ${pending}` : "Офлайн";
    }

    renderStatsSubtitle();
    $("deviceSubtitle").title = `Делюги v${APP_VERSION} • ${state.stats?.rank_title || "Стажёр"} (всего: ${state.stats?.total_completed || 0})`;
  }

  function renderStatsSubtitle() {
    const st = state.stats || {};
    const rankShort = st.rank_short || "Стажёр";
    const streak = st.streak_days || 0;
    const crown = st.has_crown ? "♛ " : "";
    $("deviceSubtitle").textContent = `${crown}${rankShort} • ${streak} дн.`;
  }

  function triggerCatPop(important, rankedUpTitle) {
    const logo = $("logoImg");
    if (logo) {
      logo.classList.remove("cat-pop");
      void logo.offsetWidth;
      logo.classList.add("cat-pop");
    }
    if (rankedUpTitle) {
      showToast(`Новый ранг: ${rankedUpTitle}!`);
    } else if (important) {
      const msg = CAT_DONE_TOASTS[Math.floor(Math.random() * CAT_DONE_TOASTS.length)];
      showToast(msg);
    }
  }

  function renderFocusStrip() {
    const strip = $("focusStrip");
    if (!strip) return;
    const focus = state.focus || {};
    if (!focus.active) {
      strip.style.display = "none";
      return;
    }
    strip.style.display = "flex";
    const rem = focus.ends_at
      ? Math.max(0, Math.round(Number(focus.ends_at) - Date.now() / 1000))
      : Number(focus.remaining_sec || 0);
    const mm = String(Math.floor(rem / 60)).padStart(2, "0");
    const ss = String(rem % 60).padStart(2, "0");
    $("focusStripPhase").textContent = focus.phase === "break" ? "Перерыв" : "Фокус • кот следит";
    $("focusStripTimer").textContent = `${mm}:${ss}`;
    $("focusStripTask").textContent = focus.task_text || "Фокус-спринт";
  }

  function pushAndroidWidgetState() {
    if (!window.DelugiAndroid?.updateWidget) return;
    try {
      const today = todayStr();
      const pendingToday = state.todos.filter(
        (t) => !t.done && (t.my_day || t.important || t.due_date === today)
      );
      pendingToday.sort((a, b) => (a.important === b.important ? 0 : a.important ? -1 : 1));
      const topText = pendingToday.length ? pendingToday[0].text : "Все делюги порешаны!";
      const rankShort = state.stats?.rank_short || "Стажёр";
      window.DelugiAndroid.updateWidget(pendingToday.length, topText, rankShort);
    } catch (_) {}
  }

  function renderAll() {
    document.querySelector(".app-title").textContent = state.profile ? `Делюги · ${state.profile.name}` : "Делюги";
    $("appShell").style.visibility = state.profile ? "visible" : "hidden";
    $("currentProfileLabel").textContent = state.profile?.name || "Профиль не выбран";
    if (!state.profile) $("profilesModal").classList.add("open");
    applyTheme(state.settings?.theme);
    renderSidebarCounts();
    renderHeader();
    renderQuickChips();
    renderTasks();
    renderDetail();
    renderSyncStatus();
    renderFocusStrip();
    pushAndroidWidgetState();
  }

  function selectView(view) {
    activeView = view;
    searchQuery = "";
    $("searchInput").value = "";
    $("appShell").classList.remove("sidebar-open");
    quickOpts.my_day = view === "my_day";
    quickOpts.important = view === "important";
    quickOpts.due_date = view === "planned" ? todayStr() : null;
    renderAll();
  }

  function openDetail(todoId) {
    selectedTodoId = todoId;
    renderTasks();
    renderDetail();
  }

  function closeDetail() {
    selectedTodoId = null;
    renderTasks();
    renderDetail();
  }

  async function refreshFromBackend() {
    if (!invoke) return;
    state = await invoke("get_state");
    if (lastRankLevel === null && state.stats?.rank_level) {
      lastRankLevel = state.stats.rank_level;
    }
    renderAll();
  }

  async function updateTodo(input) {
    if (!invoke) return;
    const prevTodo = state.todos.find((t) => t.id === input.id);
    const justCompleted = input.done === true && prevTodo && !prevTodo.done;
    const wasImportant = !!(prevTodo?.important);
    try {
      const updated = await invoke("update_todo", { input });
      if (justCompleted) {
        await refreshFromBackend();
        const curLevel = state.stats?.rank_level || 1;
        const rankedUp = lastRankLevel !== null && curLevel > lastRankLevel ? state.stats?.rank_title : null;
        lastRankLevel = curLevel;
        triggerCatPop(wasImportant, rankedUp);
      } else {
        const idx = state.todos.findIndex((t) => t.id === updated.id);
        if (idx >= 0) state.todos[idx] = updated;
        state.sync_status.pending_count = state.todos.filter((t) => t.pending_sync).length;
        renderAll();
      }
    } catch (err) {
      showToast(String(err));
    }
  }

  async function startFocusFor(todo) {
    if (!invoke) return;
    try {
      const focus = await invoke("start_focus", {
        taskId: todo?.id || null,
        taskText: todo?.text || "",
        workMin: 25,
        breakMin: 5,
      });
      state.focus = focus;
      renderFocusStrip();
      showToast("Фокус 25м запущен на E-Ink!");
    } catch (err) {
      showToast(String(err));
    }
  }

  async function stopFocusNow() {
    if (!invoke) return;
    try {
      state.focus = await invoke("stop_focus");
      renderFocusStrip();
      showToast("Фокус остановлен");
    } catch (err) {
      showToast(String(err));
    }
  }

  async function createTodoFromQuickBar(e) {
    e.preventDefault();
    const inputEl = $("quickAddInput");
    const text = inputEl.value.trim();
    if (!text || !invoke) return;

    const listId = activeView.startsWith("list:") ? activeView.slice(5) : "tasks";
    try {
      const item = await invoke("create_todo", {
        input: {
          text,
          list_id: listId,
          important: quickOpts.important,
          my_day: quickOpts.my_day || activeView === "my_day",
          due_date: quickOpts.due_date,
        },
      });
      state.todos.unshift(item);
      state.sync_status.pending_count = (state.sync_status.pending_count || 0) + 1;
      inputEl.value = "";
      renderAll();
      if (!state.sync_status.online) {
        showToast("Сохранено локально — синхронизируется при появлении сети");
      }
    } catch (err) {
      showToast(String(err));
    }
  }

  function renderConnStatusInModal() {
    const st = state.sync_status || {};
    const el = $("connStatusLine");
    if (!el) return;
    if (st.online) {
      el.textContent = `Подключено: ${st.server_url || state.settings?.server_url || "—"}`;
    } else {
      el.textContent = "Нет связи с сервером профиля";
    }
  }

  function openSettings() {
    $("setServerUrl").value = state.settings.server_url || "";
    $("testConnResult").textContent = "Адрес сервера закреплён за профилем. Для другого сервера подключите отдельный профиль.";
    renderConnStatusInModal();
    renderUpdateUi();
    $("settingsModal").classList.add("open");
  }

  function renderUpdateUi() {
    const line = $("updateStatusLine");
    const installBtn = $("btnInstallUpdate");
    const banner = $("updateBanner");
    if (!latestUpdateInfo) {
      line.textContent = `Делюги v${APP_VERSION}`;
      installBtn.style.display = "none";
      banner.style.display = "none";
      return;
    }
    if (latestUpdateInfo.has_update) {
      const mb = latestUpdateInfo.asset_size ? ` (${(latestUpdateInfo.asset_size / 1048576).toFixed(1)} МБ)` : "";
      line.textContent = `Доступна новая версия: v${latestUpdateInfo.latest_version}${mb}`;
      installBtn.style.display = latestUpdateInfo.download_url ? "inline-flex" : "none";
      installBtn.textContent = `Установить v${latestUpdateInfo.latest_version}`;
      $("updateBannerText").textContent = `Доступна версия Делюги v${latestUpdateInfo.latest_version}${mb}`;
      banner.style.display = "flex";
    } else {
      line.textContent = `У вас актуальная версия (v${latestUpdateInfo.current_version})`;
      installBtn.style.display = "none";
      banner.style.display = "none";
    }
  }

  async function runCheckUpdate(silent = false) {
    if (!invoke) return;
    if (!silent) {
      $("updateStatusLine").textContent = "Проверка обновлений…";
    }
    try {
      const info = await invoke("check_update");
      latestUpdateInfo = info;
      renderUpdateUi();
      if (!silent) {
        if (info.has_update) {
          showToast(`Найдено обновление v${info.latest_version}`);
        } else {
          showToast(`Актуальная версия v${info.current_version}`);
        }
      }
    } catch (err) {
      if (!silent) {
        $("updateStatusLine").textContent = String(err);
      }
    }
  }

  async function runInstallUpdate() {
    if (!invoke || !latestUpdateInfo || !latestUpdateInfo.has_update) return;
    const btn = $("btnInstallUpdate");
    const bBtn = $("btnBannerInstall");
    btn.disabled = true;
    bBtn.disabled = true;
    btn.textContent = "Загрузка…";
    bBtn.textContent = "Загрузка…";
    $("updateStatusLine").textContent = "Скачивание обновления…";
    try {
      const res = await invoke("install_update", { info: latestUpdateInfo });
      $("updateStatusLine").textContent = res.message;
      showToast(res.message);
      if (res.mode === "android_apk" && res.apk_path && window.DelugiAndroid?.installApk) {
        const status = window.DelugiAndroid.installApk(res.apk_path);
        if (status === "permission_required") {
          showToast("Разрешите установку для «Делюги» и нажмите Обновить ещё раз");
          $("updateStatusLine").textContent = "Нужно разрешение на установку из этого источника";
        }
      }
    } catch (err) {
      $("updateStatusLine").textContent = String(err);
      showToast(String(err));
    } finally {
      btn.disabled = false;
      bBtn.disabled = false;
      btn.textContent = latestUpdateInfo?.latest_version ? `Установить v${latestUpdateInfo.latest_version}` : "Установить";
      bBtn.textContent = "Обновить";
    }
  }

  function closeSettings() {
    $("settingsModal").classList.remove("open");
  }

  function renderHotkeys(status) {
    $("hotkeysSection").hidden = !status.supported;
    $("setHotkeysEnabled").checked = status.enabled;
    $("setHotkeysShift").value = String(status.extra_shift);
    const active = status.bindings.filter((binding) => binding.registered).length;
    const assigned = status.bindings.filter((binding) => binding.combo).length;
    const failed = status.bindings.some((binding) => binding.error);
    $("hotkeysStatus").textContent = !status.enabled
      ? "Горячие клавиши приложения выключены."
      : `Активны ${active} из ${assigned} назначенных.` + (failed
        ? " Часть сочетаний недоступна. Если их использует сервер или другая программа, выберите вариант с Shift. После освобождения сочетаний нажмите «Повторить регистрацию»."
        : " Настройки сохранены.");
    $("hotkeysList").replaceChildren(...status.bindings.map((binding) => {
      const row = document.createElement("div");
      row.className = "hotkey-row" + (binding.error ? " hotkey-failed" : "");
      const label = document.createElement("span");
      label.textContent = binding.label;
      const detail = document.createElement("small");
      detail.textContent = binding.error || (binding.registered ? "Активно" : "Выключено");
      label.append(detail);
      const key = document.createElement("input");
      key.readOnly = true;
      key.value = binding.combo;
      key.dataset.action = binding.action;
      key.dataset.key = binding.key;
      key.placeholder = "Не назначено";
      key.setAttribute("aria-label", `Сочетание: ${binding.label}`);
      key.addEventListener("focus", async () => {
        key.dataset.ready = "false";
        try {
          await invoke("suspend_hotkeys");
          key.dataset.ready = "true";
          $("hotkeysStatus").textContent = "Нажмите новое сочетание. Затем нажмите «Применить».";
        } catch (err) { showToast(String(err)); }
      });
      key.addEventListener("blur", () => {
        key.dataset.ready = "false";
        invoke("retry_hotkeys").catch(err => showToast(String(err)));
      });
      key.addEventListener("keydown", (event) => {
        if (event.key === "Tab" && !event.ctrlKey && !event.altKey && !event.metaKey) return;
        event.preventDefault();
        if (key.dataset.ready !== "true") return;
        if (/^(Control|Alt|Shift|Meta)/.test(event.code)) return;
        if (!event.ctrlKey && !event.altKey && !event.metaKey) {
          $("hotkeysStatus").textContent = "Добавьте Ctrl, Alt или Win к выбранной клавише.";
          return;
        }
        key.value = [event.ctrlKey && "Ctrl", event.altKey && "Alt", event.shiftKey && "Shift", event.metaKey && "Super", event.code].filter(Boolean).join("+");
      });
      const clear = document.createElement("button");
      clear.type = "button";
      clear.className = "icon-btn";
      clear.textContent = "✕";
      clear.setAttribute("aria-label", `Убрать сочетание: ${binding.label}`);
      clear.addEventListener("click", () => { key.value = ""; });
      row.append(label, key, clear);
      return row;
    }));
  }

  async function refreshHotkeys() {
    if (!invoke) return;
    try {
      renderHotkeys(await invoke("get_hotkey_status"));
    } catch (err) {
      showToast(String(err));
    }
  }

  async function applyHotkeys(retry = false) {
    $("btnSaveHotkeys").disabled = true;
    $("btnRetryHotkeys").disabled = true;
    try {
      if (!retry) {
        state.settings = await invoke("update_settings", { settings: {
          ...state.settings,
          hotkeys_enabled: $("setHotkeysEnabled").checked,
          hotkeys_extra_shift: $("setHotkeysShift").value === "true",
          hotkey_bindings: Object.fromEntries([...document.querySelectorAll("#hotkeysList input")].map(el => [el.dataset.action, el.value])),
        } });
        await refreshHotkeys();
      } else {
        renderHotkeys(await invoke("retry_hotkeys"));
      }
    } catch (err) {
      $("hotkeysStatus").textContent = String(err);
      showToast(String(err));
    } finally {
      $("btnSaveHotkeys").disabled = false;
      $("btnRetryHotkeys").disabled = false;
    }
  }

  async function showProfiles() {
    clearTimeout(titleSaveTimer);
    clearTimeout(noteSaveTimer);
    const current = state.todos.find(t => t.id === selectedTodoId);
    if (current) {
      const text = $("detailTitle").value.trim();
      const note = $("detailNote").value;
      if ((text && text !== current.text) || note !== current.note) await updateTodo({ id: current.id, text: text || current.text, note });
    }
    $("profilesModal").classList.add("open");
    $("profileServer").value = state.profile?.server_url || state.settings.server_url;
    $("profileError").textContent = "";
    $("btnCloseProfiles").hidden = !state.profile;
    const profiles = await invoke("list_profiles");
    $("profilesList").replaceChildren(...profiles.map(profile => {
      const button = document.createElement("button");
      button.className = "btn-secondary";
      button.textContent = `${profile.name} · ${profile.server_url}`;
      button.addEventListener("click", () => changeProfile("select_profile", { id: profile.id }));
      return button;
    }));
  }

  async function changeProfile(command, args) {
    if (profileChanging) return;
    profileChanging = true;
    $("btnAddProfile").disabled = true;
    try {
      await Promise.allSettled([...pendingCommands]);
      const next = await invoke(command, args);
      clearTimeout(titleSaveTimer);
      clearTimeout(noteSaveTimer);
      selectedTodoId = null;
      lastRankLevel = null;
      searchQuery = "";
      activeView = "my_day";
      $("searchInput").value = "";
      $("quickAddInput").value = "";
      $("detailTitle").value = "";
      $("detailNote").value = "";
      $("profileTransferKey").value = "";
      $("profileDeviceKey").value = "";
      $("profileImportKey").value = "";
      $("profileKeys").hidden = true;
      $("hotkeysList").replaceChildren();
      $("hotkeysStatus").textContent = "";
      state = next;
      closeSettings();
      $("profilesModal").classList.remove("open");
      selectView("my_day");
      showToast(`Профиль: ${state.profile.name}`);
    } catch (err) {
      $("profileError").textContent = String(err);
    } finally {
      profileChanging = false;
      $("btnAddProfile").disabled = false;
    }
  }

  function bindEvents() {
    // Навигация умных списков
    document.querySelectorAll("#smartNav .nav-item").forEach((btn) => {
      btn.addEventListener("click", () => selectView(btn.dataset.view));
    });

    // Мобильное меню
    $("btnMenu").addEventListener("click", () => $("appShell").classList.toggle("sidebar-open"));
    $("backdrop").addEventListener("click", () => $("appShell").classList.remove("sidebar-open"));

    // Поиск
    $("searchInput").addEventListener("input", (e) => {
      searchQuery = e.target.value;
      renderHeader();
      renderTasks();
    });

    // Создание списка
    $("newListForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const title = $("newListInput").value.trim();
      if (!title || !invoke) return;
      const color = LIST_COLORS[state.lists.length % LIST_COLORS.length];
      try {
        const lst = await invoke("create_list", { title, color });
        state.lists.push(lst);
        $("newListInput").value = "";
        selectView(`list:${lst.id}`);
      } catch (err) {
        showToast(String(err));
      }
    });

    // Удаление списка
    $("btnDeleteList").addEventListener("click", async () => {
      if (!activeView.startsWith("list:") || !invoke) return;
      const id = activeView.slice(5);
      try {
        await invoke("delete_list", { id });
        await refreshFromBackend();
        selectView("tasks");
        showToast("Список удалён");
      } catch (err) {
        showToast(String(err));
      }
    });

    // Быстрое создание задачи
    $("quickAddForm").addEventListener("submit", createTodoFromQuickBar);
    $("quickAddInput").addEventListener("input", renderQuickChips);
    $("chipMyDay").addEventListener("click", () => {
      quickOpts.my_day = !quickOpts.my_day;
      renderQuickChips();
    });
    $("chipImportant").addEventListener("click", () => {
      quickOpts.important = !quickOpts.important;
      renderQuickChips();
    });
    $("chipDueToday").addEventListener("click", () => {
      quickOpts.due_date = quickOpts.due_date === todayStr() ? null : todayStr();
      renderQuickChips();
    });
    $("chipDueTomorrow").addEventListener("click", () => {
      quickOpts.due_date = quickOpts.due_date === tomorrowStr() ? null : tomorrowStr();
      renderQuickChips();
    });
    $("quickDueDate").addEventListener("change", (e) => {
      quickOpts.due_date = e.target.value || null;
      renderQuickChips();
    });

    // Завершённые
    $("btnToggleCompleted").addEventListener("click", () => {
      completedExpanded = !completedExpanded;
      renderTasks();
    });

    // Детали задачи
    $("btnCloseDetail").addEventListener("click", closeDetail);
    $("detailCheck").addEventListener("click", async () => {
      const todo = state.todos.find((t) => t.id === selectedTodoId);
      if (todo) await updateTodo({ id: todo.id, done: !todo.done });
    });
    $("detailStar").addEventListener("click", async () => {
      const todo = state.todos.find((t) => t.id === selectedTodoId);
      if (todo) await updateTodo({ id: todo.id, important: !todo.important });
    });
    $("btnDetailMyDay").addEventListener("click", async () => {
      const todo = state.todos.find((t) => t.id === selectedTodoId);
      if (todo) await updateTodo({ id: todo.id, my_day: !todo.my_day });
    });
    $("btnDueToday").addEventListener("click", async () => {
      if (selectedTodoId) await updateTodo({ id: selectedTodoId, due_date: todayStr() });
    });
    $("btnDueTomorrow").addEventListener("click", async () => {
      if (selectedTodoId) await updateTodo({ id: selectedTodoId, due_date: tomorrowStr() });
    });
    $("detailDueDate").addEventListener("change", async (e) => {
      if (!selectedTodoId) return;
      if (e.target.value) await updateTodo({ id: selectedTodoId, due_date: e.target.value });
      else await updateTodo({ id: selectedTodoId, clear_due_date: true });
    });
    $("btnDueClear").addEventListener("click", async () => {
      if (selectedTodoId) await updateTodo({ id: selectedTodoId, clear_due_date: true });
    });
    $("detailListSelect").addEventListener("change", async (e) => {
      if (selectedTodoId) await updateTodo({ id: selectedTodoId, list_id: e.target.value });
    });

    $("detailTitle").addEventListener("input", () => {
      clearTimeout(titleSaveTimer);
      const id = selectedTodoId;
      const val = $("detailTitle").value;
      titleSaveTimer = setTimeout(() => {
        if (id && val.trim()) updateTodo({ id, text: val.trim() });
      }, 350);
    });
    $("detailNote").addEventListener("input", () => {
      clearTimeout(noteSaveTimer);
      const id = selectedTodoId;
      const val = $("detailNote").value;
      noteSaveTimer = setTimeout(() => {
        if (id) updateTodo({ id, note: val });
      }, 350);
    });

    $("stepAddForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const todo = state.todos.find((t) => t.id === selectedTodoId);
      const text = $("stepAddInput").value.trim();
      if (!todo || !text) return;
      const nextSteps = [
        ...(todo.steps || []),
        { id: `step-${Date.now().toString(36)}`, text, done: false },
      ];
      $("stepAddInput").value = "";
      await updateTodo({ id: todo.id, steps: nextSteps });
    });

    $("btnDeleteTodo").addEventListener("click", async () => {
      if (!selectedTodoId || !invoke) return;
      try {
        await invoke("delete_todo", { id: selectedTodoId });
        state.todos = state.todos.filter((t) => t.id !== selectedTodoId);
        closeDetail();
        showToast("Задача удалена");
      } catch (err) {
        showToast(String(err));
      }
    });

    // Синхронизация вручную
    const doSyncNow = async () => {
      if (!invoke) return;
      try {
        const st = await invoke("sync_now");
        state.sync_status = st;
        renderSyncStatus();
        showToast(st.online ? "Синхронизация завершена" : "Сервер недоступен — данные сохранены локально");
      } catch (err) {
        showToast(String(err));
      }
    };
    $("btnSyncSidebar").addEventListener("click", doSyncNow);
    $("btnSyncMobile").addEventListener("click", doSyncNow);

    // Быстрый переключатель темы в правом верхнем углу
    $("btnThemeToggle").addEventListener("click", async () => {
      const nextTheme = state.settings?.theme === "dark" ? "light" : "dark";
      applyTheme(nextTheme);
      state.settings.theme = nextTheme;
      if (invoke) {
        try {
          state.settings = await invoke("toggle_theme", { theme: nextTheme });
        } catch (err) {
          showToast(String(err));
        }
      }
    });

    // Фокус / Помодоро на E-Ink
    if ($("btnQuickFocus")) {
      $("btnQuickFocus").addEventListener("click", () => {
        if (state.focus?.active) {
          stopFocusNow();
          return;
        }
        const pending = state.todos.filter((t) => !t.done);
        pending.sort((a, b) => (a.important === b.important ? 0 : a.important ? -1 : 1));
        startFocusFor(pending[0] || null);
      });
    }
    if ($("btnFocusStop")) {
      $("btnFocusStop").addEventListener("click", stopFocusNow);
    }
    if ($("btnDetailFocus")) {
      $("btnDetailFocus").addEventListener("click", () => {
        const todo = state.todos.find((t) => t.id === selectedTodoId);
        startFocusFor(todo || null);
      });
    }

    // Локальные профили и их персональные сочетания.
    $("btnProfiles").addEventListener("click", () => showProfiles().catch(err => showToast(String(err))));
    $("btnCloseProfiles").addEventListener("click", () => { if (state.profile && !profileChanging) $("profilesModal").classList.remove("open"); });
    $("profileForm").addEventListener("submit", (event) => {
      event.preventDefault();
      changeProfile("add_profile", { serverUrl: $("profileServer").value, name: $("profileName").value, token: $("profileImportKey").value || null });
    });
    $("setHotkeysShift").addEventListener("change", () => {
      const prefix = $("setHotkeysShift").value === "true" ? "Ctrl+Alt+Shift" : "Ctrl+Alt";
      document.querySelectorAll("#hotkeysList input").forEach(el => { el.value = `${prefix}+${el.dataset.key}`; });
    });
    $("btnProfileKeys").addEventListener("click", async () => {
      try {
        const keys = await invoke("get_profile_keys");
        $("profileTransferKey").value = keys.profile_token;
        $("profileDeviceKey").value = keys.device_token;
        $("profileKeys").hidden = false;
      } catch (err) { showToast(String(err)); }
    });

    // Настройки
    $("btnSettings").addEventListener("click", openSettings);
    $("btnSettings").addEventListener("click", refreshHotkeys);
    $("btnSaveHotkeys").addEventListener("click", () => applyHotkeys());
    $("btnRetryHotkeys").addEventListener("click", () => applyHotkeys(true));
    $("btnCloseSettings").addEventListener("click", closeSettings);
    $("settingsModal").addEventListener("click", (e) => {
      if (e.target === $("settingsModal")) closeSettings();
    });

    $("btnDiscoverServer").addEventListener("click", async () => {
      try {
        const status = await invoke("sync_now");
        state.sync_status = status;
        renderSyncStatus();
        renderConnStatusInModal();
        $("testConnResult").textContent = status.online ? "Профиль подключён к серверу" : status.last_error || "Сервер недоступен";
      } catch (err) { showToast(String(err)); }
    });
    $("btnFindProfileServer").addEventListener("click", async () => {
      try {
        const found = await invoke("discover_server");
        if (found) $("profileServer").value = found.url;
        else $("profileError").textContent = "Сервер не найден. Укажите его адрес вручную.";
      } catch (err) { $("profileError").textContent = String(err); }
    });

    // Ручной ввод адреса (в <details>)
    $("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!invoke) return;
      const newUrl = $("setServerUrl").value.trim();
      if (!newUrl) return;
      try {
        const saved = await invoke("update_settings", {
          settings: {
            ...state.settings,
            server_url: newUrl,
          },
        });
        state.settings = saved;
        $("testConnResult").textContent = `Подключение к ${saved.server_url}…`;
        const st = await invoke("sync_now");
        state.sync_status = st;
        renderSyncStatus();
        renderConnStatusInModal();
        showToast(st.online ? "Подключено!" : "Адрес сохранён, сервер пока недоступен");
      } catch (err) {
        showToast(String(err));
      }
    });

    // Обновления
    $("btnCheckUpdate").addEventListener("click", () => runCheckUpdate(false));
    $("btnInstallUpdate").addEventListener("click", runInstallUpdate);
    $("btnBannerInstall").addEventListener("click", runInstallUpdate);
    $("btnBannerClose").addEventListener("click", () => {
      $("updateBanner").style.display = "none";
    });
  }

  async function init() {
    bindEvents();
    if (!invoke) {
      showToast("Tauri API недоступен");
      return;
    }
    await refreshFromBackend();
    if (!state.profile) await showProfiles();
    else $("profilesModal").classList.remove("open");

    if (listen) {
      await listen("hotkey-result", (ev) => {
        showToast(ev.payload.message);
        if (!ev.payload.ok) $("hotkeysStatus").textContent = ev.payload.message;
      });
      await listen("sync-status", (ev) => {
        if (profileChanging || ev.payload.profile_id !== state.profile?.id) return;
        state.sync_status = ev.payload.status;
        renderSyncStatus();
      });
      await listen("data-updated", (ev) => {
        if (!profileChanging && ev.payload?.profile?.id === state.profile?.id) {
          state = ev.payload;
          renderAll();
        }
      });
    }

    if (state.profile && state.settings?.auto_check_updates !== false) {
      setTimeout(() => runCheckUpdate(true), 2000);
    }

    // Локальное обновление таймера активного фокуса (1 Гц)
    clearInterval(focusTickTimer);
    focusTickTimer = setInterval(() => {
      if (state.focus?.active) {
        renderFocusStrip();
      }
    }, 1000);

    // Обработка кнопки «+» на Android-виджете
    window.__delugiQuickAdd = () => {
      selectView("my_day");
      setTimeout(() => $("quickAddInput")?.focus(), 120);
    };
    if (window.DelugiAndroid?.consumeQuickAdd?.()) {
      window.__delugiQuickAdd();
    }
  }

  init();
})();
