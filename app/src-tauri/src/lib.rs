mod commands;
mod discovery;
mod models;
mod store;
mod sync;
mod updater;

use std::sync::Arc;

use tauri::Manager;

use commands::AppState;
use store::LocalStore;
use sync::{spawn_sync_worker, SyncHandle};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    updater::cleanup_old_windows_exe();
    tauri::Builder::default()
        .setup(|app| {
            let data_dir = app
                .path()
                .app_data_dir()
                .unwrap_or_else(|_| std::env::current_dir().unwrap_or_default());
            let store = Arc::new(LocalStore::open(data_dir.join("store.json")));
            let sync_handle = SyncHandle::new();

            app.manage(AppState {
                store: Arc::clone(&store),
                sync: sync_handle.clone(),
            });

            spawn_sync_worker(app.handle().clone(), store, sync_handle);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_state,
            commands::create_todo,
            commands::update_todo,
            commands::delete_todo,
            commands::create_list,
            commands::delete_list,
            commands::update_settings,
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
