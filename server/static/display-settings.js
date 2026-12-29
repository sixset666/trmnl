(() => {
  const panel = document.getElementById("displaySettings");
  if (!panel) return;
  const form = document.getElementById("displaySettingsForm");
  const fields = document.getElementById("displaySettingsFields");
  const status = document.getElementById("displaySettingsStatus");
  const mode = document.getElementById("displayUpdateMode");
  const clean = document.getElementById("displayCleanupMinutes");
  const focus = document.getElementById("displayFocusSeconds");
  const load = document.getElementById("btnLoadDisplaySettings");
  let loaded = false;
  let busy = false;

  function modeHint() {
    const partial = mode.value === "partial";
    clean.disabled = focus.disabled = !partial;
    document.getElementById("displayModeHint").textContent = partial
      ? "Обновляются изменившиеся элементы. При переключении страницы — полная очистка."
      : "Каждое изменение очищает весь экран. Таймер обновляется раз в минуту.";
  }

  async function transfer(body) {
    if (busy) return;
    busy = true;
    fields.disabled = load.disabled = true;
    status.textContent = body ? "Сохраняю на экране…" : "Читаю настройки экрана…";
    status.classList.remove("settings-error");
    try {
      const response = await fetch("/api/display/settings", {
        method: body ? "POST" : "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Profile-ID": document.documentElement.dataset.profileId },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      const data = await response.json();
      if (response.status === 401 || data.code === "profile_changed") {
        window.location.replace("/login");
        throw new Error("Выберите профиль");
      }
      if (!response.ok || !data.ok) throw new Error(data.error || "Не удалось получить настройки");
      const cfg = data.settings;
      mode.value = cfg.enabled ? "partial" : "full";
      clean.value = cfg.full_interval_sec / 60;
      focus.value = String(cfg.focus_interval_sec);
      loaded = true;
      status.textContent = body ? "Настройки сохранены на экране." : "Настройки прочитаны с экрана.";
    } catch (error) {
      status.textContent = error.message;
      status.classList.add("settings-error");
    } finally {
      busy = false;
      fields.disabled = !loaded;
      load.disabled = false;
      modeHint();
    }
  }

  panel.addEventListener("toggle", () => {
    if (panel.open && !loaded) transfer();
  });
  load.addEventListener("click", () => transfer());
  mode.addEventListener("change", modeHint);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    transfer({ enabled: mode.value === "partial", full_interval_sec: Number(clean.value) * 60, focus_interval_sec: Number(focus.value) });
  });
  document.getElementById("btnDisplayClean").addEventListener("click", () => document.getElementById("btnRefresh").click());
})();
