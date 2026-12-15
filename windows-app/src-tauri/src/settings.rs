//! Settings and task history as JSON files in the app's own folders.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs;
use std::path::PathBuf;
use tauri::{AppHandle, Manager};

// Ctrl+Alt+Space is often taken by launchers and quick-entry windows.
pub const DEFAULT_HOTKEY: &str = "Ctrl+Alt+F";
const HISTORY_MAX: usize = 100;

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(default)]
pub struct Settings {
    /// `vendor:model` the planner runs on.
    pub provider: String,
    /// Safety checker: `local` (offline, free) or a model spec.
    pub decider: String,
    pub max_turns: u32,
    /// The user read the Live-mode warning once.
    pub live_ack: bool,
    /// Last mode picked in the panel.
    pub live: bool,
    /// Explicit path to freefall.exe; empty = find it.
    pub freefall_path: String,
    /// Base URL for the `openai-compatible` vendor (a proxy such as https://example.com/v1).
    pub compat_base_url: String,
    pub hotkey: String,
    /// `auto`, `ru` or `en`.
    pub lang: String,
    /// Keep the panel open when it loses focus.
    pub pinned: bool,
    /// Open in the tray when Windows starts. Off until the user turns it on in Settings.
    pub autostart: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            provider: "anthropic:claude-haiku-5-5".into(),
            decider: "local".into(),
            max_turns: 8,
            live_ack: false,
            live: false,
            freefall_path: String::new(),
            compat_base_url: String::new(),
            hotkey: DEFAULT_HOTKEY.into(),
            lang: "auto".into(),
            pinned: false,
            autostart: false,
        }
    }
}

fn config_file(app: &AppHandle, name: &str) -> Result<PathBuf, String> {
    let dir = app.path().app_config_dir().map_err(|e| e.to_string())?;
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    Ok(dir.join(name))
}

pub fn data_dir(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app.path().app_data_dir().map_err(|e| e.to_string())?;
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    Ok(dir)
}

pub fn load(app: &AppHandle) -> Settings {
    config_file(app, "settings.json")
        .ok()
        .and_then(|p| fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn write_atomic(path: &PathBuf, text: &str) -> Result<(), String> {
    let tmp = path.with_extension("tmp");
    fs::write(&tmp, text).map_err(|e| e.to_string())?;
    fs::rename(&tmp, path).map_err(|e| e.to_string())
}

pub fn store(app: &AppHandle, s: &Settings) -> Result<(), String> {
    let text = serde_json::to_string_pretty(s).map_err(|e| e.to_string())?;
    write_atomic(&config_file(app, "settings.json")?, &text)
}

#[tauri::command]
pub fn get_settings(app: AppHandle) -> Settings {
    load(&app)
}

#[tauri::command]
pub fn save_settings(app: AppHandle, settings: Settings) -> Result<Settings, String> {
    let old = load(&app);
    let mut s = settings;
    s.provider = s.provider.trim().to_string();
    s.decider = s.decider.trim().to_string();
    s.compat_base_url = s.compat_base_url.trim().trim_end_matches('/').to_string();
    s.freefall_path = s.freefall_path.trim().trim_matches('"').to_string();
    s.max_turns = s.max_turns.clamp(1, 40);
    if !s.provider.contains(':') {
        return Err("the model is written as vendor:model, for example openrouter:anthropic/claude-haiku-5.5".into());
    }
    if s.hotkey.trim().is_empty() {
        s.hotkey = DEFAULT_HOTKEY.into();
    }
    if s.hotkey != old.hotkey {
        crate::ui::set_hotkey(&app, &old.hotkey, &s.hotkey)?;
    }
    if s.autostart != old.autostart {
        crate::autostart::apply(s.autostart)?;
    }
    store(&app, &s)?;
    crate::brain::prewarm_soon(&app); // restart the waiting brain with the new settings
    Ok(s)
}

fn history_path(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(data_dir(app)?.join("history.json"))
}

fn read_history(app: &AppHandle) -> Vec<Value> {
    history_path(app)
        .ok()
        .and_then(|p| fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

#[tauri::command]
pub fn get_history(app: AppHandle) -> Vec<Value> {
    read_history(&app)
}

#[tauri::command]
pub fn add_history(app: AppHandle, entry: Value) -> Result<(), String> {
    let mut h = read_history(&app);
    h.insert(0, entry);
    h.truncate(HISTORY_MAX);
    write_atomic(&history_path(&app)?, &serde_json::to_string(&h).map_err(|e| e.to_string())?)
}

#[tauri::command]
pub fn clear_history(app: AppHandle) -> Result<(), String> {
    write_atomic(&history_path(&app)?, "[]")
}
