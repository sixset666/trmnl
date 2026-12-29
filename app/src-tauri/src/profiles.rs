use serde::{Deserialize, Serialize};
use std::{
    fs,
    path::PathBuf,
    sync::{Arc, Mutex},
};
use tauri::{AppHandle, Emitter, State};

use crate::{commands::AppState, models::AppSnapshot, store::LocalStore};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProfileInfo {
    pub id: String,
    pub name: String,
    pub server_url: String,
}

#[derive(Clone, Serialize, Deserialize)]
struct SavedProfile {
    #[serde(flatten)]
    info: ProfileInfo,
    token: String,
}

#[derive(Default, Serialize, Deserialize)]
struct Catalog {
    profiles: Vec<SavedProfile>,
    selected: Option<String>,
}

#[derive(Clone)]
pub struct ActiveProfile {
    pub info: Option<ProfileInfo>,
    pub token: String,
    pub store: Arc<LocalStore>,
}

pub struct ProfileManager {
    directory: PathBuf,
    catalog: Mutex<Catalog>,
    active: Mutex<ActiveProfile>,
    stores: Mutex<std::collections::HashMap<String, Arc<LocalStore>>>,
}

impl ProfileManager {
    pub fn open(directory: PathBuf) -> Result<Self, String> {
        let path = directory.join("profiles.json");
        let catalog: Catalog = if path.exists() {
            serde_json::from_str(&fs::read_to_string(&path).map_err(|e| e.to_string())?)
                .map_err(|e| format!("Не удалось прочитать профили: {e}"))?
        } else {
            Catalog::default()
        };
        let selected = catalog.selected.clone();
        // Старый общий store.json сохраняем отдельно и никогда не подключаем к чужому профилю.
        let manager = Self {
            active: Mutex::new(ActiveProfile {
                info: None,
                token: String::new(),
                store: Arc::new(LocalStore::open(directory.join("guest.json"))),
            }),
            directory,
            catalog: Mutex::new(catalog),
            stores: Mutex::new(std::collections::HashMap::new()),
        };
        if let Some(id) = selected {
            manager.select(Some(&id))?;
        }
        Ok(manager)
    }

    fn save(&self, catalog: &Catalog) -> Result<(), String> {
        fs::create_dir_all(&self.directory).map_err(|e| e.to_string())?;
        let path = self.directory.join("profiles.json");
        let tmp = path.with_extension("json.tmp");
        fs::write(
            &tmp,
            serde_json::to_vec_pretty(catalog).map_err(|e| e.to_string())?,
        )
        .map_err(|e| format!("Не удалось сохранить профили: {e}"))?;
        fs::rename(tmp, path).map_err(|e| e.to_string())
    }

    pub fn active(&self) -> ActiveProfile {
        self.active.lock().unwrap().clone()
    }

    pub fn require_active(&self) -> Result<ActiveProfile, String> {
        let active = self.active();
        if active.info.is_none() {
            return Err("Выберите профиль".into());
        }
        Ok(active)
    }

    pub fn is_current(&self, active: &ActiveProfile) -> bool {
        Arc::ptr_eq(&self.active.lock().unwrap().store, &active.store)
    }

    pub fn snapshot(&self) -> AppSnapshot {
        let active = self.active();
        let mut snapshot = active.store.snapshot();
        snapshot.profile = active.info;
        snapshot
    }

    pub fn list(&self) -> Vec<ProfileInfo> {
        self.catalog
            .lock()
            .unwrap()
            .profiles
            .iter()
            .map(|p| p.info.clone())
            .collect()
    }

    fn add(&self, profile: SavedProfile) -> Result<(), String> {
        uuid::Uuid::parse_str(&profile.info.id).map_err(|_| "Сервер вернул неверный ID профиля")?;
        let mut catalog = self.catalog.lock().unwrap();
        if let Some(old) = catalog
            .profiles
            .iter_mut()
            .find(|p| p.info.id == profile.info.id)
        {
            if old.token != profile.token {
                return Err("Конфликт ключей профиля".into());
            }
            *old = profile;
        } else {
            catalog.profiles.push(profile);
        }
        self.save(&catalog)
    }

    pub fn select(&self, id: Option<&str>) -> Result<(), String> {
        let mut catalog = self.catalog.lock().unwrap();
        let active = if let Some(id) = id {
            let saved = catalog
                .profiles
                .iter()
                .find(|p| p.info.id == id)
                .ok_or("Профиль не найден на этом компьютере")?;
            uuid::Uuid::parse_str(id).map_err(|_| "Неверный ID профиля")?;
            let store = self
                .stores
                .lock()
                .unwrap()
                .entry(id.to_string())
                .or_insert_with(|| {
                    Arc::new(LocalStore::open(
                        self.directory.join("profiles").join(id).join("store.json"),
                    ))
                })
                .clone();
            let mut settings = store.get_settings();
            settings.server_url = saved.info.server_url.clone();
            store.update_settings(settings)?;
            ActiveProfile {
                info: Some(saved.info.clone()),
                token: saved.token.clone(),
                store,
            }
        } else {
            ActiveProfile {
                info: None,
                token: String::new(),
                store: Arc::new(LocalStore::open(self.directory.join("guest.json"))),
            }
        };
        catalog.selected = id.map(str::to_string);
        self.save(&catalog)?;
        *self.active.lock().unwrap() = active;
        Ok(())
    }
}

#[tauri::command]
pub fn list_profiles(state: State<'_, AppState>) -> Vec<ProfileInfo> {
    state.profiles.list()
}

fn refresh_profile(app: &AppHandle, state: &AppState) -> Result<AppSnapshot, String> {
    let active = state.profiles.active();
    let mut settings = active.store.get_settings();
    if active.info.is_none() {
        settings.hotkeys_enabled = false;
    }
    crate::hotkeys::apply(app, &settings)?;
    state.sync.trigger();
    let snapshot = state.profiles.snapshot();
    let _ = app.emit("data-updated", &snapshot);
    Ok(snapshot)
}

#[tauri::command]
pub async fn select_profile(
    app: AppHandle,
    state: State<'_, AppState>,
    id: Option<String>,
) -> Result<AppSnapshot, String> {
    state.profiles.select(id.as_deref())?;
    refresh_profile(&app, &state)
}

#[tauri::command]
pub async fn add_profile(
    app: AppHandle,
    state: State<'_, AppState>,
    server_url: String,
    name: String,
    token: Option<String>,
) -> Result<AppSnapshot, String> {
    let mut base = server_url.trim().trim_end_matches('/').to_string();
    if !base.starts_with("http://") && !base.starts_with("https://") {
        base = format!("http://{base}");
    }
    let url = reqwest::Url::parse(&base).map_err(|_| "Неверный адрес сервера")?;
    if url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.path() != "/"
    {
        return Err("Укажите адрес сервера без пути, ключей и параметров".into());
    }
    let importing = token.as_ref().is_some_and(|t| !t.trim().is_empty());
    let endpoint = if importing { "select" } else { "create" };
    let body = if importing {
        serde_json::json!({"token": token.unwrap().trim()})
    } else {
        serde_json::json!({"name": name.trim()})
    };
    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "Не удалось создать подключение")?;
    let response = client
        .post(format!("{base}/api/profiles/{endpoint}"))
        .timeout(std::time::Duration::from_secs(8))
        .json(&body)
        .send()
        .await
        .map_err(|_| {
            "Сервер недоступен. Для создания или подключения профиля нужна связь с ним."
        })?;
    let body: serde_json::Value = response
        .json()
        .await
        .map_err(|_| "Сервер не поддерживает профили. Обновите сервер.")?;
    if body["ok"] != true {
        return Err(body["error"]
            .as_str()
            .unwrap_or("Не удалось подключить профиль")
            .into());
    }
    let id = body["user"]["id"]
        .as_str()
        .ok_or("Нет ID профиля")?
        .to_string();
    let profile = SavedProfile {
        info: ProfileInfo {
            id: id.clone(),
            name: body["user"]["name"]
                .as_str()
                .ok_or("Нет имени профиля")?
                .into(),
            server_url: base,
        },
        token: body["token"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("Нет ключа профиля")?
            .into(),
    };
    state.profiles.add(profile)?;
    state.profiles.select(Some(&id))?;
    refresh_profile(&app, &state)
}

#[tauri::command]
pub async fn get_profile_keys(state: State<'_, AppState>) -> Result<serde_json::Value, String> {
    let active = state.profiles.require_active()?;
    let base = &active.info.as_ref().unwrap().server_url;
    let response = state
        .sync
        .http_client()
        .get(format!("{base}/api/account/device"))
        .bearer_auth(&active.token)
        .timeout(std::time::Duration::from_secs(5))
        .send()
        .await
        .map_err(|_| "Сервер недоступен")?;
    if !response.status().is_success() {
        return Err("Сервер не подтвердил профиль".into());
    }
    let body: serde_json::Value = response
        .json()
        .await
        .map_err(|_| "Неверный ответ сервера")?;
    if body["ok"] != true
        || body["user"]["id"].as_str() != Some(active.info.as_ref().unwrap().id.as_str())
        || body["device_token"].as_str().is_none_or(str::is_empty)
    {
        return Err("Сервер не подтвердил ключи выбранного профиля".into());
    }
    if !state.profiles.is_current(&active) {
        return Err("Профиль уже изменён".into());
    }
    Ok(
        serde_json::json!({"profile_token": active.token, "device_token": body["device_token"], "server_url": base}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::CreateTodoInput;

    #[test]
    fn switching_isolates_data_preferences_and_inflight_work() {
        let dir = std::env::temp_dir().join(format!("delugi_profiles_{}", uuid::Uuid::new_v4()));
        let manager = ProfileManager::open(dir.clone()).unwrap();
        assert!(manager.require_active().is_err());
        let a = uuid::Uuid::new_v4().simple().to_string();
        let b = uuid::Uuid::new_v4().simple().to_string();
        for id in [&a, &b] {
            manager
                .add(SavedProfile {
                    info: ProfileInfo {
                        id: id.clone(),
                        name: "Одинаковое имя".into(),
                        server_url: "http://127.0.0.1:8090".into(),
                    },
                    token: format!("token-{id}"),
                })
                .unwrap();
        }
        manager.select(Some(&a)).unwrap();
        let old = manager.active();
        let mut settings = old.store.get_settings();
        settings
            .hotkey_bindings
            .insert("todo".into(), "Ctrl+Shift+K".into());
        old.store.update_settings(settings).unwrap();
        manager.select(Some(&b)).unwrap();
        assert!(!manager.is_current(&old));
        // Ответ старой операции остаётся в старом хранилище, пока выбран другой профиль.
        old.store
            .create_todo(CreateTodoInput {
                text: "Только А".into(),
                list_id: None,
                important: None,
                my_day: None,
                due_date: None,
                note: None,
            })
            .unwrap();
        assert!(manager.snapshot().todos.is_empty());
        assert!(manager
            .active()
            .store
            .get_settings()
            .hotkey_bindings
            .is_empty());
        manager.select(Some(&a)).unwrap();
        assert!(manager.is_current(&old));
        assert_eq!(manager.snapshot().todos[0].text, "Только А");
        assert_eq!(
            manager.snapshot().settings.hotkey_bindings["todo"],
            "Ctrl+Shift+K"
        );
        drop(manager);
        let restored = ProfileManager::open(dir.clone()).unwrap();
        assert_eq!(restored.snapshot().profile.unwrap().id, a);
        assert_eq!(restored.snapshot().todos[0].text, "Только А");
        drop(restored);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
