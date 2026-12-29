use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::Mutex;

use chrono::{Duration as ChronoDuration, Local, NaiveDate};
use uuid::Uuid;

use crate::models::{
    now_iso, now_ms, AppSettings, AppSnapshot, CreateTodoInput, FocusState, PersistedData,
    StatsSummary, SyncResponse, SyncStatus, TodoItem, TodoList, UpdateTodoInput, UserStats,
    DEFAULT_LIST_ID,
};

fn default_lists(ts: i64) -> Vec<TodoList> {
    vec![TodoList {
        id: DEFAULT_LIST_ID.to_string(),
        title: "Задачи".to_string(),
        color: "#2564cf".to_string(),
        icon: "home".to_string(),
        updated_at: ts,
        deleted: false,
        pending_sync: false,
    }]
}

fn default_persisted() -> PersistedData {
    let ts = now_ms();
    let settings = AppSettings::default();
    PersistedData {
        client_id: format!(
            "{}-{}",
            settings.device_name,
            &Uuid::new_v4().to_string()[..8]
        ),
        settings,
        lists: default_lists(ts),
        todos: Vec::new(),
        last_sync_ms: None,
        stats: UserStats::default(),
    }
}

pub fn compute_streak(dates: &[String], today: NaiveDate) -> u64 {
    let valid: HashSet<NaiveDate> = dates
        .iter()
        .filter_map(|s| {
            let prefix: String = s.chars().take(10).collect();
            NaiveDate::parse_from_str(&prefix, "%Y-%m-%d").ok()
        })
        .collect();
    if valid.is_empty() {
        return 0;
    }
    let mut cursor = if valid.contains(&today) {
        today
    } else if valid.contains(&(today - ChronoDuration::days(1))) {
        today - ChronoDuration::days(1)
    } else {
        return 0;
    };
    let mut streak = 0u64;
    while valid.contains(&cursor) {
        streak += 1;
        cursor -= ChronoDuration::days(1);
    }
    streak
}

pub fn build_stats_summary(raw: &UserStats, todos: &[TodoItem], today: NaiveDate) -> StatsSummary {
    let today_str = today.format("%Y-%m-%d").to_string();
    let active_done = todos.iter().filter(|t| !t.deleted && t.done).count() as u64;
    let total_completed = raw.total_completed.max(active_done);
    let streak_days = compute_streak(&raw.completed_dates, today);
    let best_streak = raw.best_streak.max(streak_days);

    let mut completed_today = todos
        .iter()
        .filter(|t| {
            !t.deleted
                && t.done
                && t.completed_at
                    .as_deref()
                    .map(|s| s.starts_with(&today_str))
                    .unwrap_or(false)
        })
        .count() as u64;
    if completed_today == 0
        && raw
            .completed_dates
            .iter()
            .any(|d| d.starts_with(&today_str))
    {
        completed_today = 1;
    }

    let ranks: [(u64, u8, &str, &str, bool); 5] = [
        (0, 1, "Стажёр по делюгам", "Стажёр", false),
        (5, 2, "Темщик", "Темщик", false),
        (20, 3, "Решала", "Решала", false),
        (50, 4, "Кот-директор", "Директор", true),
        (100, 5, "Крёстный кот", "Крёстный", true),
    ];
    let mut current = ranks[0];
    let mut next_rank: Option<(u64, &str)> = None;
    for (idx, r) in ranks.iter().enumerate() {
        if total_completed >= r.0 {
            current = *r;
            next_rank = ranks.get(idx + 1).map(|nr| (nr.0, nr.2));
        }
    }

    StatsSummary {
        total_completed,
        streak_days,
        best_streak,
        completed_today,
        rank_level: current.1,
        rank_title: current.2.to_string(),
        rank_short: current.3.to_string(),
        has_crown: current.4,
        next_rank_at: next_rank.map(|x| x.0),
        next_rank_title: next_rank.map(|x| x.1.to_string()),
    }
}

pub struct LocalStore {
    path: PathBuf,
    data: Mutex<PersistedData>,
    status: Mutex<SyncStatus>,
    focus: Mutex<FocusState>,
}

impl LocalStore {
    pub fn open(path: PathBuf) -> Self {
        let loaded = if path.exists() {
            fs::read_to_string(&path)
                .ok()
                .and_then(|s| serde_json::from_str::<PersistedData>(&s).ok())
                .unwrap_or_else(default_persisted)
        } else {
            default_persisted()
        };

        let pending = count_pending(&loaded);
        let status = SyncStatus {
            online: false,
            syncing: false,
            pending_count: pending,
            last_sync_ms: loaded.last_sync_ms,
            last_error: None,
            server_url: loaded.settings.server_url.clone(),
        };

        let store = Self {
            path,
            data: Mutex::new(loaded),
            status: Mutex::new(status),
            focus: Mutex::new(FocusState::default()),
        };
        let _ = store.save_current();
        store
    }

    fn save_data(&self, data: &PersistedData) -> Result<(), String> {
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| format!("Не удалось создать папку данных: {e}"))?;
        }
        let tmp = self.path.with_extension("json.tmp");
        let serialized = serde_json::to_string_pretty(data)
            .map_err(|e| format!("Ошибка сериализации хранилища: {e}"))?;
        fs::write(&tmp, serialized).map_err(|e| format!("Ошибка записи store.json.tmp: {e}"))?;
        fs::rename(&tmp, &self.path).map_err(|e| format!("Ошибка сохранения store.json: {e}"))?;
        Ok(())
    }

    fn save_current(&self) -> Result<(), String> {
        let guard = self.data.lock().map_err(|_| "Mutex poisoned".to_string())?;
        self.save_data(&guard)
    }

    pub fn snapshot(&self) -> AppSnapshot {
        let data = self.data.lock().unwrap();
        let mut status = self.status.lock().unwrap().clone();
        status.pending_count = count_pending(&data);
        status.last_sync_ms = data.last_sync_ms;
        status.server_url = data.settings.server_url.clone();

        let lists = data.lists.iter().filter(|l| !l.deleted).cloned().collect();
        let mut todos: Vec<TodoItem> = data.todos.iter().filter(|t| !t.deleted).cloned().collect();
        todos.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
        let stats = build_stats_summary(&data.stats, &data.todos, Local::now().date_naive());
        let focus = self.focus.lock().unwrap().clone();

        AppSnapshot {
            profile: None,
            client_id: data.client_id.clone(),
            settings: data.settings.clone(),
            lists,
            todos,
            sync_status: status,
            stats,
            focus,
        }
    }

    pub fn set_focus(&self, next: FocusState) {
        *self.focus.lock().unwrap() = next;
    }

    pub fn get_settings(&self) -> AppSettings {
        self.data.lock().unwrap().settings.clone()
    }

    pub fn get_sync_status(&self) -> SyncStatus {
        let data = self.data.lock().unwrap();
        let mut st = self.status.lock().unwrap().clone();
        st.pending_count = count_pending(&data);
        st.last_sync_ms = data.last_sync_ms;
        st.server_url = data.settings.server_url.clone();
        st
    }

    pub fn set_sync_state(
        &self,
        online: bool,
        syncing: bool,
        last_error: Option<String>,
    ) -> SyncStatus {
        let pending = {
            let data = self.data.lock().unwrap();
            count_pending(&data)
        };
        let last_sync = self.data.lock().unwrap().last_sync_ms;
        let server_url = self.data.lock().unwrap().settings.server_url.clone();

        let mut st = self.status.lock().unwrap();
        st.online = online;
        st.syncing = syncing;
        st.last_error = last_error;
        st.pending_count = pending;
        st.last_sync_ms = last_sync;
        st.server_url = server_url;
        st.clone()
    }

    pub fn update_settings(&self, mut settings: AppSettings) -> Result<AppSettings, String> {
        crate::hotkeys::validate(&settings)?;
        settings.server_url = settings.server_url.trim().trim_end_matches('/').to_string();
        if settings.server_url.is_empty() {
            return Err("Укажите адрес сервера (например http://192.168.1.50:8090)".to_string());
        }
        if !settings.server_url.starts_with("http://")
            && !settings.server_url.starts_with("https://")
        {
            settings.server_url = format!("http://{}", settings.server_url);
        }
        settings.poll_interval_sec = settings.poll_interval_sec.clamp(2, 120);
        if settings.device_name.trim().is_empty() {
            settings.device_name = "Делюги".to_string();
        }
        if settings.theme != "dark" {
            settings.theme = "light".to_string();
        }
        settings.github_repo = settings.github_repo.trim().trim_matches('/').to_string();
        if settings.github_repo.is_empty() {
            settings.github_repo = crate::models::default_github_repo();
        }
        settings.github_token = settings.github_token.trim().to_string();

        let mut data = self.data.lock().unwrap();
        data.settings = settings.clone();
        self.save_data(&data)?;

        let mut st = self.status.lock().unwrap();
        st.server_url = settings.server_url.clone();
        Ok(settings)
    }

    pub fn create_list(&self, title: String, color: Option<String>) -> Result<TodoList, String> {
        let cleaned = title.trim().to_string();
        if cleaned.is_empty() {
            return Err("Введите название списка".to_string());
        }
        let col = color.unwrap_or_else(|| "#2564cf".to_string());
        let item = TodoList {
            id: format!("list-{}", &Uuid::new_v4().to_string()[..8]),
            title: cleaned,
            color: col,
            icon: "list".to_string(),
            updated_at: now_ms(),
            deleted: false,
            pending_sync: true,
        };
        let mut data = self.data.lock().unwrap();
        data.lists.push(item.clone());
        self.save_data(&data)?;
        Ok(item)
    }

    pub fn delete_list(&self, list_id: &str) -> Result<bool, String> {
        if list_id == DEFAULT_LIST_ID {
            return Err("Основной список «Задачи» нельзя удалить".to_string());
        }
        let ts = now_ms();
        let mut data = self.data.lock().unwrap();
        let mut found = false;
        for lst in &mut data.lists {
            if lst.id == list_id && !lst.deleted {
                lst.deleted = true;
                lst.updated_at = ts;
                lst.pending_sync = true;
                found = true;
            }
        }
        if found {
            for t in &mut data.todos {
                if t.list_id == list_id && !t.deleted {
                    t.list_id = DEFAULT_LIST_ID.to_string();
                    t.updated_at = ts;
                    t.pending_sync = true;
                }
            }
            self.save_data(&data)?;
        }
        Ok(found)
    }

    pub fn create_todo(&self, input: CreateTodoInput) -> Result<TodoItem, String> {
        let text = input.text.trim().to_string();
        if text.is_empty() {
            return Err("Введите текст задачи".to_string());
        }
        let important = input.important.unwrap_or(false);
        let item = TodoItem {
            id: format!("todo-{}", &Uuid::new_v4().to_string()[..8]),
            list_id: input.list_id.unwrap_or_else(|| DEFAULT_LIST_ID.to_string()),
            text,
            note: input.note.unwrap_or_default(),
            done: false,
            important,
            priority: if important {
                "high".to_string()
            } else {
                "normal".to_string()
            },
            my_day: input.my_day.unwrap_or(true),
            due_date: input.due_date.and_then(|d| {
                let s = d.trim().to_string();
                if s.is_empty() {
                    None
                } else {
                    Some(s.chars().take(10).collect())
                }
            }),
            steps: Vec::new(),
            created_at: now_iso(),
            updated_at: now_ms(),
            deleted: false,
            pending_sync: true,
            completed_at: None,
        };
        let mut data = self.data.lock().unwrap();
        data.todos.insert(0, item.clone());
        self.save_data(&data)?;
        Ok(item)
    }

    pub fn update_todo(&self, input: UpdateTodoInput) -> Result<TodoItem, String> {
        let mut data = self.data.lock().unwrap();
        let target = data
            .todos
            .iter_mut()
            .find(|t| t.id == input.id && !t.deleted)
            .ok_or_else(|| "Задача не найдена".to_string())?;

        if let Some(text) = input.text {
            let cleaned = text.trim().to_string();
            if cleaned.is_empty() {
                return Err("Текст задачи не может быть пустым".to_string());
            }
            target.text = cleaned;
        }
        if let Some(note) = input.note {
            target.note = note;
        }
        let mut completed_now = false;
        if let Some(done) = input.done {
            let was_done = target.done;
            target.done = done;
            if done && !was_done {
                target.completed_at = Some(now_iso());
                completed_now = true;
            } else if !done && was_done {
                target.completed_at = None;
            }
        }
        if let Some(important) = input.important {
            target.important = important;
            target.priority = if important {
                "high".to_string()
            } else {
                "normal".to_string()
            };
        }
        if let Some(my_day) = input.my_day {
            target.my_day = my_day;
        }
        if input.clear_due_date.unwrap_or(false) {
            target.due_date = None;
        } else if let Some(due) = input.due_date {
            let trimmed = due.trim().to_string();
            target.due_date = if trimmed.is_empty() {
                None
            } else {
                Some(trimmed.chars().take(10).collect())
            };
        }
        if let Some(list_id) = input.list_id {
            if !list_id.trim().is_empty() {
                target.list_id = list_id.trim().to_string();
            }
        }
        if let Some(steps) = input.steps {
            target.steps = steps;
        }
        target.updated_at = now_ms();
        target.pending_sync = true;

        let cloned = target.clone();
        if completed_now {
            let today = Local::now().date_naive();
            let today_str = today.format("%Y-%m-%d").to_string();
            data.stats.total_completed = data.stats.total_completed.saturating_add(1);
            if !data
                .stats
                .completed_dates
                .iter()
                .any(|d| d.starts_with(&today_str))
            {
                data.stats.completed_dates.push(today_str);
                data.stats.completed_dates.sort();
                if data.stats.completed_dates.len() > 365 {
                    let drop_n = data.stats.completed_dates.len() - 365;
                    data.stats.completed_dates.drain(..drop_n);
                }
            }
            let streak = compute_streak(&data.stats.completed_dates, today);
            data.stats.best_streak = data.stats.best_streak.max(streak);
        }
        self.save_data(&data)?;
        Ok(cloned)
    }

    pub fn delete_todo(&self, todo_id: &str) -> Result<bool, String> {
        let mut data = self.data.lock().unwrap();
        let mut found = false;
        for t in &mut data.todos {
            if t.id == todo_id && !t.deleted {
                t.deleted = true;
                t.updated_at = now_ms();
                t.pending_sync = true;
                found = true;
            }
        }
        if found {
            self.save_data(&data)?;
        }
        Ok(found)
    }

    /// Возвращает снимок несинхронизированных записей и их версий updated_at.
    pub fn collect_pending_payload(
        &self,
    ) -> (
        String,
        Vec<TodoItem>,
        Vec<TodoList>,
        HashMap<String, i64>,
        HashMap<String, i64>,
    ) {
        let data = self.data.lock().unwrap();
        let pending_todos: Vec<TodoItem> = data
            .todos
            .iter()
            .filter(|t| t.pending_sync)
            .cloned()
            .collect();
        let pending_lists: Vec<TodoList> = data
            .lists
            .iter()
            .filter(|l| l.pending_sync)
            .cloned()
            .collect();
        let todo_versions = pending_todos
            .iter()
            .map(|t| (t.id.clone(), t.updated_at))
            .collect();
        let list_versions = pending_lists
            .iter()
            .map(|l| (l.id.clone(), l.updated_at))
            .collect();
        (
            data.client_id.clone(),
            pending_todos,
            pending_lists,
            todo_versions,
            list_versions,
        )
    }

    /// Применяет ответ /api/sync с защитой от перезаписи локальных правок, сделанных во время запроса.
    pub fn apply_sync_response(
        &self,
        sent_todo_versions: &HashMap<String, i64>,
        sent_list_versions: &HashMap<String, i64>,
        resp: SyncResponse,
    ) -> Result<bool, String> {
        let mut data = self.data.lock().unwrap();
        let mut changed = false;

        // 1. Мержим списки
        let mut local_lists: HashMap<String, TodoList> =
            data.lists.drain(..).map(|l| (l.id.clone(), l)).collect();

        for mut srv in resp.lists {
            srv.pending_sync = false;
            match local_lists.get(&srv.id) {
                Some(loc) if loc.pending_sync => {
                    let sent_ts = sent_list_versions.get(&srv.id).copied();
                    // Если пользователь не редактировал список во время запроса — принимаем серверную версию
                    if sent_ts == Some(loc.updated_at) && srv.updated_at >= loc.updated_at {
                        local_lists.insert(srv.id.clone(), srv);
                        changed = true;
                    }
                    // Иначе оставляем более свежую локальную версию с pending_sync = true
                }
                Some(loc) => {
                    if srv.updated_at > loc.updated_at
                        || srv.title != loc.title
                        || srv.color != loc.color
                        || srv.deleted != loc.deleted
                    {
                        local_lists.insert(srv.id.clone(), srv);
                        changed = true;
                    }
                }
                None => {
                    local_lists.insert(srv.id.clone(), srv);
                    changed = true;
                }
            }
        }
        // Сбрасываем pending_sync для отправленных списков, которые не изменялись во время полёта
        for (id, sent_ts) in sent_list_versions {
            if let Some(loc) = local_lists.get_mut(id) {
                if loc.pending_sync && loc.updated_at == *sent_ts {
                    loc.pending_sync = false;
                    changed = true;
                }
            }
        }
        let mut merged_lists: Vec<TodoList> = local_lists.into_values().collect();
        merged_lists.sort_by(|a, b| a.id.cmp(&b.id));
        if !merged_lists.iter().any(|l| l.id == DEFAULT_LIST_ID) {
            merged_lists.insert(0, default_lists(now_ms())[0].clone());
        }
        data.lists = merged_lists;

        // 2. Мержим задачи
        let mut local_todos: HashMap<String, TodoItem> =
            data.todos.drain(..).map(|t| (t.id.clone(), t)).collect();

        for mut srv in resp.todos {
            srv.pending_sync = false;
            match local_todos.get(&srv.id) {
                Some(loc) if loc.pending_sync => {
                    let sent_ts = sent_todo_versions.get(&srv.id).copied();
                    if sent_ts == Some(loc.updated_at) && srv.updated_at >= loc.updated_at {
                        local_todos.insert(srv.id.clone(), srv);
                        changed = true;
                    }
                }
                Some(loc) => {
                    if srv.updated_at > loc.updated_at
                        || srv.done != loc.done
                        || srv.text != loc.text
                        || srv.deleted != loc.deleted
                        || srv.important != loc.important
                        || srv.my_day != loc.my_day
                        || srv.note != loc.note
                    {
                        local_todos.insert(srv.id.clone(), srv);
                        changed = true;
                    }
                }
                None => {
                    local_todos.insert(srv.id.clone(), srv);
                    changed = true;
                }
            }
        }
        for (id, sent_ts) in sent_todo_versions {
            if let Some(loc) = local_todos.get_mut(id) {
                if loc.pending_sync && loc.updated_at == *sent_ts {
                    loc.pending_sync = false;
                    changed = true;
                }
            }
        }

        let mut merged_todos: Vec<TodoItem> = local_todos.into_values().collect();
        merged_todos.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
        data.todos = merged_todos;
        if let Some(srv_stats) = resp.stats {
            let prev_total = data.stats.total_completed;
            let prev_dates_len = data.stats.completed_dates.len();
            let prev_best = data.stats.best_streak;

            let mut merged_dates: HashSet<String> = data
                .stats
                .completed_dates
                .iter()
                .chain(srv_stats.completed_dates.iter())
                .map(|s| s.chars().take(10).collect())
                .collect();
            let mut sorted_dates: Vec<String> = merged_dates.drain().collect();
            sorted_dates.sort();
            if sorted_dates.len() > 365 {
                let drop_n = sorted_dates.len() - 365;
                sorted_dates.drain(..drop_n);
            }
            data.stats.completed_dates = sorted_dates;
            data.stats.total_completed = data.stats.total_completed.max(srv_stats.total_completed);
            data.stats.best_streak = data.stats.best_streak.max(srv_stats.best_streak);

            if data.stats.total_completed != prev_total
                || data.stats.completed_dates.len() != prev_dates_len
                || data.stats.best_streak != prev_best
            {
                changed = true;
            }
        }
        if let Some(srv_focus) = resp.focus {
            let mut cur_focus = self.focus.lock().unwrap();
            if cur_focus.active != srv_focus.active
                || cur_focus.phase != srv_focus.phase
                || cur_focus.task_text != srv_focus.task_text
                || cur_focus.ends_at != srv_focus.ends_at
            {
                changed = true;
            }
            *cur_focus = srv_focus;
        }
        data.last_sync_ms = Some(if resp.server_time_ms > 0 {
            resp.server_time_ms
        } else {
            now_ms()
        });

        self.save_data(&data)?;
        Ok(changed)
    }
}

fn count_pending(data: &PersistedData) -> usize {
    let t = data.todos.iter().filter(|x| x.pending_sync).count();
    let l = data.lists.iter().filter(|x| x.pending_sync).count();
    t + l
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_store() -> (LocalStore, PathBuf) {
        let dir = std::env::temp_dir().join(format!("trmnl_store_test_{}", Uuid::new_v4()));
        let path = dir.join("store.json");
        (LocalStore::open(path.clone()), path)
    }

    #[test]
    fn offline_create_marks_pending_and_persists() {
        let (store, path) = temp_store();
        let created = store
            .create_todo(CreateTodoInput {
                text: "Купить молоко".into(),
                list_id: None,
                important: Some(true),
                my_day: Some(true),
                due_date: None,
                note: Some("2 литра".into()),
            })
            .unwrap();
        assert!(created.pending_sync);
        assert_eq!(store.get_sync_status().pending_count, 1);

        // Повторное открытие файла сохраняет pending_sync
        let reopened = LocalStore::open(path.clone());
        let snap = reopened.snapshot();
        assert_eq!(snap.todos.len(), 1);
        assert_eq!(snap.todos[0].text, "Купить молоко");
        assert!(snap.todos[0].pending_sync);
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn sync_clears_pending_and_merges_remote() {
        let (store, path) = temp_store();
        let local = store
            .create_todo(CreateTodoInput {
                text: "Локальная".into(),
                list_id: None,
                important: Some(false),
                my_day: Some(true),
                due_date: None,
                note: None,
            })
            .unwrap();
        let (_, _, _, tv, lv) = store.collect_pending_payload();

        let remote_only = TodoItem {
            id: "todo-remote".into(),
            list_id: DEFAULT_LIST_ID.into(),
            text: "С сервера".into(),
            note: "".into(),
            done: false,
            important: false,
            priority: "normal".into(),
            my_day: true,
            due_date: None,
            steps: vec![],
            created_at: now_iso(),
            updated_at: now_ms() + 10,
            deleted: false,
            pending_sync: false,
            completed_at: None,
        };

        let resp = SyncResponse {
            ok: true,
            profile_id: None,
            server_time_ms: now_ms(),
            todos: vec![local.clone(), remote_only],
            lists: vec![],
            stats: None,
            focus: None,
        };
        let changed = store.apply_sync_response(&tv, &lv, resp).unwrap();
        assert!(changed);
        assert_eq!(store.get_sync_status().pending_count, 0);
        assert_eq!(store.snapshot().todos.len(), 2);
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn sync_preserves_edit_made_during_flight() {
        let (store, path) = temp_store();
        let t = store
            .create_todo(CreateTodoInput {
                text: "Черновик".into(),
                list_id: None,
                important: Some(false),
                my_day: Some(true),
                due_date: None,
                note: None,
            })
            .unwrap();
        let (_, _, _, tv, lv) = store.collect_pending_payload();

        // Пользователь успел отредактировать задачу, пока запрос летел по сети
        std::thread::sleep(std::time::Duration::from_millis(5));
        store
            .update_todo(UpdateTodoInput {
                id: t.id.clone(),
                text: Some("Финальная версия".into()),
                note: None,
                done: None,
                important: None,
                my_day: None,
                due_date: None,
                clear_due_date: None,
                list_id: None,
                steps: None,
            })
            .unwrap();

        let resp = SyncResponse {
            ok: true,
            profile_id: None,
            server_time_ms: now_ms(),
            todos: vec![t], // старая версия
            lists: vec![],
            stats: None,
            focus: None,
        };
        store.apply_sync_response(&tv, &lv, resp).unwrap();
        let snap = store.snapshot();
        assert_eq!(snap.todos[0].text, "Финальная версия");
        assert!(snap.todos[0].pending_sync);
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn tombstone_delete_marks_pending() {
        let (store, path) = temp_store();
        let t = store
            .create_todo(CreateTodoInput {
                text: "Удалить меня".into(),
                list_id: None,
                important: Some(false),
                my_day: Some(true),
                due_date: None,
                note: None,
            })
            .unwrap();
        assert!(store.delete_todo(&t.id).unwrap());
        assert_eq!(store.snapshot().todos.len(), 0);
        let (_, pending_todos, _, _, _) = store.collect_pending_payload();
        assert_eq!(pending_todos.len(), 1);
        assert!(pending_todos[0].deleted);
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn completing_task_updates_stats_streak_and_rank() {
        let (store, path) = temp_store();
        let t = store
            .create_todo(CreateTodoInput {
                text: "Закрыть делюгу".into(),
                list_id: None,
                important: Some(true),
                my_day: Some(true),
                due_date: None,
                note: None,
            })
            .unwrap();
        store
            .update_todo(UpdateTodoInput {
                id: t.id.clone(),
                text: None,
                note: None,
                done: Some(true),
                important: None,
                my_day: None,
                due_date: None,
                clear_due_date: None,
                list_id: None,
                steps: None,
            })
            .unwrap();

        let snap = store.snapshot();
        assert_eq!(snap.stats.total_completed, 1);
        assert_eq!(snap.stats.streak_days, 1);
        assert_eq!(snap.stats.rank_level, 1);
        assert_eq!(snap.stats.rank_title, "Стажёр по делюгам");

        // Проверяем порог следующего ранга
        let mut raw = UserStats {
            total_completed: 52,
            completed_dates: vec![
                "2026-12-21".into(),
                "2026-12-22".into(),
                "2026-12-23".into(),
            ],
            best_streak: 2,
        };
        let d = NaiveDate::from_ymd_opt(2026, 12, 23).unwrap();
        let summary = build_stats_summary(&raw, &[], d);
        assert_eq!(summary.rank_level, 4);
        assert_eq!(summary.rank_title, "Кот-директор");
        assert!(summary.has_crown);
        assert_eq!(summary.streak_days, 3);
        raw.completed_dates.clear();
        assert_eq!(compute_streak(&raw.completed_dates, d), 0);
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }
}
