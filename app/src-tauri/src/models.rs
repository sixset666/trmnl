use chrono::Utc;
use serde::{Deserialize, Serialize};

pub const DEFAULT_LIST_ID: &str = "tasks";
pub const DEFAULT_SERVER_URL: &str = "http://192.168.100.64:8090";

pub fn now_ms() -> i64 {
    Utc::now().timestamp_millis()
}

pub fn now_iso() -> String {
    chrono::Local::now().format("%Y-%m-%d %H:%M:%S").to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TodoStep {
    pub id: String,
    pub text: String,
    pub done: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TodoList {
    pub id: String,
    pub title: String,
    pub color: String,
    #[serde(default = "default_list_icon")]
    pub icon: String,
    pub updated_at: i64,
    #[serde(default)]
    pub deleted: bool,
    #[serde(default)]
    pub pending_sync: bool,
}

fn default_list_icon() -> String {
    "list".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TodoItem {
    pub id: String,
    #[serde(default = "default_list_id")]
    pub list_id: String,
    pub text: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub done: bool,
    #[serde(default)]
    pub important: bool,
    #[serde(default = "default_priority")]
    pub priority: String,
    #[serde(default = "default_true")]
    pub my_day: bool,
    #[serde(default)]
    pub due_date: Option<String>,
    #[serde(default)]
    pub steps: Vec<TodoStep>,
    #[serde(default = "now_iso")]
    pub created_at: String,
    pub updated_at: i64,
    #[serde(default)]
    pub deleted: bool,
    #[serde(default)]
    pub pending_sync: bool,
}

fn default_list_id() -> String {
    DEFAULT_LIST_ID.to_string()
}

fn default_priority() -> String {
    "normal".to_string()
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSettings {
    pub server_url: String,
    pub poll_interval_sec: u64,
    pub device_name: String,
    pub theme: String,
}

impl Default for AppSettings {
    fn default() -> Self {
        let device_name = if cfg!(target_os = "android") {
            "TRMNL-Android".to_string()
        } else {
            "TRMNL-Desktop".to_string()
        };
        Self {
            server_url: DEFAULT_SERVER_URL.to_string(),
            poll_interval_sec: 5,
            device_name,
            theme: "light".to_string(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PersistedData {
    pub client_id: String,
    pub settings: AppSettings,
    pub lists: Vec<TodoList>,
    pub todos: Vec<TodoItem>,
    pub last_sync_ms: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SyncStatus {
    pub online: bool,
    pub syncing: bool,
    pub pending_count: usize,
    pub last_sync_ms: Option<i64>,
    pub last_error: Option<String>,
    pub server_url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSnapshot {
    pub client_id: String,
    pub settings: AppSettings,
    pub lists: Vec<TodoList>,
    pub todos: Vec<TodoItem>,
    pub sync_status: SyncStatus,
}

#[derive(Debug, Deserialize)]
pub struct CreateTodoInput {
    pub text: String,
    pub list_id: Option<String>,
    pub important: Option<bool>,
    pub my_day: Option<bool>,
    pub due_date: Option<String>,
    pub note: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct UpdateTodoInput {
    pub id: String,
    pub text: Option<String>,
    pub note: Option<String>,
    pub done: Option<bool>,
    pub important: Option<bool>,
    pub my_day: Option<bool>,
    pub due_date: Option<String>,
    pub clear_due_date: Option<bool>,
    pub list_id: Option<String>,
    pub steps: Option<Vec<TodoStep>>,
}

#[derive(Debug, Serialize)]
pub struct SyncRequest {
    pub client_id: String,
    pub todos: Vec<TodoItem>,
    pub lists: Vec<TodoList>,
}

#[derive(Debug, Deserialize)]
pub struct SyncResponse {
    pub ok: bool,
    #[serde(default)]
    pub server_time_ms: i64,
    #[serde(default)]
    pub todos: Vec<TodoItem>,
    #[serde(default)]
    pub lists: Vec<TodoList>,
}

#[derive(Debug, Serialize)]
pub struct PingResult {
    pub ok: bool,
    pub latency_ms: u64,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiParsedTask {
    pub text: String,
    #[serde(default)]
    pub important: bool,
    #[serde(default = "default_true")]
    pub my_day: bool,
    #[serde(default)]
    pub due_date: Option<String>,
    #[serde(default = "default_list_id")]
    pub list_id: String,
    #[serde(default)]
    pub note: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiParseResult {
    pub ok: bool,
    #[serde(default)]
    pub tasks: Vec<AiParsedTask>,
    #[serde(default)]
    pub used_llm: bool,
    #[serde(default)]
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiStepsResult {
    pub ok: bool,
    #[serde(default)]
    pub steps: Vec<String>,
    #[serde(default)]
    pub used_llm: bool,
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiAction {
    pub tool: String,
    #[serde(default)]
    pub error: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AiCommandResult {
    pub ok: bool,
    #[serde(default)]
    pub reply: String,
    #[serde(default)]
    pub actions: Vec<AiAction>,
    #[serde(default)]
    pub used_llm: bool,
}
