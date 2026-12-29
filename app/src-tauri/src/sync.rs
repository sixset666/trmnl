use std::sync::Arc;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter};
use tokio::sync::Notify;

use crate::models::{PingResult, SyncRequest, SyncResponse, SyncStatus};
use crate::profiles::ProfileManager;

#[derive(Clone)]
pub struct SyncHandle {
    notify: Arc<Notify>,
    client: reqwest::Client,
}

impl SyncHandle {
    pub async fn verify_profile(
        &self,
        active: &crate::profiles::ActiveProfile,
    ) -> Result<(), String> {
        let profile = active.info.as_ref().ok_or("Выберите профиль")?;
        let response = self
            .client
            .get(format!("{}/api/profiles/current", profile.server_url))
            .bearer_auth(&active.token)
            .timeout(Duration::from_secs(5))
            .send()
            .await
            .map_err(|_| "Сервер профиля недоступен")?;
        if !response.status().is_success() {
            return Err(
                "Сервер не подтвердил профиль. Проверьте адрес, ключ и версию сервера.".into(),
            );
        }
        let body: serde_json::Value = response
            .json()
            .await
            .map_err(|_| "Сервер вернул неверный профиль")?;
        if body["ok"] != true || body["user"]["id"].as_str() != Some(profile.id.as_str()) {
            return Err("Сервер вернул другой профиль — обмен остановлен".into());
        }
        Ok(())
    }
    pub fn new() -> Self {
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            notify: Arc::new(Notify::new()),
            client,
        }
    }

    pub fn http_client(&self) -> &reqwest::Client {
        &self.client
    }

    pub fn trigger(&self) {
        self.notify.notify_one();
    }

    pub async fn ping_url(&self, raw_url: &str) -> PingResult {
        let base = raw_url.trim().trim_end_matches('/').to_string();
        let url = if base.starts_with("http://") || base.starts_with("https://") {
            format!("{base}/api/ping")
        } else {
            format!("http://{base}/api/ping")
        };

        let start = Instant::now();
        let res = self
            .client
            .get(&url)
            .timeout(Duration::from_secs(2))
            .send()
            .await;

        match res {
            Ok(resp) if resp.status().is_success() => PingResult {
                ok: true,
                latency_ms: start.elapsed().as_millis() as u64,
                message: "Сервер доступен".to_string(),
            },
            Ok(resp) => PingResult {
                ok: false,
                latency_ms: start.elapsed().as_millis() as u64,
                message: format!("Сервер ответил HTTP {}", resp.status()),
            },
            Err(_) => PingResult {
                ok: false,
                latency_ms: start.elapsed().as_millis() as u64,
                message: "Сервер недоступен (проверьте Wi-Fi и IP)".to_string(),
            },
        }
    }

    pub async fn sync_once(&self, app: &AppHandle, profiles: &Arc<ProfileManager>) -> SyncStatus {
        let active = profiles.active();
        let store = &active.store;
        if active.info.is_none() {
            return store.set_sync_state(false, false, None);
        }
        let settings = store.get_settings();
        let base = settings.server_url.trim_end_matches('/').to_string();

        let status = store.set_sync_state(store.get_sync_status().online, true, None);
        if profiles.is_current(&active) {
            let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &status}));
        }

        // До отправки личных данных убеждаемся, что это многопользовательский сервер нужного профиля.
        if let Err(message) = self.verify_profile(&active).await {
            let offline = store.set_sync_state(false, false, Some(message));
            if profiles.is_current(&active) {
                let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &offline}));
            }
            return offline;
        }
        if !profiles.is_current(&active) {
            return store.set_sync_state(false, false, None);
        }

        // 2. Двусторонняя синхронизация /api/sync
        let (client_id, pending_todos, pending_lists, todo_versions, list_versions) =
            store.collect_pending_payload();

        let payload = SyncRequest {
            client_id,
            todos: pending_todos,
            lists: pending_lists,
        };
        let sync_url = format!("{base}/api/sync");

        match self
            .client
            .post(&sync_url)
            .bearer_auth(&active.token)
            .timeout(Duration::from_secs(5))
            .json(&payload)
            .send()
            .await
        {
            Ok(resp) if resp.status().is_success() => match resp.json::<SyncResponse>().await {
                Ok(body)
                    if body.ok
                        && body.profile_id.as_deref()
                            == active.info.as_ref().map(|p| p.id.as_str()) =>
                {
                    let changed = store
                        .apply_sync_response(&todo_versions, &list_versions, body)
                        .unwrap_or(false);
                    let ok_status = store.set_sync_state(true, false, None);
                    if profiles.is_current(&active) {
                        let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &ok_status}));
                    }
                    if changed {
                        if profiles.is_current(&active) {
                            let _ = app.emit("data-updated", profiles.snapshot());
                        }
                    }
                    ok_status
                }
                Ok(_) => {
                    let st = store.set_sync_state(
                        false,
                        false,
                        Some("Сервер отклонил пакет синхронизации".to_string()),
                    );
                    if profiles.is_current(&active) {
                        let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &st}));
                    }
                    st
                }
                Err(e) => {
                    let st = store.set_sync_state(
                        false,
                        false,
                        Some(format!("Ошибка ответа сервера: {e}")),
                    );
                    if profiles.is_current(&active) {
                        let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &st}));
                    }
                    st
                }
            },
            Ok(resp) => {
                let st = store.set_sync_state(
                    false,
                    false,
                    Some(format!("HTTP {} при синхронизации", resp.status())),
                );
                if profiles.is_current(&active) {
                    let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &st}));
                }
                st
            }
            Err(_) => {
                let st = store.set_sync_state(
                    false,
                    false,
                    Some("Потеряна связь при синхронизации".to_string()),
                );
                if profiles.is_current(&active) {
                    let _ = app.emit("sync-status", serde_json::json!({"profile_id": active.info.as_ref().map(|p| &p.id), "status": &st}));
                }
                st
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        profiles::{ActiveProfile, ProfileInfo},
        store::LocalStore,
    };
    use std::{
        io::{Read, Write},
        net::TcpListener,
    };

    #[tokio::test]
    async fn identity_check_rejects_old_servers_other_profiles_and_redirects() {
        for (status, body, accepted) in [
            (200, r#"{"ok":true,"user":{"id":"owner"}}"#, true),
            (200, r#"{"ok":true,"user":{"id":"other"}}"#, false),
            (200, r#"{"ok":true}"#, false),
            (404, "not found", false),
            (302, "", false),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let url = format!("http://{}", listener.local_addr().unwrap());
            let server = std::thread::spawn(move || {
                let (mut stream, _) = listener.accept().unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(5)))
                    .unwrap();
                let mut raw = Vec::new();
                while !raw.windows(4).any(|part| part == b"\r\n\r\n") {
                    let mut buffer = [0; 1024];
                    let n = stream.read(&mut buffer).unwrap();
                    assert!(n > 0);
                    raw.extend_from_slice(&buffer[..n]);
                }
                let request = String::from_utf8(raw).unwrap();
                assert!(request.starts_with("GET /api/profiles/current HTTP/1.1"));
                assert!(request
                    .to_lowercase()
                    .contains("authorization: bearer private-key"));
                write!(stream, "HTTP/1.1 {status} Test\r\nLocation: http://127.0.0.1:1/redirect\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).unwrap();
            });
            let dir =
                std::env::temp_dir().join(format!("delugi_identity_{}", uuid::Uuid::new_v4()));
            let active = ActiveProfile {
                info: Some(ProfileInfo {
                    id: "owner".into(),
                    name: "Тест".into(),
                    server_url: url,
                }),
                token: "private-key".into(),
                store: Arc::new(LocalStore::open(dir.join("store.json"))),
            };
            assert_eq!(
                SyncHandle::new().verify_profile(&active).await.is_ok(),
                accepted
            );
            server.join().unwrap();
            if dir.exists() {
                std::fs::remove_dir_all(dir).unwrap();
            }
        }
    }
}

pub fn spawn_sync_worker(app: AppHandle, profiles: Arc<ProfileManager>, handle: SyncHandle) {
    tauri::async_runtime::spawn(async move {
        // Небольшая пауза при старте, чтобы UI успел подписаться на события
        tokio::time::sleep(Duration::from_millis(600)).await;
        loop {
            handle.sync_once(&app, &profiles).await;
            // Адрес принадлежит профилю: автопоиск не должен отправить его ключ другому серверу.
            let interval = profiles
                .active()
                .store
                .get_settings()
                .poll_interval_sec
                .clamp(2, 120);
            tokio::select! {
                _ = tokio::time::sleep(Duration::from_secs(interval)) => {},
                _ = handle.notify.notified() => {
                    // Даём короткое окно для объединения быстрых кликов
                    tokio::time::sleep(Duration::from_millis(120)).await;
                }
            }
        }
    });
}
