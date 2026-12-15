//! Windows of the app: the tray panel, the on-screen overlay, the tray icon and the hotkey.
//!
//! Both windows are hidden from screen capture (`content_protected`), so the
//! model never sees Freefall's own UI and never tries to click it. The overlay
//! is click-through and never takes focus: keystrokes the agent sends must
//! reach the user's app, not ours.

use crate::brain::Brain;
use crate::settings;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::window::{Effect, EffectState, EffectsBuilder};
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, Rect, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent,
};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

pub const PANEL: &str = "panel";
pub const OVERLAY: &str = "overlay";
const PANEL_W: f64 = 420.0;
const PANEL_H: f64 = 660.0;
const MARGIN: f64 = 12.0;

#[derive(Default)]
pub struct UiState {
    /// Unix ms when the panel last hid because it lost focus (tray clicks race with blur).
    blur_hidden_at: AtomicU64,
    /// Foreground window before the panel popped up for a confirmation.
    prev_foreground: AtomicIsize,
    confirm_open: AtomicBool,
    /// The panel has had focus since it was last shown. Windows may refuse focus to a
    /// panel opened from the background; such a panel must not vanish on its first blur.
    had_focus: AtomicBool,
    /// Unix ms when the panel was last shown. Right after a show, Windows can bounce focus
    /// back to the program that launched Freefall; that blur is not the user clicking away.
    shown_at: AtomicU64,
    /// False when another program already owns the hotkey.
    pub hotkey_failed: AtomicBool,
    /// Where the overlay is shown, for an overlay page that loads after the task started.
    overlay_geo: Mutex<Option<Value>>,
    /// Counts tasks, so a late fallback never hides the next task's overlay.
    overlay_gen: AtomicU64,
}

/// `FREEFALL_SHOW_IN_CAPTURE=1` lets screenshots and recordings see the app (demos, UI checks).
/// The model then sees it too, so keep it off for real work.
fn hide_from_capture() -> bool {
    std::env::var_os("FREEFALL_SHOW_IN_CAPTURE").map_or(true, |v| v.is_empty() || v == "0")
}

pub fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

pub fn panel_visible(app: &AppHandle) -> bool {
    app.get_webview_window(PANEL).is_some_and(|w| w.is_visible().unwrap_or(false))
}

pub fn last_shown_ms(app: &AppHandle) -> u64 {
    app.state::<UiState>().shown_at.load(Ordering::SeqCst)
}

pub fn setup(app: &tauri::App) -> tauri::Result<()> {
    let handle = app.handle();
    build_panel(handle)?;
    // The overlay is built per task (its WebView2 renderer costs ~30 MB while idle).
    build_tray(handle)?;
    let s = settings::load(handle);
    if let Err(e) = handle.global_shortcut().register(s.hotkey.as_str()) {
        eprintln!("hotkey {} unavailable: {e}", s.hotkey);
        handle.state::<UiState>().hotkey_failed.store(true, Ordering::SeqCst);
    }
    Ok(())
}

pub fn shortcut_plugin() -> tauri::plugin::TauriPlugin<tauri::Wry> {
    tauri_plugin_global_shortcut::Builder::new()
        .with_handler(|app, _shortcut, event| {
            if event.state == ShortcutState::Pressed {
                toggle_panel(app, None);
            }
        })
        .build()
}

pub fn set_hotkey(app: &AppHandle, old: &str, new: &str) -> Result<(), String> {
    let gs = app.global_shortcut();
    let _ = gs.unregister(old);
    let failed = &app.state::<UiState>().hotkey_failed;
    match gs.register(new) {
        Ok(()) => {
            failed.store(false, Ordering::SeqCst);
            Ok(())
        }
        Err(e) => {
            let _ = gs.register(old);
            Err(format!("{new}: another program already uses this shortcut ({e})"))
        }
    }
}

fn build_panel(app: &AppHandle) -> tauri::Result<WebviewWindow> {
    let w = WebviewWindowBuilder::new(app, PANEL, WebviewUrl::App("index.html".into()))
        .title("Freefall")
        .inner_size(PANEL_W, PANEL_H)
        .resizable(false)
        .maximizable(false)
        .minimizable(false)
        .decorations(false)
        .transparent(true)
        .shadow(true)
        .always_on_top(true)
        .skip_taskbar(true)
        .visible(false)
        .content_protected(hide_from_capture())
        .effects(EffectsBuilder::new().effect(Effect::Acrylic).state(EffectState::Active).build())
        .build()?;
    let app_c = app.clone();
    w.on_window_event(move |e| match e {
        WindowEvent::Focused(true) => {
            app_c.state::<UiState>().had_focus.store(true, Ordering::SeqCst);
        }
        WindowEvent::Focused(false) => {
            let state = app_c.state::<UiState>();
            let had_focus = state.had_focus.swap(false, Ordering::SeqCst);
            let just_shown = now_ms().saturating_sub(state.shown_at.load(Ordering::SeqCst)) < 500;
            if had_focus && !just_shown && !settings::load(&app_c).pinned && !state.confirm_open.load(Ordering::SeqCst) {
                state.blur_hidden_at.store(now_ms(), Ordering::SeqCst);
                if let Some(p) = app_c.get_webview_window(PANEL) {
                    let _ = p.hide();
                }
            }
        }
        WindowEvent::CloseRequested { api, .. } => {
            api.prevent_close();
            if let Some(p) = app_c.get_webview_window(PANEL) {
                let _ = p.hide();
            }
        }
        _ => {}
    });
    Ok(w)
}

fn build_overlay(app: &AppHandle) -> tauri::Result<WebviewWindow> {
    let w = WebviewWindowBuilder::new(app, OVERLAY, WebviewUrl::App("overlay.html".into()))
        .title("Freefall overlay")
        .inner_size(800.0, 600.0)
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .resizable(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .focused(false)
        .visible(false)
        .content_protected(hide_from_capture())
        .build()?;
    w.set_ignore_cursor_events(true)?;
    win::make_no_activate(&w);
    Ok(w)
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "Open Freefall", true, None::<&str>)?;
    let stop = MenuItem::with_id(app, "stop", "Stop the task", true, None::<&str>)?;
    let settings_i = MenuItem::with_id(app, "settings", "Settings", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&open, &stop, &settings_i, &sep, &quit])?;
    let mut tray = TrayIconBuilder::with_id("main")
        .tooltip("Freefall")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, ev| match ev.id().as_ref() {
            "open" => show_panel(app, None),
            "stop" => app.state::<Brain>().stop(app, "stopped from the tray", Duration::from_secs(3)),
            "settings" => {
                show_panel(app, None);
                let _ = app.emit_to(PANEL, "navigate", "settings");
            }
            "quit" => {
                app.state::<Brain>().kill();
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, ev| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, rect, .. } = ev {
                toggle_panel(tray.app_handle(), Some(rect));
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

fn set_tray_tooltip(app: &AppHandle, text: &str) {
    if let Some(tray) = app.tray_by_id("main") {
        let _ = tray.set_tooltip(Some(text));
    }
}

/// Bottom-right of the work area of the monitor with the tray icon (or the cursor).
fn place_panel(app: &AppHandle, w: &WebviewWindow, anchor: Option<Rect>) {
    let point = match anchor {
        Some(r) => {
            let p = r.position.to_physical::<f64>(1.0);
            Some((p.x, p.y))
        }
        None => app.cursor_position().ok().map(|p| (p.x, p.y)),
    };
    let monitor = point
        .and_then(|(x, y)| app.monitor_from_point(x, y).ok().flatten())
        .or_else(|| app.primary_monitor().ok().flatten());
    let Some(m) = monitor else { return };
    let scale = m.scale_factor();
    let area = m.work_area();
    let (pw, ph) = ((PANEL_W * scale).round(), (PANEL_H * scale).round());
    let margin = MARGIN * scale;
    let x = area.position.x as f64 + area.size.width as f64 - pw - margin;
    let y = area.position.y as f64 + area.size.height as f64 - ph - margin;
    let _ = w.set_size(PhysicalSize::new(pw as u32, ph as u32));
    let _ = w.set_position(PhysicalPosition::new(x.round() as i32, y.round() as i32));
}

pub fn show_panel(app: &AppHandle, anchor: Option<Rect>) {
    let Some(w) = app.get_webview_window(PANEL) else { return };
    place_panel(app, &w, anchor);
    if !w.is_visible().unwrap_or(false) {
        let state = app.state::<UiState>();
        state.had_focus.store(false, Ordering::SeqCst);
        state.shown_at.store(now_ms(), Ordering::SeqCst);
    }
    let _ = w.show();
    let _ = w.unminimize();
    let _ = w.set_focus();
    let _ = app.emit_to(PANEL, "panel-shown", ());
    crate::brain::prewarm_soon(app); // the next task starts while the user is still typing
}

pub fn toggle_panel(app: &AppHandle, anchor: Option<Rect>) {
    let Some(w) = app.get_webview_window(PANEL) else { return };
    let state = app.state::<UiState>();
    let just_hidden = now_ms().saturating_sub(state.blur_hidden_at.load(Ordering::SeqCst)) < 350;
    if w.is_visible().unwrap_or(false) {
        let _ = w.hide();
    } else if !just_hidden {
        show_panel(app, anchor);
    }
}

/// A risky step waits for the user: show the panel, remember who had focus.
pub fn show_for_confirm(app: &AppHandle) {
    let state = app.state::<UiState>();
    state.confirm_open.store(true, Ordering::SeqCst);
    state.prev_foreground.store(win::foreground(), Ordering::SeqCst);
    show_panel(app, None);
}

/// After the answer: in Live mode hand focus back to the app the agent works in.
pub fn after_confirm(app: &AppHandle, live: bool) {
    let state = app.state::<UiState>();
    state.confirm_open.store(false, Ordering::SeqCst);
    if live {
        if let Some(w) = app.get_webview_window(PANEL) {
            let _ = w.hide();
        }
        win::set_foreground(state.prev_foreground.swap(0, Ordering::SeqCst));
    }
}

pub fn on_task_start(app: &AppHandle, live: bool) {
    set_tray_tooltip(app, if live { "Freefall: working (Live). Esc twice stops." } else { "Freefall: dry run" });
    if live {
        // In Live mode the panel would sit on top of what the agent clicks.
        if let Some(w) = app.get_webview_window(PANEL) {
            let _ = w.hide();
        }
    }
    app.state::<UiState>().overlay_gen.fetch_add(1, Ordering::SeqCst);
    show_overlay(app, live);
}

pub fn on_task_end(app: &AppHandle) {
    set_tray_tooltip(app, "Freefall");
    if panel_visible(app) {
        crate::brain::prewarm_soon(app);
    }
    let state = app.state::<UiState>();
    state.confirm_open.store(false, Ordering::SeqCst);
    // The overlay finishes replaying, plays "done", then hides itself through `hide_overlay`.
    // If its page is stuck, a click-through window must still not stay on screen.
    let gen = state.overlay_gen.load(Ordering::SeqCst);
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(45));
        if app.state::<UiState>().overlay_gen.load(Ordering::SeqCst) == gen {
            hide_overlay(app.clone());
        }
    });
}

/// Cover the monitor under the cursor: the brain captures that same display.
fn show_overlay(app: &AppHandle, live: bool) {
    let monitor = app
        .cursor_position()
        .ok()
        .and_then(|p| app.monitor_from_point(p.x, p.y).ok().flatten())
        .or_else(|| app.primary_monitor().ok().flatten());
    let Some(m) = monitor else { return };
    let (pos, size) = (*m.position(), *m.size());
    let geo = json!({"x": pos.x, "y": pos.y, "width": size.width, "height": size.height, "scale": m.scale_factor(), "live": live});
    if let Ok(mut g) = app.state::<UiState>().overlay_geo.lock() {
        *g = Some(geo.clone());
    }
    let place = move |w: &WebviewWindow| {
        win::show_no_activate(w, pos.x, pos.y, size.width as i32, size.height as i32);
        let _ = w.set_ignore_cursor_events(true);
    };
    if let Some(w) = app.get_webview_window(OVERLAY) {
        place(&w);
        let _ = app.emit_to(OVERLAY, "overlay-geometry", geo);
        return;
    }
    // Building a webview inside a synchronous command deadlocks WebView2 on Windows,
    // so build it on a thread. The page asks for its geometry when it has loaded.
    let app = app.clone();
    std::thread::spawn(move || match build_overlay(&app) {
        Ok(w) => place(&w),
        Err(e) => eprintln!("overlay unavailable: {e}"),
    });
}

/// The overlay page asks this when it loads, in case it missed `overlay-geometry`.
#[tauri::command]
pub fn overlay_geometry(state: State<'_, UiState>) -> Option<Value> {
    state.overlay_geo.lock().ok()?.clone()
}

#[tauri::command]
pub fn hide_overlay(app: AppHandle) {
    if let Ok(mut g) = app.state::<UiState>().overlay_geo.lock() {
        *g = None;
    }
    if let Some(w) = app.get_webview_window(OVERLAY) {
        win::hide(&w);
        // Free its renderer until the next task.
        let _ = w.destroy();
    }
}

#[tauri::command]
pub fn hide_panel(app: AppHandle) {
    if let Some(w) = app.get_webview_window(PANEL) {
        let _ = w.hide();
    }
}

#[tauri::command]
pub fn quit_app(app: AppHandle) {
    app.state::<Brain>().kill();
    app.exit(0);
}

#[cfg(windows)]
mod win {
    use tauri::WebviewWindow;
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetWindowLongPtrW, IsWindow, SetForegroundWindow, SetWindowLongPtrW, SetWindowPos,
        ShowWindow, GWL_EXSTYLE, HWND_TOPMOST, SWP_NOACTIVATE, SWP_SHOWWINDOW, SW_HIDE, WS_EX_NOACTIVATE,
        WS_EX_TOOLWINDOW,
    };

    fn hwnd(w: &WebviewWindow) -> Option<HWND> {
        w.hwnd().ok().map(|h| h.0 as HWND)
    }

    /// The overlay can never become the active window.
    pub fn make_no_activate(w: &WebviewWindow) {
        if let Some(h) = hwnd(w) {
            unsafe {
                let ex = GetWindowLongPtrW(h, GWL_EXSTYLE);
                SetWindowLongPtrW(h, GWL_EXSTYLE, ex | (WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) as isize);
            }
        }
    }

    /// Show at an exact physical rectangle, topmost, without taking focus.
    pub fn show_no_activate(w: &WebviewWindow, x: i32, y: i32, width: i32, height: i32) {
        if let Some(h) = hwnd(w) {
            unsafe {
                SetWindowPos(h, HWND_TOPMOST, x, y, width, height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
            }
        }
    }

    /// Pairs with `show_no_activate`: the window was shown behind tao's back, so tao's
    /// `hide()` sees no change to make and would leave it on screen.
    pub fn hide(w: &WebviewWindow) {
        if let Some(h) = hwnd(w) {
            unsafe { ShowWindow(h, SW_HIDE) };
        }
    }

    pub fn foreground() -> isize {
        unsafe { GetForegroundWindow() as isize }
    }

    pub fn set_foreground(h: isize) {
        let h = h as HWND;
        if !h.is_null() && unsafe { IsWindow(h) } != 0 {
            unsafe { SetForegroundWindow(h) };
        }
    }
}

#[cfg(not(windows))]
mod win {
    use tauri::WebviewWindow;
    pub fn make_no_activate(_w: &WebviewWindow) {}
    pub fn show_no_activate(w: &WebviewWindow, x: i32, y: i32, width: i32, height: i32) {
        let _ = w.set_position(tauri::PhysicalPosition::new(x, y));
        let _ = w.set_size(tauri::PhysicalSize::new(width as u32, height as u32));
        let _ = w.show();
    }
    pub fn hide(w: &WebviewWindow) {
        let _ = w.hide();
    }
    pub fn foreground() -> isize {
        0
    }
    pub fn set_foreground(_h: isize) {}
}
