mod commands;
mod discovery;
mod hotkeys;
mod models;
mod profiles;
mod store;
mod sync;
mod updater;

use std::sync::Arc;

use tauri::Manager;

use commands::AppState;
use profiles::ProfileManager;
use sync::{spawn_sync_worker, SyncHandle};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    updater::cleanup_old_windows_exe();
    let builder = tauri::Builder::default();
    #[cfg(target_os = "windows")]
    let builder = builder.plugin(tauri_plugin_global_shortcut::Builder::new().build());
    builder
        .setup(|app| {
            let data_dir = app
                .path()
                .app_data_dir()
                .unwrap_or_else(|_| std::env::current_dir().unwrap_or_default());
            let profiles = Arc::new(ProfileManager::open(data_dir)?);
            let sync_handle = SyncHandle::new();

            app.manage(AppState {
                profiles: Arc::clone(&profiles),
                sync: sync_handle.clone(),
            });

            app.manage(hotkeys::HotkeyState::default());
            let active = profiles.active();
            let mut settings = active.store.get_settings();
            if active.info.is_none() {
                settings.hotkeys_enabled = false;
            }
            hotkeys::apply(app.handle(), &settings)?;

            spawn_sync_worker(app.handle().clone(), profiles, sync_handle);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_state,
            profiles::list_profiles,
            profiles::select_profile,
            profiles::add_profile,
            profiles::get_profile_keys,
            commands::create_todo,
            commands::update_todo,
            commands::delete_todo,
            commands::create_list,
            commands::delete_list,
            commands::update_settings,
            hotkeys::get_hotkey_status,
            hotkeys::retry_hotkeys,
            hotkeys::suspend_hotkeys,
            commands::test_connection,
            commands::sync_now,
            commands::check_update,
            commands::install_update,
            commands::discover_server,
            commands::toggle_theme,
            commands::start_focus,
            commands::stop_focus,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Делюги");
}
