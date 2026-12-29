use std::sync::Mutex;

use serde::Serialize;
use tauri::{AppHandle, Manager, State};

use crate::{commands::AppState, models::AppSettings};

// Порядок совпадает со страницами TRMNL. Подписи и регистрация используют один список.
const BINDINGS: [(&str, &str, &str); 9] = [
    ("1", "todo", "Задачи"),
    ("2", "weather", "Погода"),
    ("3", "2fa", "2FA"),
    ("4", "dashboard", "Обзор"),
    ("5", "agent", "Агент"),
    ("6", "focus", "Фокус 25/5"),
    ("Right", "next", "Следующий экран"),
    ("Left", "prev", "Предыдущий экран"),
    ("R", "refresh", "Полная очистка"),
];

#[derive(Clone, Serialize)]
pub struct HotkeyBinding {
    action: &'static str,
    key: &'static str,
    combo: String,
    label: &'static str,
    registered: bool,
    error: Option<String>,
}

#[derive(Clone, Default, Serialize)]
pub struct HotkeyStatus {
    supported: bool,
    enabled: bool,
    extra_shift: bool,
    bindings: Vec<HotkeyBinding>,
}

#[derive(Default)]
pub struct HotkeyState(Mutex<HotkeyStatus>, Mutex<()>);

#[tauri::command]
pub fn get_hotkey_status(state: State<'_, HotkeyState>) -> HotkeyStatus {
    state.0.lock().unwrap().clone()
}

#[tauri::command]
pub async fn retry_hotkeys(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<HotkeyStatus, String> {
    apply(&app, &state.profiles.require_active()?.store.get_settings())?;
    Ok(app.state::<HotkeyState>().0.lock().unwrap().clone())
}

#[tauri::command]
pub async fn suspend_hotkeys(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    let mut settings = state.profiles.require_active()?.store.get_settings();
    settings.hotkeys_enabled = false;
    apply(&app, &settings)
}

pub fn apply(app: &AppHandle, settings: &AppSettings) -> Result<(), String> {
    validate(settings)?;
    let state = app.state::<HotkeyState>();
    let _registration = state.1.lock().unwrap();
    #[cfg(target_os = "windows")]
    {
        use tauri_plugin_global_shortcut::GlobalShortcutExt;
        app.global_shortcut()
            .unregister_all()
            .map_err(|e| format!("Не удалось освободить горячие клавиши: {e}"))?;
    }

    let prefix = if settings.hotkeys_extra_shift {
        "Ctrl+Alt+Shift"
    } else {
        "Ctrl+Alt"
    };
    let mut status = HotkeyStatus {
        supported: cfg!(target_os = "windows"),
        enabled: settings.hotkeys_enabled,
        extra_shift: settings.hotkeys_extra_shift,
        bindings: Vec::new(),
    };
    for (key, action, label) in BINDINGS {
        #[allow(unused_mut)]
        let mut binding = HotkeyBinding {
            action,
            key,
            combo: settings
                .hotkey_bindings
                .get(action)
                .cloned()
                .unwrap_or_else(|| format!("{prefix}+{key}")),
            label,
            registered: false,
            error: None,
        };
        #[cfg(target_os = "windows")]
        if settings.hotkeys_enabled && !binding.combo.is_empty() {
            use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
            let combo = binding.combo.clone();
            let owner_id = app.state::<AppState>().profiles.active().info.map(|p| p.id);
            let result =
                app.global_shortcut()
                    .on_shortcut(binding.combo.as_str(), move |app, _, event| {
                        if event.state != ShortcutState::Pressed {
                            return;
                        }
                        let Ok(active) = app.state::<AppState>().profiles.require_active() else {
                            return;
                        };
                        if active.info.as_ref().map(|p| &p.id) != owner_id.as_ref() {
                            return;
                        }
                        let app = app.clone();
                        let combo = combo.clone();
                        tauri::async_runtime::spawn(async move {
                            use tauri::Emitter;
                            let state = app.state::<AppState>();
                            if !state.profiles.is_current(&active) {
                                return;
                            }
                            let base = active.store.get_settings().server_url;
                            let result = match state.sync.verify_profile(&active).await {
                                Ok(()) if state.profiles.is_current(&active) => {
                                    send_action(
                                        state.sync.http_client(),
                                        &base,
                                        action,
                                        &combo,
                                        &active.token,
                                    )
                                    .await
                                }
                                Ok(()) => return,
                                Err(error) => Err(error),
                            };
                            if !state.profiles.is_current(&active) {
                                return;
                            }
                            match result {
                                Ok(()) => {
                                    state.sync.trigger();
                                    let _ = app.emit(
                                        "hotkey-result",
                                        serde_json::json!({
                                            "ok": true, "message": format!("TRMNL: {label}")
                                        }),
                                    );
                                }
                                Err(message) => {
                                    let _ = app.emit(
                                        "hotkey-result",
                                        serde_json::json!({"ok": false, "message": message}),
                                    );
                                }
                            }
                        });
                    });
            match result {
                Ok(()) => binding.registered = true,
                Err(_) => binding.error = Some("Не удалось включить: сочетание может быть занято сервером или другой программой".into()),
            }
        }
        status.bindings.push(binding);
    }
    *app.state::<HotkeyState>().0.lock().unwrap() = status;
    Ok(())
}

pub fn validate(settings: &AppSettings) -> Result<(), String> {
    let prefix = if settings.hotkeys_extra_shift {
        "Ctrl+Alt+Shift"
    } else {
        "Ctrl+Alt"
    };
    for action in settings.hotkey_bindings.keys() {
        if !BINDINGS.iter().any(|(_, known, _)| action == known) {
            return Err(format!("Неизвестное действие хоткея: {action}"));
        }
    }
    #[cfg(target_os = "windows")]
    let mut seen = std::collections::HashSet::new();
    for (key, action, label) in BINDINGS {
        let combo = settings
            .hotkey_bindings
            .get(action)
            .cloned()
            .unwrap_or_else(|| format!("{prefix}+{key}"));
        if combo.is_empty() {
            continue;
        }
        if combo.len() > 80 {
            return Err(format!("Слишком длинное сочетание для «{label}»"));
        }
        #[cfg(target_os = "windows")]
        {
            use tauri_plugin_global_shortcut::{Modifiers, Shortcut};
            let shortcut: Shortcut = combo
                .parse()
                .map_err(|_| format!("Неверное сочетание «{combo}»"))?;
            if !shortcut
                .mods
                .intersects(Modifiers::CONTROL | Modifiers::ALT | Modifiers::SUPER)
            {
                return Err(format!("Для «{label}» добавьте Ctrl, Alt или Win"));
            }
            if !seen.insert(shortcut.id()) {
                return Err(format!("Сочетание «{combo}» назначено дважды"));
            }
        }
    }
    Ok(())
}

#[cfg(any(target_os = "windows", test))]
async fn send_action(
    client: &reqwest::Client,
    base: &str,
    action: &str,
    combo: &str,
    token: &str,
) -> Result<(), String> {
    let response = client
        .post(format!("{}/api/mode", base.trim_end_matches('/')))
        .bearer_auth(token)
        .timeout(std::time::Duration::from_secs(4))
        .json(&serde_json::json!({
            "mode": action,
            "force_full": action == "refresh",
            "source": format!("hotkey:delugi:{combo}"),
        }))
        .send()
        .await
        .map_err(|_| "Сервер TRMNL недоступен. Проверьте подключение в настройках.".to_string())?;
    if !response.status().is_success() {
        return Err(format!(
            "Не удалось переключить TRMNL: HTTP {}",
            response.status()
        ));
    }
    let body: serde_json::Value = response
        .json()
        .await
        .map_err(|_| "Сервер TRMNL вернул некорректный ответ".to_string())?;
    if body.get("ok").and_then(|v| v.as_bool()) != Some(true) {
        return Err("Сервер TRMNL не подтвердил команду".to_string());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::time::Duration;

    #[test]
    fn custom_bindings_validate_duplicates_modifiers_and_disabled_actions() {
        let mut settings = AppSettings::default();
        settings.hotkey_bindings.insert("todo".into(), "".into());
        assert!(validate(&settings).is_ok());
        settings
            .hotkey_bindings
            .insert("todo".into(), "Control+Alt+KeyR".into());
        #[cfg(target_os = "windows")]
        assert!(validate(&settings).unwrap_err().contains("дважды"));
        settings
            .hotkey_bindings
            .insert("todo".into(), "KeyK".into());
        #[cfg(target_os = "windows")]
        assert!(validate(&settings).is_err());
        settings
            .hotkey_bindings
            .insert("todo".into(), "Ctrl+Shift+KeyK".into());
        assert!(validate(&settings).is_ok());
    }

    // Настоящий локальный HTTP, без обращения к рабочему TRMNL и его данным.
    fn mock_server(
        status: u16,
        body: &'static str,
    ) -> (String, std::thread::JoinHandle<serde_json::Value>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let worker = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let mut raw = Vec::new();
            let (offset, length) = loop {
                let mut buffer = [0; 1024];
                let n = stream.read(&mut buffer).unwrap();
                assert!(n > 0);
                raw.extend_from_slice(&buffer[..n]);
                if let Some(end) = raw.windows(4).position(|v| v == b"\r\n\r\n") {
                    let headers = String::from_utf8_lossy(&raw[..end]);
                    assert!(headers
                        .to_lowercase()
                        .contains("authorization: bearer test-profile-token"));
                    assert!(headers.starts_with("POST /api/mode HTTP/1.1"));
                    let length = headers
                        .lines()
                        .find_map(|line| {
                            let (key, value) = line.split_once(':')?;
                            key.eq_ignore_ascii_case("content-length")
                                .then(|| value.trim().parse::<usize>().unwrap())
                        })
                        .unwrap();
                    break (end + 4, length);
                }
            };
            while raw.len() < offset + length {
                let mut buffer = [0; 1024];
                let n = stream.read(&mut buffer).unwrap();
                assert!(n > 0);
                raw.extend_from_slice(&buffer[..n]);
            }
            write!(stream, "HTTP/1.1 {status} Test\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).unwrap();
            serde_json::from_slice(&raw[offset..offset + length]).unwrap()
        });
        (url, worker)
    }

    #[tokio::test]
    async fn commands_use_selected_server_and_preserve_focus_and_refresh_semantics() {
        let client = reqwest::Client::builder().no_proxy().build().unwrap();
        for action in ["focus", "refresh", "next", "prev"] {
            let (url, server) = mock_server(200, r#"{"ok":true}"#);
            send_action(
                &client,
                &format!("{url}/"),
                action,
                "Ctrl+Alt+Shift+6",
                "test-profile-token",
            )
            .await
            .unwrap();
            let body = server.join().unwrap();
            assert_eq!(body["mode"], action);
            assert_eq!(body["force_full"], action == "refresh");
            assert_eq!(body["source"], "hotkey:delugi:Ctrl+Alt+Shift+6");
        }
    }

    #[tokio::test]
    async fn failed_or_invalid_server_responses_are_errors() {
        let client = reqwest::Client::builder().no_proxy().build().unwrap();
        for (status, body) in [(503, "{}"), (200, r#"{"ok":false}"#), (200, "not json")] {
            let (url, server) = mock_server(status, body);
            assert!(
                send_action(&client, &url, "todo", "Ctrl+Alt+1", "test-profile-token")
                    .await
                    .is_err()
            );
            server.join().unwrap();
        }
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        drop(listener);
        assert!(
            send_action(&client, &url, "todo", "Ctrl+Alt+1", "test-profile-token")
                .await
                .unwrap_err()
                .contains("недоступен")
        );
    }

    #[test]
    fn old_settings_load_and_hotkey_preferences_survive_restart() {
        let mut old = serde_json::to_value(AppSettings::default()).unwrap();
        old.as_object_mut().unwrap().remove("hotkeys_enabled");
        old.as_object_mut().unwrap().remove("hotkeys_extra_shift");
        let settings: AppSettings = serde_json::from_value(old).unwrap();
        assert!(settings.hotkeys_enabled);
        assert!(!settings.hotkeys_extra_shift);
        let dir = std::env::temp_dir().join(format!("delugi_hotkeys_{}", uuid::Uuid::new_v4()));
        let path = dir.join("store.json");
        let store = crate::store::LocalStore::open(path.clone());
        let mut settings = store.get_settings();
        settings.hotkeys_enabled = false;
        settings.hotkeys_extra_shift = true;
        store.update_settings(settings).unwrap();
        let restored = crate::store::LocalStore::open(path).get_settings();
        assert!(!restored.hotkeys_enabled);
        assert!(restored.hotkeys_extra_shift);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
