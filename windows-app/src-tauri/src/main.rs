// No console window in release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod brain;
mod keys;
mod settings;
mod ui;

use std::sync::Mutex;
use tauri::{Manager, RunEvent, State};

/// `--task "..."` on the command line: the panel opens and dry-runs it (never live).
#[derive(Default)]
struct LaunchTask(Mutex<Option<String>>);

#[tauri::command]
fn launch_task(task: State<'_, LaunchTask>) -> Option<String> {
    task.0.lock().ok()?.take()
}

fn arg_value(name: &str) -> Option<String> {
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        if a == name {
            return args.next().filter(|v| !v.trim().is_empty());
        }
    }
    None
}

fn main() {
    if !single_instance() {
        return; // another Freefall is already in the tray
    }
    tauri::Builder::default()
        .plugin(ui::shortcut_plugin())
        .manage(brain::Brain::default())
        .manage(ui::UiState::default())
        .manage(LaunchTask(Mutex::new(arg_value("--task"))))
        .invoke_handler(tauri::generate_handler![
            brain::start_task,
            brain::stop_task,
            brain::answer_confirm,
            brain::env_info,
            brain::run_doctor,
            keys::key_status,
            keys::save_key,
            keys::delete_key,
            settings::get_settings,
            settings::save_settings,
            settings::get_history,
            settings::add_history,
            settings::clear_history,
            ui::hide_overlay,
            ui::overlay_geometry,
            ui::hide_panel,
            ui::quit_app,
            launch_task,
        ])
        .setup(|app| {
            ui::setup(app)?;
            let has_task = app.state::<LaunchTask>().0.lock().map(|t| t.is_some()).unwrap_or(false);
            if has_task || std::env::args().any(|a| a == "--show") {
                ui::show_panel(app.handle(), None);
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Freefall")
        .run(|app, event| match event {
            // A tray app keeps running with every window hidden.
            RunEvent::ExitRequested { api, code: None, .. } => api.prevent_exit(),
            RunEvent::Exit => app.state::<brain::Brain>().kill(),
            _ => {}
        });
}

#[cfg(windows)]
fn single_instance() -> bool {
    use windows_sys::Win32::Foundation::{GetLastError, ERROR_ALREADY_EXISTS};
    use windows_sys::Win32::System::Threading::CreateMutexW;
    let name: Vec<u16> = "Local\\FreefallDesktopSingleton".encode_utf16().chain(Some(0)).collect();
    // The handle stays open for the life of the process on purpose.
    let h = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
    !(h.is_null() || unsafe { GetLastError() } == ERROR_ALREADY_EXISTS)
}

#[cfg(not(windows))]
fn single_instance() -> bool {
    true
}
