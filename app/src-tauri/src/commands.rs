use std::sync::Arc;

use tauri::{AppHandle, State};

use crate::models::{
    AiCommandResult, AiStepsResult, AppSettings, AppSnapshot, CreateTodoInput, PingResult,
    SyncStatus, TodoItem, TodoList, UpdateTodoInput,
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

#[tauri::command]
pub async fn ai_parse_tasks(
    state: State<'_, AppState>,
    text: String,
) -> Result<serde_json::Value, String> {
    let server_url = state.store.get_settings().server_url;
    let res = state.sync.ai_parse_tasks(&server_url, &text).await?;
    let mut created = Vec::new();
    for t in res.tasks {
        if let Ok(item) = state.store.create_todo(CreateTodoInput {
            text: t.text,
            list_id: Some(t.list_id),
            important: Some(t.important),
            my_day: Some(t.my_day),
            due_date: t.due_date,
            note: if t.note.is_empty() { None } else { Some(t.note) },
        }) {
            created.push(item);
        }
    }
    if !created.is_empty() {
        state.sync.trigger();
    }
    Ok(serde_json::json!({
        "ok": true,
        "created": created,
        "used_llm": res.used_llm,
        "message": res.message,
    }))
}

#[tauri::command]
pub async fn ai_breakdown_steps(
    state: State<'_, AppState>,
    text: String,
    note: Option<String>,
) -> Result<AiStepsResult, String> {
    let server_url = state.store.get_settings().server_url;
    state
        .sync
        .ai_breakdown_steps(&server_url, &text, note.as_deref().unwrap_or(""))
        .await
}

#[tauri::command]
pub async fn ai_command(
    app: AppHandle,
    state: State<'_, AppState>,
    prompt: String,
) -> Result<AiCommandResult, String> {
    let server_url = state.store.get_settings().server_url;
    let res = state.sync.ai_command(&server_url, &prompt).await?;
    // После выполнения MCP-команды на сервере сразу подтягиваем изменения в приложение
    state.sync.sync_once(&app, &state.store).await;
    Ok(res)
}
