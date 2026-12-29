use std::sync::Arc;

use tauri::{AppHandle, State};

use crate::discovery::{self, DiscoveredServer};
use crate::models::{
    AppSettings, AppSnapshot, CreateTodoInput, FocusApiResponse, FocusState, PingResult,
    SyncStatus, TodoItem, TodoList, UpdateInfo, UpdateInstallResult, UpdateTodoInput,
};
use crate::profiles::ProfileManager;
use crate::sync::SyncHandle;
use crate::updater;

pub struct AppState {
    pub profiles: Arc<ProfileManager>,
    pub sync: SyncHandle,
}

#[tauri::command]
pub fn get_state(state: State<'_, AppState>) -> AppSnapshot {
    state.profiles.snapshot()
}

#[tauri::command]
pub fn create_todo(state: State<'_, AppState>, input: CreateTodoInput) -> Result<TodoItem, String> {
    let active = state.profiles.require_active()?;
    let item = active.store.create_todo(input)?;
    state.sync.trigger();
    Ok(item)
}

#[tauri::command]
pub fn update_todo(state: State<'_, AppState>, input: UpdateTodoInput) -> Result<TodoItem, String> {
    let active = state.profiles.require_active()?;
    let item = active.store.update_todo(input)?;
    state.sync.trigger();
    Ok(item)
}

#[tauri::command]
pub fn delete_todo(state: State<'_, AppState>, id: String) -> Result<bool, String> {
    let active = state.profiles.require_active()?;
    let deleted = active.store.delete_todo(&id)?;
    if deleted {
        state.sync.trigger();
    }
    Ok(deleted)
}

#[tauri::command]
pub fn create_list(
    state: State<'_, AppState>,
    title: String,
    color: Option<String>,
) -> Result<TodoList, String> {
    let active = state.profiles.require_active()?;
    let lst = active.store.create_list(title, color)?;
    state.sync.trigger();
    Ok(lst)
}

#[tauri::command]
pub fn delete_list(state: State<'_, AppState>, id: String) -> Result<bool, String> {
    let active = state.profiles.require_active()?;
    let deleted = active.store.delete_list(&id)?;
    if deleted {
        state.sync.trigger();
    }
    Ok(deleted)
}

#[tauri::command]
pub async fn update_settings(
    app: AppHandle,
    state: State<'_, AppState>,
    settings: AppSettings,
) -> Result<AppSettings, String> {
    let active = state.profiles.require_active()?;
    let old = active.store.get_settings();
    if settings.server_url.trim().trim_end_matches('/') != old.server_url.trim_end_matches('/') {
        return Err("Для другого сервера подключите отдельный профиль".into());
    }
    let saved = active.store.update_settings(settings)?;
    if old.hotkeys_enabled != saved.hotkeys_enabled
        || old.hotkeys_extra_shift != saved.hotkeys_extra_shift
        || old.hotkey_bindings != saved.hotkey_bindings
    {
        crate::hotkeys::apply(&app, &saved)?;
    }
    state.sync.trigger();
    Ok(saved)
}

#[tauri::command]
pub async fn test_connection(
    state: State<'_, AppState>,
    server_url: String,
) -> Result<PingResult, String> {
    Ok(state.sync.ping_url(&server_url).await)
}

#[tauri::command]
pub async fn sync_now(app: AppHandle, state: State<'_, AppState>) -> Result<SyncStatus, String> {
    Ok(state.sync.sync_once(&app, &state.profiles).await)
}

#[tauri::command]
pub async fn check_update(state: State<'_, AppState>) -> Result<UpdateInfo, String> {
    let active = state.profiles.require_active()?;
    let settings = active.store.get_settings();
    updater::check_for_update(state.sync.http_client(), &settings, &active.token).await
}

#[tauri::command]
pub async fn install_update(
    app: AppHandle,
    state: State<'_, AppState>,
    info: UpdateInfo,
) -> Result<UpdateInstallResult, String> {
    let active = state.profiles.require_active()?;
    let settings = active.store.get_settings();
    updater::download_and_install_update(
        &app,
        state.sync.http_client(),
        &settings,
        &info,
        &active.token,
    )
    .await
}

#[tauri::command]
pub async fn discover_server() -> Result<Option<DiscoveredServer>, String> {
    let found = tokio::task::spawn_blocking(discovery::discover_server)
        .await
        .map_err(|e| format!("Ошибка поиска сервера: {e}"))?;
    Ok(found)
}

#[tauri::command]
pub fn toggle_theme(state: State<'_, AppState>, theme: String) -> Result<AppSettings, String> {
    let active = state.profiles.require_active()?;
    let mut settings = active.store.get_settings();
    settings.theme = if theme == "dark" {
        "dark".to_string()
    } else {
        "light".to_string()
    };
    active.store.update_settings(settings)
}

#[tauri::command]
pub async fn start_focus(
    state: State<'_, AppState>,
    task_id: Option<String>,
    task_text: Option<String>,
    work_min: Option<u64>,
    break_min: Option<u64>,
) -> Result<FocusState, String> {
    let active = state.profiles.require_active()?;
    state.sync.verify_profile(&active).await?;
    let base = active
        .store
        .get_settings()
        .server_url
        .trim_end_matches('/')
        .to_string();
    let url = format!("{base}/api/focus/start");
    let body = serde_json::json!({
        "task_id": task_id,
        "task_text": task_text.unwrap_or_default(),
        "work_min": work_min.unwrap_or(25),
        "break_min": break_min.unwrap_or(5),
        "switch_now": true,
    });
    let resp = state
        .sync
        .http_client()
        .post(&url)
        .bearer_auth(&active.token)
        .timeout(std::time::Duration::from_secs(4))
        .json(&body)
        .send()
        .await
        .map_err(|_| "Сервер TRMNL недоступен — подключитесь к домашнему Wi-Fi".to_string())?;
    if !resp.status().is_success() {
        return Err(format!("Сервер вернул HTTP {}", resp.status()));
    }
    let parsed: FocusApiResponse = resp
        .json()
        .await
        .map_err(|e| format!("Ошибка ответа сервера: {e}"))?;
    if !parsed.ok {
        return Err("Не удалось запустить режим Фокус".to_string());
    }
    if !state.profiles.is_current(&active) {
        return Err("Профиль уже изменён".into());
    }
    active.store.set_focus(parsed.focus.clone());
    Ok(parsed.focus)
}

#[tauri::command]
pub async fn stop_focus(state: State<'_, AppState>) -> Result<FocusState, String> {
    let active = state.profiles.require_active()?;
    state.sync.verify_profile(&active).await?;
    let base = active
        .store
        .get_settings()
        .server_url
        .trim_end_matches('/')
        .to_string();
    let url = format!("{base}/api/focus/stop");
    let resp = state
        .sync
        .http_client()
        .post(&url)
        .bearer_auth(&active.token)
        .timeout(std::time::Duration::from_secs(4))
        .send()
        .await
        .map_err(|_| "Сервер TRMNL недоступен".to_string())?;
    if !resp.status().is_success() {
        return Err(format!("Сервер вернул HTTP {}", resp.status()));
    }
    let parsed: FocusApiResponse = resp
        .json()
        .await
        .map_err(|e| format!("Ошибка ответа сервера: {e}"))?;
    if !state.profiles.is_current(&active) {
        return Err("Профиль уже изменён".into());
    }
    active.store.set_focus(parsed.focus.clone());
    Ok(parsed.focus)
}
