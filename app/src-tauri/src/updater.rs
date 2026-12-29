use std::fs;
use std::path::PathBuf;
use std::time::Duration;

use serde_json::Value;
use tauri::AppHandle;

use crate::models::{default_github_repo, AppSettings, UpdateInfo, UpdateInstallResult};

pub const CURRENT_VERSION: &str = env!("CARGO_PKG_VERSION");

/// Разбирает строку версии вида "v1.3.0" или "1.3" в кортеж (major, minor, patch).
pub fn parse_semver(raw: &str) -> (u64, u64, u64) {
    let cleaned = raw.trim().trim_start_matches(|c| c == 'v' || c == 'V');
    let mut parts = cleaned
        .split(|c: char| !c.is_ascii_digit())
        .filter(|s| !s.is_empty());
    let major = parts.next().and_then(|s| s.parse().ok()).unwrap_or(0);
    let minor = parts.next().and_then(|s| s.parse().ok()).unwrap_or(0);
    let patch = parts.next().and_then(|s| s.parse().ok()).unwrap_or(0);
    (major, minor, patch)
}

pub fn is_newer_version(current: &str, latest: &str) -> bool {
    parse_semver(latest) > parse_semver(current)
}

pub fn platform_asset_suffix() -> &'static str {
    if cfg!(target_os = "android") {
        ".apk"
    } else {
        ".exe"
    }
}

pub fn select_platform_asset<'a>(assets: &'a [Value], suffix: &str) -> Option<&'a Value> {
    let low_suffix = suffix.to_lowercase();
    assets.iter().find(|a| {
        a.get("name")
            .and_then(|n| n.as_str())
            .map(|s| s.to_lowercase().ends_with(&low_suffix))
            .unwrap_or(false)
    })
}

/// На Windows тихо подчищает `<exe>.old`, оставшийся после предыдущего самообновления.
pub fn cleanup_old_windows_exe() {
    #[cfg(target_os = "windows")]
    {
        if let Ok(exe) = std::env::current_exe() {
            let old = old_exe_path(&exe);
            if old.exists() {
                let _ = fs::remove_file(old);
            }
        }
    }
}

#[cfg(target_os = "windows")]
fn old_exe_path(exe: &std::path::Path) -> PathBuf {
    let mut name = exe.file_name().unwrap_or_default().to_os_string();
    name.push(".old");
    exe.with_file_name(name)
}

#[cfg(target_os = "windows")]
fn new_exe_path(exe: &std::path::Path) -> PathBuf {
    let mut name = exe.file_name().unwrap_or_default().to_os_string();
    name.push(".new");
    exe.with_file_name(name)
}

fn normalized_repo(settings: &AppSettings) -> String {
    let r = settings.github_repo.trim().trim_matches('/');
    if r.is_empty() {
        default_github_repo()
    } else {
        r.to_string()
    }
}

async fn check_via_github_direct(
    client: &reqwest::Client,
    repo: &str,
    token: &str,
    suffix: &str,
) -> Result<UpdateInfo, String> {
    let url = format!("https://api.github.com/repos/{repo}/releases/latest");
    let mut req = client
        .get(&url)
        .header("Accept", "application/vnd.github+json")
        .header("User-Agent", "Delugi-App")
        .timeout(Duration::from_secs(6));
    let has_token = !token.trim().is_empty();
    if has_token {
        req = req.bearer_auth(token.trim());
    }

    let resp = req
        .send()
        .await
        .map_err(|e| format!("GitHub API недоступен: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("GitHub API вернул HTTP {}", resp.status()));
    }
    let json: Value = resp
        .json()
        .await
        .map_err(|e| format!("Ошибка JSON GitHub API: {e}"))?;

    let tag = json.get("tag_name").and_then(|v| v.as_str()).unwrap_or("");
    let latest_version = tag
        .trim()
        .trim_start_matches(|c| c == 'v' || c == 'V')
        .to_string();
    let release_name = json
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or(tag)
        .to_string();
    let notes = json
        .get("body")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let html_url = json
        .get("html_url")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let assets = json
        .get("assets")
        .and_then(|v| v.as_array())
        .map(|v| v.as_slice())
        .unwrap_or(&[]);

    let chosen = select_platform_asset(assets, suffix);
    let (asset_name, asset_size, download_url, use_auth_header) = match chosen {
        Some(a) => {
            let name = a
                .get("name")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            let size = a.get("size").and_then(|v| v.as_u64()).unwrap_or(0);
            let dl = if has_token {
                a.get("url").and_then(|v| v.as_str()).map(|s| s.to_string())
            } else {
                a.get("browser_download_url")
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string())
            };
            (name, size, dl, has_token)
        }
        None => (None, 0, None, false),
    };

    Ok(UpdateInfo {
        current_version: CURRENT_VERSION.to_string(),
        has_update: is_newer_version(CURRENT_VERSION, &latest_version),
        latest_version,
        release_name,
        notes,
        asset_name,
        asset_size,
        download_url,
        use_auth_header,
        source: "github_direct".to_string(),
        html_url,
    })
}

async fn check_via_server_proxy(
    client: &reqwest::Client,
    server_url: &str,
    repo: &str,
    suffix: &str,
    profile_token: &str,
) -> Result<UpdateInfo, String> {
    let base = server_url.trim().trim_end_matches('/');
    let url = format!("{base}/api/updates/latest?repo={repo}");
    let resp = client
        .get(&url)
        .bearer_auth(profile_token)
        .timeout(Duration::from_secs(10))
        .send()
        .await
        .map_err(|e| format!("Сервер TRMNL недоступен: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("Прокси обновлений вернул HTTP {}", resp.status()));
    }
    let json: Value = resp
        .json()
        .await
        .map_err(|e| format!("Ошибка JSON прокси: {e}"))?;
    if !json.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
        let msg = json
            .get("error")
            .and_then(|v| v.as_str())
            .unwrap_or("Не удалось получить релиз через сервер");
        return Err(msg.to_string());
    }

    let latest_version = json
        .get("version")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let release_name = json
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or(&latest_version)
        .to_string();
    let notes = json
        .get("notes")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let html_url = json
        .get("html_url")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let assets = json
        .get("assets")
        .and_then(|v| v.as_array())
        .map(|v| v.as_slice())
        .unwrap_or(&[]);

    let chosen = select_platform_asset(assets, suffix);
    let (asset_name, asset_size, download_url) = match chosen {
        Some(a) => {
            let name = a
                .get("name")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            let size = a.get("size").and_then(|v| v.as_u64()).unwrap_or(0);
            let proxy_rel = a.get("proxy_url").and_then(|v| v.as_str()).unwrap_or("");
            let dl = if !proxy_rel.is_empty() {
                Some(format!("{base}{proxy_rel}?repo={repo}"))
            } else {
                a.get("download_url")
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string())
            };
            (name, size, dl)
        }
        None => (None, 0, None),
    };

    Ok(UpdateInfo {
        current_version: CURRENT_VERSION.to_string(),
        has_update: is_newer_version(CURRENT_VERSION, &latest_version),
        latest_version,
        release_name,
        notes,
        asset_name,
        asset_size,
        download_url,
        use_auth_header: false,
        source: "server_proxy".to_string(),
        html_url,
    })
}

pub async fn check_for_update(
    client: &reqwest::Client,
    settings: &AppSettings,
    profile_token: &str,
) -> Result<UpdateInfo, String> {
    let repo = normalized_repo(settings);
    let suffix = platform_asset_suffix();

    let first_err =
        match check_via_github_direct(client, &repo, &settings.github_token, suffix).await {
            Ok(info) => return Ok(info),
            Err(e) => e,
        };

    match check_via_server_proxy(client, &settings.server_url, &repo, suffix, profile_token).await {
        Ok(info) => Ok(info),
        Err(e2) => Err(format!("Обновления недоступны ({first_err} | {e2})")),
    }
}

pub async fn download_and_install_update(
    app: &AppHandle,
    client: &reqwest::Client,
    settings: &AppSettings,
    info: &UpdateInfo,
    profile_token: &str,
) -> Result<UpdateInstallResult, String> {
    let url = info
        .download_url
        .as_deref()
        .ok_or_else(|| "В релизе не найден файл для этой платформы".to_string())?;

    let download = reqwest::Url::parse(url).map_err(|_| "Неверный адрес обновления")?;
    let server = reqwest::Url::parse(&settings.server_url).map_err(|_| "Неверный адрес сервера")?;
    let from_profile_server =
        download.origin() == server.origin() && download.path().starts_with("/api/updates/asset/");
    // Переходы GitHub на хранилище релизов не должны нести ключ профиля.
    let external_client = reqwest::Client::new();
    let mut req = if from_profile_server {
        client
    } else {
        &external_client
    }
    .get(url)
    .header("Accept", "application/octet-stream")
    .header("User-Agent", "Delugi-App")
    .timeout(Duration::from_secs(180));
    if from_profile_server {
        req = req.bearer_auth(profile_token);
    } else if info.use_auth_header && !settings.github_token.trim().is_empty() {
        req = req.bearer_auth(settings.github_token.trim());
    }

    let resp = req
        .send()
        .await
        .map_err(|e| format!("Ошибка скачивания обновления: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!(
            "Сервер вернул HTTP {} при скачивании",
            resp.status()
        ));
    }
    let bytes = resp
        .bytes()
        .await
        .map_err(|e| format!("Не удалось прочитать файл обновления: {e}"))?;

    if bytes.len() < 1_000_000 {
        return Err("Скачанный файл слишком маленький — загрузка прервана".to_string());
    }

    #[cfg(target_os = "windows")]
    {
        if &bytes[0..2] != b"MZ" {
            return Err("Скачанный файл не является корректным Windows EXE".to_string());
        }
        let current_exe =
            std::env::current_exe().map_err(|e| format!("Не удалось определить путь exe: {e}"))?;
        let new_path = new_exe_path(&current_exe);
        let old_path = old_exe_path(&current_exe);

        fs::write(&new_path, &bytes).map_err(|e| format!("Не удалось записать .new файл: {e}"))?;
        if old_path.exists() {
            let _ = fs::remove_file(&old_path);
        }
        fs::rename(&current_exe, &old_path)
            .map_err(|e| format!("Не удалось переименовать текущий exe: {e}"))?;
        if let Err(e) = fs::rename(&new_path, &current_exe) {
            let _ = fs::rename(&old_path, &current_exe);
            return Err(format!("Не удалось подменить exe: {e}"));
        }

        let _ = std::process::Command::new(&current_exe).spawn();
        let app_clone = app.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(350));
            app_clone.exit(0);
        });

        return Ok(UpdateInstallResult {
            ok: true,
            mode: "windows_restart".to_string(),
            message: format!("Установлена версия {} — перезапуск…", info.latest_version),
            apk_path: None,
        });
    }

    #[cfg(target_os = "android")]
    {
        use tauri::Manager;

        if &bytes[0..4] != b"PK\x03\x04" {
            return Err("Скачанный файл не является корректным Android APK".to_string());
        }
        let cache_dir = app
            .path()
            .app_cache_dir()
            .map_err(|e| format!("Нет доступа к кешу приложения: {e}"))?;
        fs::create_dir_all(&cache_dir)
            .map_err(|e| format!("Не удалось создать папку кеша: {e}"))?;
        let apk_path: PathBuf = cache_dir.join("Delugi-update.apk");
        fs::write(&apk_path, &bytes).map_err(|e| format!("Не удалось сохранить APK: {e}"))?;

        return Ok(UpdateInstallResult {
            ok: true,
            mode: "android_apk".to_string(),
            message: "APK скачан — открываю установщик Android…".to_string(),
            apk_path: Some(apk_path.to_string_lossy().to_string()),
        });
    }

    #[cfg(not(any(target_os = "windows", target_os = "android")))]
    {
        let _ = app;
        Err("Автоустановка поддерживается на Windows и Android".to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn semver_comparison() {
        assert_eq!(parse_semver("v1.3.0"), (1, 3, 0));
        assert_eq!(parse_semver("2.1"), (2, 1, 0));
        assert!(is_newer_version("1.2.0", "v1.3.0"));
        assert!(is_newer_version("1.2.0", "1.2.1"));
        assert!(!is_newer_version("1.3.0", "1.3.0"));
        assert!(!is_newer_version("1.3.0", "v1.2.9"));
    }

    #[test]
    fn select_asset_by_suffix() {
        let assets = vec![
            json!({"name": "Delugi-Windows.exe", "size": 1234}),
            json!({"name": "Delugi-Android.apk", "size": 5678}),
        ];
        assert_eq!(
            select_platform_asset(&assets, ".apk").unwrap()["name"],
            "Delugi-Android.apk"
        );
        assert_eq!(
            select_platform_asset(&assets, ".exe").unwrap()["name"],
            "Delugi-Windows.exe"
        );
        assert!(select_platform_asset(&assets, ".dmg").is_none());
    }
}
