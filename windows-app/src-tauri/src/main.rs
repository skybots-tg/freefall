// No console window in release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod autostart;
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
    if !instance::first() {
        // Freefall is already in the tray: a second launch just opens its panel.
        instance::wake_other();
        return;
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
            // If the user turned on start with Windows, keep the entry pointing at this copy
            // (it may have moved or been updated). Nothing is written while it is off.
            if settings::load(app.handle()).autostart {
                let _ = autostart::apply(true);
            }
            let handle = app.handle().clone();
            instance::listen(move || {
                let h = handle.clone();
                let _ = handle.run_on_main_thread(move || ui::show_panel(&h, None));
            });
            // Started by hand (Start menu, desktop, the installer): open the panel.
            // Started with Windows (`--autostart`): wait in the tray for the hotkey.
            if !std::env::args().any(|a| a == "--autostart") {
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

/// One Freefall per user session. A second launch signals the first one to show its panel.
#[cfg(windows)]
mod instance {
    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, WAIT_OBJECT_0};
    use windows_sys::Win32::System::Threading::{
        CreateEventW, CreateMutexW, OpenEventW, SetEvent, WaitForSingleObject, EVENT_MODIFY_STATE, INFINITE,
    };

    const MUTEX: &str = "Local\\FreefallDesktopSingleton";
    const SHOW: &str = "Local\\FreefallDesktopShow";

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(Some(0)).collect()
    }

    pub fn first() -> bool {
        let name = wide(MUTEX);
        // The handle stays open for the life of the process on purpose.
        let h = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
        !(h.is_null() || unsafe { GetLastError() } == ERROR_ALREADY_EXISTS)
    }

    pub fn wake_other() {
        let name = wide(SHOW);
        let h = unsafe { OpenEventW(EVENT_MODIFY_STATE, 0, name.as_ptr()) };
        if !h.is_null() {
            unsafe {
                SetEvent(h);
                CloseHandle(h);
            }
        }
    }

    /// Calls `on_wake` on a background thread each time another launch asks for the panel.
    pub fn listen(on_wake: impl Fn() + Send + 'static) {
        let name = wide(SHOW);
        // Auto-reset event; the handle lives as long as the app.
        let h = unsafe { CreateEventW(std::ptr::null(), 0, 0, name.as_ptr()) };
        if h.is_null() {
            return;
        }
        let raw = h as usize; // HANDLE is a raw pointer, which is not Send
        std::thread::spawn(move || loop {
            if unsafe { WaitForSingleObject(raw as HANDLE, INFINITE) } != WAIT_OBJECT_0 {
                return;
            }
            on_wake();
        });
    }
}

#[cfg(not(windows))]
mod instance {
    pub fn first() -> bool {
        true
    }
    pub fn wake_other() {}
    pub fn listen(_: impl Fn() + Send + 'static) {}
}
