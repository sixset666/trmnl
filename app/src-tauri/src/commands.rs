use std::sync::Arc;

use tauri::{AppHandle, State};

use crate::discovery::{self, DiscoveredServer};
use crate::models::{
    AppSettings, AppSnapshot, CreateTodoInput, PingResult, SyncStatus, TodoItem, TodoList,
    UpdateInfo, UpdateInstallResult, UpdateTodoInput,
};
use crate::store::LocalStore;
use crate::sync::SyncHandle;
use crate::updater;

pub struct AppState {
    pub store: Arc<LocalStore>,
    pub sync: SyncHandle,
}

#[tauri::command]
pub fn get_state(state: State<'_, AppState>) -> AppSnapshot {
    state.store.snapshot()
}

#[tauri::command]
pub fn create_todo(state: State<'_, AppState>, input: CreateTodoInput) -> Result<TodoItem, String> {
    let item = state.store.create_todo(input)?;
    state.sync.trigger();
    Ok(item)
}

#[tauri::command]
pub fn update_todo(state: State<'_, AppState>, input: UpdateTodoInput) -> Result<TodoItem, String> {
    let item = state.store.update_todo(input)?;
    state.sync.trigger();
    Ok(item)
}

#[tauri::command]
pub fn delete_todo(state: State<'_, AppState>, id: String) -> Result<bool, String> {
    let deleted = state.store.delete_todo(&id)?;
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
    let lst = state.store.create_list(title, color)?;
    state.sync.trigger();
    Ok(lst)
}

#[tauri::command]
pub fn delete_list(state: State<'_, AppState>, id: String) -> Result<bool, String> {
    let deleted = state.store.delete_list(&id)?;
    if deleted {
        state.sync.trigger();
    }
    Ok(deleted)
}

#[tauri::command]
pub fn update_settings(
    state: State<'_, AppState>,
    settings: AppSettings,
) -> Result<AppSettings, String> {
    let saved = state.store.update_settings(settings)?;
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
    Ok(state.sync.sync_once(&app, &state.store).await)
}

#[tauri::command]
pub async fn check_update(state: State<'_, AppState>) -> Result<UpdateInfo, String> {
    let settings = state.store.get_settings();
    updater::check_for_update(state.sync.http_client(), &settings).await
}

#[tauri::command]
pub async fn install_update(
    app: AppHandle,
    state: State<'_, AppState>,
    info: UpdateInfo,
) -> Result<UpdateInstallResult, String> {
    let settings = state.store.get_settings();
    updater::download_and_install_update(&app, state.sync.http_client(), &settings, &info).await
}

#[tauri::command]
pub async fn discover_server(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Option<DiscoveredServer>, String> {
    let found = tokio::task::spawn_blocking(discovery::discover_server)
        .await
        .map_err(|e| format!("Ошибка поиска сервера: {e}"))?;
    if let Some(ref srv) = found {
        let mut settings = state.store.get_settings();
        settings.server_url = srv.url.clone();
        state.store.update_settings(settings)?;
        state.sync.sync_once(&app, &state.store).await;
    }
    Ok(found)
}

#[tauri::command]
pub fn toggle_theme(state: State<'_, AppState>, theme: String) -> Result<AppSettings, String> {
    let mut settings = state.store.get_settings();
    settings.theme = if theme == "dark" {
        "dark".to_string()
    } else {
        "light".to_string()
    };
    state.store.update_settings(settings)
}
