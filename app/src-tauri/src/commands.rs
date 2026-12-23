use std::sync::Arc;

use tauri::{AppHandle, State};

use crate::models::{
    AppSettings, AppSnapshot, CreateTodoInput, PingResult, SyncStatus, TodoItem, TodoList,
    UpdateTodoInput,
};
use crate::store::LocalStore;
use crate::sync::SyncHandle;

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
