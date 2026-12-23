use std::sync::Arc;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter};
use tokio::sync::Notify;

use crate::models::{PingResult, SyncRequest, SyncResponse, SyncStatus};
use crate::store::LocalStore;

#[derive(Clone)]
pub struct SyncHandle {
    notify: Arc<Notify>,
    client: reqwest::Client,
}

impl SyncHandle {
    pub fn new() -> Self {
        let client = reqwest::Client::builder()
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

    pub async fn sync_once(&self, app: &AppHandle, store: &Arc<LocalStore>) -> SyncStatus {
        let settings = store.get_settings();
        let base = settings.server_url.trim_end_matches('/').to_string();

        let status = store.set_sync_state(store.get_sync_status().online, true, None);
        let _ = app.emit("sync-status", &status);

        // 1. Быстрая проверка доступности /api/ping
        let ping_url = format!("{base}/api/ping");
        let ping_ok = match self
            .client
            .get(&ping_url)
            .timeout(Duration::from_secs(2))
            .send()
            .await
        {
            Ok(r) if r.status().is_success() => true,
            _ => false,
        };

        if !ping_ok {
            let offline = store.set_sync_state(
                false,
                false,
                Some("Сервер недоступен — изменения хранятся локально".to_string()),
            );
            let _ = app.emit("sync-status", &offline);
            return offline;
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
            .timeout(Duration::from_secs(5))
            .json(&payload)
            .send()
            .await
        {
            Ok(resp) if resp.status().is_success() => match resp.json::<SyncResponse>().await {
                Ok(body) if body.ok => {
                    let changed = store
                        .apply_sync_response(&todo_versions, &list_versions, body)
                        .unwrap_or(false);
                    let ok_status = store.set_sync_state(true, false, None);
                    let _ = app.emit("sync-status", &ok_status);
                    if changed {
                        let _ = app.emit("data-updated", store.snapshot());
                    }
                    ok_status
                }
                Ok(_) => {
                    let st = store.set_sync_state(false, false, Some("Сервер отклонил пакет синхронизации".to_string()));
                    let _ = app.emit("sync-status", &st);
                    st
                }
                Err(e) => {
                    let st = store.set_sync_state(false, false, Some(format!("Ошибка ответа сервера: {e}")));
                    let _ = app.emit("sync-status", &st);
                    st
                }
            },
            Ok(resp) => {
                let st = store.set_sync_state(false, false, Some(format!("HTTP {} при синхронизации", resp.status())));
                let _ = app.emit("sync-status", &st);
                st
            }
            Err(_) => {
                let st = store.set_sync_state(
                    false,
                    false,
                    Some("Потеряна связь при синхронизации".to_string()),
                );
                let _ = app.emit("sync-status", &st);
                st
            }
        }
    }
}

pub fn spawn_sync_worker(app: AppHandle, store: Arc<LocalStore>, handle: SyncHandle) {
    tauri::async_runtime::spawn(async move {
        // Небольшая пауза при старте, чтобы UI успел подписаться на события
        tokio::time::sleep(Duration::from_millis(600)).await;
        let mut failed_streak: u32 = 0;
        let mut last_discovery = Instant::now() - Duration::from_secs(60);

        loop {
            let st = handle.sync_once(&app, &store).await;
            if st.online {
                failed_streak = 0;
            } else {
                failed_streak = failed_streak.saturating_add(1);
                // Если сервер не отвечает — раз в 30 сек пробуем найти его в локальной сети по UDP
                if failed_streak >= 2 && last_discovery.elapsed() >= Duration::from_secs(30) {
                    last_discovery = Instant::now();
                    if let Ok(Some(found)) = tokio::task::spawn_blocking(crate::discovery::discover_server).await {
                        let mut settings = store.get_settings();
                        if settings.server_url != found.url {
                            settings.server_url = found.url;
                            if store.update_settings(settings).is_ok() {
                                let _ = app.emit("data-updated", store.snapshot());
                                handle.sync_once(&app, &store).await;
                                failed_streak = 0;
                            }
                        }
                    }
                }
            }

            let interval = store.get_settings().poll_interval_sec.clamp(2, 120);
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
