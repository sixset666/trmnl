(() => {
  const $ = (id) => document.getElementById(id);
  const profileId = document.documentElement.dataset.profileId;

  let currentState = null;
  let totpTickTimer = null;
  let lastFrameHash = null;

  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.style.background = isError ? "#b42318" : "#181b20";
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 2600);
  }

  async function api(url, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", "X-Profile-ID": profileId },
      ...options,
    };
    const resp = await fetch(url, opts);
    if (resp.status === 401) { window.location.replace("/login"); throw new Error("Выберите профиль"); }
    const data = await resp.json().catch(() => ({}));
    if (data.code === "profile_changed") { window.location.replace("/login"); throw new Error(data.error); }
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  function flashEink(refreshMode) {
    const flash = $("refreshFlash");
    flash.classList.remove("full", "partial");
    void flash.offsetWidth;
    flash.classList.add(refreshMode === "full" ? "full" : "partial");
  }

  function reloadFrame(hash, refreshMode = "partial", animate = true) {
    const img = $("einkFrame");
    const url = `/api/device/frame.png?profile_id=${encodeURIComponent(profileId)}&h=${encodeURIComponent(hash || "")}&t=${Date.now()}`;
    if (animate && hash && hash !== lastFrameHash) {
      flashEink(refreshMode);
    }
    img.src = url;
    lastFrameHash = hash;
  }

  function renderHotkeys(list) {
    const box = $("hotkeysList");
    box.innerHTML = "";
    for (const hk of list || []) {
      const chip = document.createElement("div");
      chip.className = "hk-chip";
      const kbd = document.createElement("kbd");
      kbd.textContent = hk.combo;
      const span = document.createElement("span");
      span.textContent = hk.label;
      chip.appendChild(kbd);
      chip.appendChild(span);
      box.appendChild(chip);
    }
  }

  function renderModeButtons(activeMode) {
    document.querySelectorAll(".btn-mode").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === activeMode);
    });
  }

  function renderTodoDisplayFilter(state) {
    const sel = $("todoDisplayFilter");
    if (!sel) return;
    const current = state.todo_display_filter || "my_day_important";
    const lists = state.todo_lists || [];
    sel.innerHTML = "";
    const presets = [
      { value: "my_day_important", label: "Мой день + Важные" },
      { value: "my_day", label: "Только Мой день" },
      { value: "all", label: "Все активные задачи" },
    ];
    for (const p of presets) {
      const opt = document.createElement("option");
      opt.value = p.value;
      opt.textContent = p.label;
      sel.appendChild(opt);
    }
    if (lists.length) {
      const grp = document.createElement("optgroup");
      grp.label = "Списки задач";
      for (const lst of lists) {
        const opt = document.createElement("option");
        opt.value = `list:${lst.id}`;
        opt.textContent = lst.title;
        grp.appendChild(opt);
      }
      sel.appendChild(grp);
    }
    sel.value = current;
  }

  function renderTodos(todos) {
    const list = $("todoList");
    list.innerHTML = "";
    if (!todos.length) {
      const empty = document.createElement("li");
      empty.className = "hint-line";
      empty.textContent = "Список задач пуст.";
      list.appendChild(empty);
      return;
    }

    for (const t of todos) {
      const li = document.createElement("li");
      li.className = `todo-item ${t.done ? "done" : ""}`;

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = !!t.done;
      cb.addEventListener("change", async () => {
        try {
          await api(`/api/todos/${t.id}`, {
            method: "PATCH",
            body: JSON.stringify({ done: cb.checked }),
          });
          await loadState(false);
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const label = document.createElement("span");
      label.className = "todo-label";
      label.textContent = t.text;

      li.appendChild(cb);
      li.appendChild(label);

      const steps = t.steps || [];
      if (steps.length) {
        const chip = document.createElement("span");
        chip.className = "todo-meta-chip";
        const sd = steps.filter((s) => s.done).length;
        chip.textContent = `${sd}/${steps.length}`;
        li.appendChild(chip);
      }

      if (t.due_date) {
        const chip = document.createElement("span");
        chip.className = "todo-meta-chip";
        const parts = String(t.due_date).slice(0, 10).split("-");
        chip.textContent = parts.length === 3 ? `${parts[2]}.${parts[1]}` : t.due_date;
        li.appendChild(chip);
      }

      const prio = document.createElement("button");
      const isHigh = !!(t.important || t.priority === "high");
      prio.className = `prio-btn ${isHigh ? "high" : ""}`;
      prio.textContent = "!";
      prio.title = "Переключить важность";
      prio.addEventListener("click", async () => {
        try {
          await api(`/api/todos/${t.id}`, {
            method: "PATCH",
            body: JSON.stringify({ important: !isHigh, priority: isHigh ? "normal" : "high" }),
          });
          await loadState(false);
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const del = document.createElement("button");
      del.className = "btn-danger-ghost";
      del.textContent = "✕";
      del.title = "Удалить";
      del.addEventListener("click", async () => {
        try {
          await api(`/api/todos/${t.id}`, { method: "DELETE" });
          await loadState(false);
        } catch (err) {
          showToast(err.message, true);
        }
      });

      if (!t.done) {
        const focusBtn = document.createElement("button");
        focusBtn.className = "prio-btn focus-mini-btn";
        focusBtn.textContent = "⏱";
        focusBtn.title = "Запустить Фокус 25м на E-Ink";
        focusBtn.addEventListener("click", async () => {
          try {
            await api("/api/focus/start", {
              method: "POST",
              body: JSON.stringify({ task_id: t.id, task_text: t.text, work_min: 25, break_min: 5 }),
            });
            showToast("Фокус 25м запущен на E-Ink!");
            await loadState(false);
          } catch (err) {
            showToast(err.message, true);
          }
        });
        li.appendChild(focusBtn);
      }

      li.appendChild(prio);
      li.appendChild(del);
      list.appendChild(li);
    }
  }

  function renderWeather(state) {
    const cfg = state.weather_config || {};
    const w = state.weather || {};
    const cur = w.current || {};
    $("weatherCity").value = cfg.city || w.city || "Москва";
    $("weatherUnits").value = cfg.units || "C";

    const units = cfg.units || "C";
    const fmt = (val) => {
      if (val === null || val === undefined) return "—";
      const num = units === "F" ? val * 9 / 5 + 32 : val;
      return `${Math.round(num)}°${units}`;
    };

    const box = $("weatherSummary");
    box.innerHTML = "";
    const lines = [
      `<strong>${w.city || cfg.city || "—"}</strong> ${w.offline ? "(офлайн / кеш)" : ""}`,
      `Сейчас: <strong>${fmt(cur.temp)}</strong> — ${cur.label || "нет данных"}`,
      `Ощущается: ${fmt(cur.feels_like)} • Ветер: ${cur.wind_ms ?? "—"} м/с`,
      `Влажность: ${cur.humidity ?? "—"}% • Давление: ${cur.pressure_mmhg ?? "—"} мм рт. ст.`,
      `Обновлено: ${w.updated_at || "—"}`,
    ];
    box.innerHTML = lines.map((l) => `<div>${l}</div>`).join("");
  }

  function render2FA(state) {
    $("totpAutoHide").value = state.totp_auto_hide_sec ?? 60;
    const hint = $("autoHideHint");
    if (state.active_mode === "2fa" && state.totp_auto_hide_left !== null) {
      hint.textContent = `Экран 2FA скроется через ${state.totp_auto_hide_left} сек.`;
    } else {
      hint.textContent = "E-Ink сохраняет изображение без питания — держите автоскрытие включённым.";
    }

    const list = $("totpList");
    list.innerHTML = "";
    const accounts = state.totp_accounts || [];
    if (!accounts.length) {
      const empty = document.createElement("div");
      empty.className = "hint-line";
      empty.textContent = "Нет 2FA аккаунтов.";
      list.appendChild(empty);
      return;
    }

    for (const acc of accounts) {
      const card = document.createElement("div");
      card.className = "totp-card";

      const top = document.createElement("div");
      top.className = "totp-top";
      const left = document.createElement("div");
      const issuer = document.createElement("div");
      issuer.className = "totp-issuer";
      issuer.textContent = acc.issuer;
      const lbl = document.createElement("div");
      lbl.className = "totp-label";
      lbl.textContent = acc.label || "";
      left.appendChild(issuer);
      if (acc.label) left.appendChild(lbl);

      const del = document.createElement("button");
      del.className = "btn-danger-ghost";
      del.textContent = "✕";
      del.title = "Удалить 2FA аккаунт";
      del.addEventListener("click", async () => {
        try {
          await api(`/api/2fa/${acc.id}`, { method: "DELETE" });
          await loadState(false);
        } catch (err) {
          showToast(err.message, true);
        }
      });

      top.appendChild(left);
      top.appendChild(del);

      const codeRow = document.createElement("div");
      codeRow.className = "totp-code-row";
      const codeEl = document.createElement("div");
      codeEl.className = "totp-code";
      codeEl.textContent = acc.code || "—";
      const remEl = document.createElement("div");
      remEl.className = "totp-rem";
      remEl.textContent = `${acc.remaining ?? 0}с`;
      codeRow.appendChild(codeEl);
      codeRow.appendChild(remEl);

      card.appendChild(top);
      card.appendChild(codeRow);
      list.appendChild(card);
    }
  }

  function renderDevice(device) {
    const dev = device || {};
    const badge = $("deviceBadge");
    if (dev.online) {
      badge.className = "pill pill-ok";
      badge.textContent = dev.is_simulator ? "ESP32: симулятор" : `ESP32: онлайн (${dev.rssi ?? "?"} dBm)`;
      $("devStatus").textContent = dev.is_simulator ? "Онлайн (симулятор)" : "Онлайн";
    } else {
      badge.className = "pill pill-muted";
      badge.textContent = "ESP32: ожидание";
      $("devStatus").textContent = "Офлайн / ожидание";
    }
    $("devIp").textContent = dev.ip ? `${dev.ip}${dev.push_port ? ":" + dev.push_port : ""}` : "—";
    $("devRssi").textContent = dev.rssi !== null && dev.rssi !== undefined ? `${dev.rssi} dBm` : "—";
    $("devHeap").textContent = dev.free_heap ? `${Math.round(dev.free_heap / 1024)} КБ` : "—";
    $("devFw").textContent = dev.firmware_version || "—";
    $("devSeen").textContent = dev.last_seen || "—";
  }

  function formatLogRow(entry) {
    let dirClass = "";
    if (entry.direction === "HOTKEY") dirClass = "hotkey";
    else if (entry.direction === "WEB") dirClass = "web";
    else if (entry.direction === "SYNC") dirClass = "sync";
    else if (entry.direction === "MCP") dirClass = "mcp";
    return (
      `<span class="log-time">[${entry.time}]</span> ` +
      `<span class="log-dir ${dirClass}">${entry.direction}</span> ` +
      `<strong>${entry.method}</strong> ${entry.path} ` +
      `(${entry.status}) ${entry.detail || ""}`
    );
  }

  function renderLogs(logs) {
    const box = $("logBox");
    box.innerHTML = "";
    for (const entry of logs || []) {
      const row = document.createElement("div");
      row.className = "log-row";
      row.innerHTML = formatLogRow(entry);
      box.appendChild(row);
    }
  }

  function prependLog(entry) {
    const box = $("logBox");
    const row = document.createElement("div");
    row.className = "log-row";
    row.innerHTML = formatLogRow(entry);
    box.prepend(row);
    while (box.children.length > 50) {
      box.lastChild.remove();
    }
  }

  function renderStatsAndFocus(state) {
    const st = state.stats || {};
    const badge = $("statsBadge");
    if (badge) {
      badge.textContent = `${st.rank_short || "Стажёр"} • ${st.streak_days || 0} дн.`;
      badge.title = `${st.rank_title || "Стажёр"} (LVL ${st.rank_level || 1}) • Всего выполнено: ${st.total_completed || 0}`;
    }

    const focus = state.focus || {};
    const titleEl = $("focusStatusTitle");
    const subEl = $("focusStatusSub");
    const startBtn = $("btnFocusStart");
    const stopBtn = $("btnFocusStop");
    if (!titleEl || !subEl || !startBtn || !stopBtn) return;
    if (focus.active) {
      const rem = focus.ends_at
        ? Math.max(0, Math.round(Number(focus.ends_at) - Date.now() / 1000))
        : Number(focus.remaining_sec || 0);
      const mm = String(Math.floor(rem / 60)).padStart(2, "0");
      const ss = String(rem % 60).padStart(2, "0");
      titleEl.textContent = focus.phase === "break" ? `Перерыв • ${mm}:${ss}` : `Фокус • ${mm}:${ss}`;
      subEl.textContent = focus.task_text || "Кот следит за тобой!";
      startBtn.style.display = "none";
      stopBtn.style.display = "inline-flex";
    } else {
      titleEl.textContent = "Фокус / Помодоро";
      subEl.textContent = `Кот следит за тобой • сессий: ${focus.completed_sessions || 0}`;
      startBtn.style.display = "inline-flex";
      stopBtn.style.display = "none";
    }
  }

  async function loadState(reloadImg = true) {
    try {
      const state = await api("/api/state");
      currentState = state;
      $("lanUrl").textContent = state.server_lan_url;
      $("frameMeta").textContent = `hash: ${state.frame_hash} • ${state.frame_bytes.toLocaleString("ru-RU")} Б • ${state.rendered_at}`;
      renderModeButtons(state.active_mode);
      renderHotkeys(state.hotkeys);
      renderStatsAndFocus(state);
      renderTodoDisplayFilter(state);
      renderTodos(state.todos || []);
      renderWeather(state);
      render2FA(state);
      renderDevice(state.device);
      renderMcpSettings(state);
      window.dispatchEvent(new CustomEvent("trmnl:state", { detail: { agentRevision: state.agent_revision } }));
      renderLogs(state.logs || []);
      if (reloadImg || state.frame_hash !== lastFrameHash) {
        reloadFrame(state.frame_hash, state.refresh_mode, reloadImg && lastFrameHash !== null);
      }
    } catch (err) {
      showToast(`Ошибка загрузки состояния: ${err.message}`, true);
    }
  }

  function setupEvents() {
    // Кнопки переключения режимов
    document.querySelectorAll(".btn-mode").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api("/api/mode", {
            method: "POST",
            body: JSON.stringify({ mode: btn.dataset.mode, source: "web:panel" }),
          });
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    $("btnRefresh").addEventListener("click", async () => {
      try {
        await api("/api/mode", {
          method: "POST",
          body: JSON.stringify({ mode: "refresh", force_full: true, source: "web:refresh" }),
        });
        showToast("Полная перерисовка (очистка E-Ink)");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("btnPaperMode").addEventListener("click", (e) => {
      const active = $("einkViewport").classList.toggle("paper-tone");
      e.currentTarget.classList.toggle("active", active);
      e.currentTarget.textContent = active ? "Бумага" : "Чистый ч/б";
    });

    $("btnScaleMode").addEventListener("click", (e) => {
      const exact = $("bezelWrapper").classList.toggle("exact-size");
      e.currentTarget.classList.toggle("active", exact);
      e.currentTarget.textContent = exact ? "1:1 (880×528)" : "Вписать";
    });

    // Вкладки
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        $(`tab-${tab.dataset.tab}`).classList.add("active");
      });
    });

    // Форма To-Do
    $("todoForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = $("todoText").value.trim();
      const priority = $("todoPriority").value;
      if (!text) return;
      try {
        await api("/api/todos", {
          method: "POST",
          body: JSON.stringify({ text, priority }),
        });
        $("todoText").value = "";
        await loadState(false);
        showToast("Задача добавлена");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Форма погоды
    $("weatherForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/weather/config", {
          method: "POST",
          body: JSON.stringify({
            city: $("weatherCity").value.trim(),
            units: $("weatherUnits").value,
          }),
        });
        await loadState(false);
        showToast("Город и погода обновлены");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("btnWeatherRefresh").addEventListener("click", async () => {
      try {
        await api("/api/weather/config", {
          method: "POST",
          body: JSON.stringify({ force_refresh: true }),
        });
        await loadState(false);
        showToast("Прогноз обновлён");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Автоскрытие 2FA
    $("btnSaveAutoHide").addEventListener("click", async () => {
      try {
        await api("/api/2fa/settings", {
          method: "POST",
          body: JSON.stringify({ auto_hide_sec: Number($("totpAutoHide").value) }),
        });
        await loadState(false);
        showToast("Настройка автоскрытия сохранена");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Добавление 2FA
    $("totpForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const uri = $("totpUri").value.trim();
      const payload = uri
        ? { otpauth_uri: uri }
        : {
            issuer: $("totpIssuer").value.trim(),
            label: $("totpLabel").value.trim(),
            secret: $("totpSecret").value.trim(),
          };
      try {
        await api("/api/2fa", { method: "POST", body: JSON.stringify(payload) });
        $("totpUri").value = "";
        $("totpIssuer").value = "";
        $("totpLabel").value = "";
        $("totpSecret").value = "";
        await loadState(false);
        showToast("Аккаунт 2FA добавлен");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Фильтр отображения задач на E-Ink
    const filterSel = $("todoDisplayFilter");
    if (filterSel) {
      filterSel.addEventListener("change", async () => {
        try {
          await api("/api/todos/display-filter", {
            method: "POST",
            body: JSON.stringify({ filter: filterSel.value }),
          });
          await loadState(false);
          showToast("Фильтр E-Ink экрана обновлён");
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }

    // Симуляция ESP32
    $("btnSimHeartbeat").addEventListener("click", async () => {
      try {
        const res = await api("/api/simulator/heartbeat", { method: "POST" });
        showToast(`SIM цикл OK: скачано ${res.frame_bytes.toLocaleString("ru-RU")} байт`);
        await loadState(false);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Кнопки управления Фокус / Помодоро
    if ($("btnFocusStart")) {
      $("btnFocusStart").addEventListener("click", async () => {
        try {
          await api("/api/focus/start", { method: "POST", body: JSON.stringify({ work_min: 25, break_min: 5 }) });
          showToast("Фокус 25м запущен!");
          await loadState(false);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }
    if ($("btnFocusStop")) {
      $("btnFocusStop").addEventListener("click", async () => {
        try {
          await api("/api/focus/stop", { method: "POST" });
          showToast("Фокус остановлен");
          await loadState(false);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }

    setupImportModal();
    setupMcpPanel();
  }

  // ---------- MCP панель ----------
  let mcpInfoCache = null;

  function renderMcpSettings(state) {
    const cfg = state.mcp_settings || {};
    if ($("mcpAllow2fa")) {
      $("mcpAllow2fa").checked = !!cfg.allow_2fa_codes;
    }
    if ($("mcpHttpUrl") && state.mcp_url) {
      $("mcpHttpUrl").textContent = state.mcp_url;
    }
  }

  async function loadMcpInfo() {
    try {
      const info = await api("/api/mcp/info");
      mcpInfoCache = info;
      $("mcpCounts").textContent = `${info.counts.tools} tools • ${info.counts.resources} res • ${info.counts.prompts} prm`;
      const box = $("mcpToolsList");
      box.innerHTML = "";
      for (const t of info.tools || []) {
        const div = document.createElement("div");
        div.className = "mcp-tool-item";
        div.innerHTML = `<code>${t.name}</code><div>${t.description}</div>`;
        box.appendChild(div);
      }
    } catch (_) {}
  }

  function copyJson(obj, okMsg) {
    const text = JSON.stringify(obj, null, 2);
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).then(() => showToast(okMsg)).catch(() => showToast("Не удалось скопировать", true));
    } else {
      showToast(okMsg);
    }
  }

  function setupMcpPanel() {
    loadMcpInfo();

    $("btnCopyMcpHttp").addEventListener("click", () => {
      if (mcpInfoCache?.http_config) copyJson(mcpInfoCache.http_config, "HTTP конфиг MCP скопирован");
    });
    $("btnCopyMcpStdio").addEventListener("click", () => {
      if (mcpInfoCache?.stdio_config) copyJson(mcpInfoCache.stdio_config, "stdio конфиг MCP скопирован");
    });

    $("mcpAllow2fa").addEventListener("change", async () => {
      try {
        await api("/api/mcp/settings", {
          method: "POST",
          body: JSON.stringify({ allow_2fa_codes: $("mcpAllow2fa").checked }),
        });
        showToast($("mcpAllow2fa").checked ? "Чтение 2FA кодов через MCP разрешено" : "Чтение 2FA кодов через MCP выключено");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("btnTestAgentScreen").addEventListener("click", async () => {
      const st = currentState || {};
      const pending = (st.todos || []).filter((t) => !t.done).slice(0, 4);
      const curTemp = st.weather?.current?.temp;
      try {
        await api("/api/agent/screen", {
          method: "POST",
          body: JSON.stringify({
            title: "АГЕНТ",
            subtitle: `Тест вывода из IDE • ${st.weather?.city || "Москва"}`,
            source: "MCP TEST",
            ttl_sec: 120,
            switch_now: true,
            blocks: [
              {
                type: "metrics",
                items: [
                  { label: "ПОГОДА", value: curTemp !== null && curTemp !== undefined ? `${Math.round(curTemp)}°` : "—" },
                  { label: "В РАБОТЕ", value: String((st.todos || []).filter((t) => !t.done).length) },
                  { label: "2FA", value: String((st.totp_accounts || []).length) },
                ],
              },
              {
                type: "checklist",
                title: "Фокус дня",
                items: pending.length
                  ? pending.map((t) => ({ text: t.text, done: !!t.done }))
                  : [{ text: "Все задачи выполнены!", done: true }],
              },
            ],
            footer_note: "Подключите IDE к /mcp и вызывайте push_agent_screen",
          }),
        });
        showToast("Тест добавлен в очередь «Агент»");
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // ---------- Модальное окно импорта otpauth-migration / QR ----------
  let importPreviewItems = [];
  let importSelected = new Set();

  function setImportError(msg) {
    const el = $("importError");
    if (!msg) {
      el.style.display = "none";
      el.textContent = "";
    } else {
      el.style.display = "block";
      el.textContent = msg;
    }
  }

  function updateImportCommitButton() {
    const btn = $("btnCommitImport");
    const count = importSelected.size;
    btn.disabled = count === 0;
    btn.textContent = `Импортировать выбранные (${count})`;
  }

  function renderImportPreview() {
    const wrap = $("importPreviewWrap");
    const body = $("importPreviewBody");
    body.innerHTML = "";
    if (!importPreviewItems.length) {
      wrap.style.display = "none";
      updateImportCommitButton();
      return;
    }
    wrap.style.display = "block";
    const newCount = importPreviewItems.filter((x) => x.supported && !x.already_exists).length;
    $("importSummaryText").textContent = `Найдено: ${importPreviewItems.length} • Новых: ${newCount}`;

    for (const item of importPreviewItems) {
      const tr = document.createElement("tr");
      const canImport = !!item.supported;
      if (!canImport) tr.className = "row-disabled";

      const tdCheck = document.createElement("td");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.disabled = !canImport;
      cb.checked = importSelected.has(item.index);
      cb.addEventListener("change", () => {
        if (cb.checked) importSelected.add(item.index);
        else importSelected.delete(item.index);
        updateImportCommitButton();
      });
      tdCheck.appendChild(cb);

      const tdName = document.createElement("td");
      const nameTop = document.createElement("div");
      nameTop.style.fontWeight = "600";
      nameTop.textContent = item.issuer || "Сервис";
      tdName.appendChild(nameTop);
      if (item.label) {
        const sub = document.createElement("div");
        sub.style.fontSize = "11.5px";
        sub.style.color = "#5c6470";
        sub.textContent = item.label;
        tdName.appendChild(sub);
      }

      const tdCode = document.createElement("td");
      tdCode.style.fontFamily = "var(--mono)";
      tdCode.style.fontWeight = "700";
      tdCode.textContent = item.supported ? (item.preview_code || "—") : "—";

      const tdStatus = document.createElement("td");
      const tag = document.createElement("span");
      tag.className = "status-tag";
      if (!item.supported) {
        tag.classList.add("status-err");
        tag.textContent = item.type === "HOTP" ? "HOTP (пропуск)" : "Не поддерж.";
        tag.title = item.warning || "";
      } else if (item.already_exists) {
        tag.classList.add("status-dup");
        tag.textContent = "Дубликат";
      } else {
        tag.classList.add("status-new");
        tag.textContent = `Новый (${item.algorithm})`;
      }
      tdStatus.appendChild(tag);

      tr.appendChild(tdCheck);
      tr.appendChild(tdName);
      tr.appendChild(tdCode);
      tr.appendChild(tdStatus);
      body.appendChild(tr);
    }
    updateImportCommitButton();
  }

  async function parseImportText() {
    const raw = $("importUriInput").value.trim();
    if (!raw) {
      setImportError("Сначала загрузите скриншот QR-кода или вставьте ссылку otpauth-migration://");
      return;
    }
    setImportError("");
    try {
      const res = await api("/api/2fa/import/preview", {
        method: "POST",
        body: JSON.stringify({ uri: raw }),
      });
      importPreviewItems = res.items || [];
      importSelected = new Set(
        importPreviewItems.filter((x) => x.supported && !x.already_exists).map((x) => x.index)
      );
      renderImportPreview();
    } catch (err) {
      importPreviewItems = [];
      importSelected.clear();
      renderImportPreview();
      setImportError(err.message);
    }
  }

  function decodeQrFromFile(file) {
    if (!file || !file.type.startsWith("image/")) {
      setImportError("Выберите файл изображения (PNG, JPG, WebP)");
      return;
    }
    if (typeof window.jsQR !== "function") {
      setImportError("Локальный декодер jsQR не загрузился. Вставьте ссылку текстом.");
      return;
    }
    $("qrDecodeStatus").textContent = "Распознавание QR-кода…";
    setImportError("");
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        const canvas = document.createElement("canvas");
        const maxSide = 1400;
        const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
        canvas.width = Math.max(1, Math.round(img.width * scale));
        canvas.height = Math.max(1, Math.round(img.height * scale));
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
        const code = window.jsQR(imageData.data, imageData.width, imageData.height, {
          inversionAttempts: "attemptBoth",
        });
        if (!code || !code.data) {
          $("qrDecodeStatus").textContent = "QR-код не найден. Попробуйте более чёткий скриншот.";
          setImportError("Не удалось распознать QR-код на изображении.");
          return;
        }
        $("qrDecodeStatus").textContent = `QR распознан: ${code.data.slice(0, 38)}…`;
        const cur = $("importUriInput").value.trim();
        $("importUriInput").value = cur ? `${cur}\n${code.data}` : code.data;
        parseImportText();
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  }

  function setupImportModal() {
    const modal = $("importModal");
    const open = () => {
      setImportError("");
      modal.classList.add("open");
      modal.setAttribute("aria-hidden", "false");
    };
    const close = () => {
      modal.classList.remove("open");
      modal.setAttribute("aria-hidden", "true");
    };

    $("btnOpenImportModal").addEventListener("click", open);
    $("btnCloseImportModal").addEventListener("click", close);
    $("btnCancelImport").addEventListener("click", close);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) close();
    });

    $("btnParseImport").addEventListener("click", parseImportText);

    $("btnSelectAllImport").addEventListener("click", () => {
      importSelected = new Set(
        importPreviewItems.filter((x) => x.supported && !x.already_exists).map((x) => x.index)
      );
      renderImportPreview();
    });
    $("btnSelectNoneImport").addEventListener("click", () => {
      importSelected.clear();
      renderImportPreview();
    });

    $("btnCommitImport").addEventListener("click", async () => {
      const chosen = importPreviewItems.filter((x) => importSelected.has(x.index));
      if (!chosen.length) return;
      try {
        const res = await api("/api/2fa/import/commit", {
          method: "POST",
          body: JSON.stringify({
            accounts: chosen,
            skip_duplicates: true,
            remove_demo: $("chkRemoveDemo").checked,
          }),
        });
        showToast(`Импортировано: ${res.added} (пропущено дублей: ${res.skipped})`);
        $("importUriInput").value = "";
        importPreviewItems = [];
        importSelected.clear();
        renderImportPreview();
        close();
        await loadState(false);
      } catch (err) {
        setImportError(err.message);
      }
    });

    const input = $("qrFileInput");
    input.addEventListener("change", () => {
      if (input.files && input.files[0]) {
        decodeQrFromFile(input.files[0]);
        input.value = "";
      }
    });

    const drop = $("qrDropzone");
    drop.addEventListener("dragover", (e) => {
      e.preventDefault();
      drop.classList.add("dragover");
    });
    drop.addEventListener("dragleave", () => drop.classList.remove("dragover"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      drop.classList.remove("dragover");
      const file = e.dataTransfer?.files?.[0];
      if (file) decodeQrFromFile(file);
    });

    document.addEventListener("paste", (e) => {
      if (!modal.classList.contains("open")) return;
      const items = e.clipboardData?.items || [];
      for (const item of items) {
        if (item.type.startsWith("image/")) {
          const file = item.getAsFile();
          if (file) {
            e.preventDefault();
            decodeQrFromFile(file);
            break;
          }
        }
      }
    });
  }

  function setupSSE() {
    const badge = $("sseBadge");
    const es = new EventSource(`/api/events?profile_id=${encodeURIComponent(profileId)}`);

    es.onopen = () => {
      badge.className = "pill pill-ok";
      badge.textContent = "SSE: онлайн";
    };

    es.onerror = () => {
      badge.className = "pill pill-warn";
      badge.textContent = "SSE: переподключение…";
    };

    es.addEventListener("frame_updated", (ev) => {
      const data = JSON.parse(ev.data || "{}");
      renderModeButtons(data.mode);
      $("frameMeta").textContent = `hash: ${data.frame_hash} • ${(data.frame_bytes || 116160).toLocaleString("ru-RU")} Б • ${data.rendered_at || ""}`;
      reloadFrame(data.frame_hash, data.refresh_mode, true);
    });

    es.addEventListener("state_updated", () => {
      loadState(false);
    });

    es.addEventListener("log_added", (ev) => {
      const entry = JSON.parse(ev.data || "{}");
      prependLog(entry);
    });
  }

  // Живое обновление таймеров 2FA в правой панели (раз в 1 секунду, только если открыта вкладка 2FA)
  function startLocalTotpTicker() {
    clearInterval(totpTickTimer);
    totpTickTimer = setInterval(() => {
      if (currentState?.focus?.active) {
        renderStatsAndFocus(currentState);
      }
      if ($("tab-2fa").classList.contains("active")) {
        api("/api/2fa").then((data) => {
          if (currentState) {
            currentState.totp_accounts = data.accounts;
            currentState.totp_auto_hide_sec = data.auto_hide_sec;
            render2FA(currentState);
          }
        }).catch(() => {});
      }
    }, 1000);
  }

  setupEvents();
  loadState(true).then(() => {
    setupSSE();
    startLocalTotpTicker();
  });
})();
