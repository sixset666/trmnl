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
    #[serde(default)]
    pub completed_at: Option<String>,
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
    #[serde(default = "default_github_repo")]
    pub github_repo: String,
    #[serde(default)]
    pub github_token: String,
    #[serde(default = "default_true")]
    pub auto_check_updates: bool,
    #[serde(default = "default_true")]
    pub hotkeys_enabled: bool,
    #[serde(default)]
    pub hotkeys_extra_shift: bool,
    #[serde(default)]
    pub hotkey_bindings: std::collections::HashMap<String, String>,
}

pub fn default_github_repo() -> String {
    "sixset666/trmnl".to_string()
}

impl Default for AppSettings {
    fn default() -> Self {
        let device_name = if cfg!(target_os = "android") {
            "Делюги-Android".to_string()
        } else {
            "Делюги-ПК".to_string()
        };
        Self {
            server_url: DEFAULT_SERVER_URL.to_string(),
            poll_interval_sec: 5,
            device_name,
            theme: "light".to_string(),
            github_repo: default_github_repo(),
            github_token: String::new(),
            auto_check_updates: true,
            hotkeys_enabled: true,
            hotkeys_extra_shift: false,
            hotkey_bindings: std::collections::HashMap::new(),
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct UserStats {
    #[serde(default)]
    pub total_completed: u64,
    #[serde(default)]
    pub completed_dates: Vec<String>,
    #[serde(default)]
    pub best_streak: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StatsSummary {
    pub total_completed: u64,
    pub streak_days: u64,
    pub best_streak: u64,
    pub completed_today: u64,
    pub rank_level: u8,
    pub rank_title: String,
    pub rank_short: String,
    pub has_crown: bool,
    pub next_rank_at: Option<u64>,
    pub next_rank_title: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FocusState {
    #[serde(default)]
    pub active: bool,
    #[serde(default = "default_focus_phase")]
    pub phase: String,
    #[serde(default)]
    pub task_id: Option<String>,
    #[serde(default)]
    pub task_text: String,
    #[serde(default = "default_work_sec")]
    pub work_sec: u64,
    #[serde(default = "default_break_sec")]
    pub break_sec: u64,
    #[serde(default)]
    pub started_at: Option<f64>,
    #[serde(default)]
    pub ends_at: Option<f64>,
    #[serde(default)]
    pub completed_sessions: u64,
    #[serde(default)]
    pub remaining_sec: u64,
}

fn default_focus_phase() -> String {
    "work".to_string()
}

fn default_work_sec() -> u64 {
    1500
}

fn default_break_sec() -> u64 {
    300
}

impl Default for FocusState {
    fn default() -> Self {
        Self {
            active: false,
            phase: default_focus_phase(),
            task_id: None,
            task_text: String::new(),
            work_sec: default_work_sec(),
            break_sec: default_break_sec(),
            started_at: None,
            ends_at: None,
            completed_sessions: 0,
            remaining_sec: default_work_sec(),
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
    #[serde(default)]
    pub stats: UserStats,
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
    pub profile: Option<crate::profiles::ProfileInfo>,
    pub client_id: String,
    pub settings: AppSettings,
    pub lists: Vec<TodoList>,
    pub todos: Vec<TodoItem>,
    pub sync_status: SyncStatus,
    pub stats: StatsSummary,
    pub focus: FocusState,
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
    pub profile_id: Option<String>,
    #[serde(default)]
    pub server_time_ms: i64,
    #[serde(default)]
    pub todos: Vec<TodoItem>,
    #[serde(default)]
    pub lists: Vec<TodoList>,
    #[serde(default)]
    pub stats: Option<UserStats>,
    #[serde(default)]
    pub focus: Option<FocusState>,
}

#[derive(Debug, Deserialize)]
pub struct FocusApiResponse {
    pub ok: bool,
    #[serde(default)]
    pub focus: FocusState,
}

#[derive(Debug, Serialize)]
pub struct PingResult {
    pub ok: bool,
    pub latency_ms: u64,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInfo {
    pub current_version: String,
    pub latest_version: String,
    pub has_update: bool,
    pub release_name: String,
    pub notes: String,
    pub asset_name: Option<String>,
    pub asset_size: u64,
    pub download_url: Option<String>,
    pub use_auth_header: bool,
    pub source: String,
    pub html_url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInstallResult {
    pub ok: bool,
    pub mode: String,
    pub message: String,
    pub apk_path: Option<String>,
}
