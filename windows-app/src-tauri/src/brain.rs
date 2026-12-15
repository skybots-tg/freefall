//! Starts `freefall run --events` for each task and relays its JSON events.
//!
//! stdout: one JSON event per line, re-emitted to the webviews as `brain-event`.
//! stdin:  control messages (stop, confirmation answers). Closing it stops the run.
//! stderr: the human log; its tail is attached to the final `exit` event.

use crate::{keys, settings, ui};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, State};

const STDERR_TAIL: usize = 40;

struct Running {
    id: u64,
    child: Child,
    stdin: Option<ChildStdin>,
    live: bool,
}

#[derive(Default)]
pub struct Brain {
    running: Mutex<Option<Running>>,
    seq: AtomicU64,
}

impl Brain {
    fn send(&self, msg: &Value) -> Result<(), String> {
        let mut guard = self.running.lock().map_err(|_| "brain state poisoned")?;
        let run = guard.as_mut().ok_or("no task is running")?;
        let stdin = run.stdin.as_mut().ok_or("the task is already stopping")?;
        writeln!(stdin, "{msg}").and_then(|_| stdin.flush()).map_err(|e| format!("the brain stopped listening: {e}"))
    }

    pub fn is_live(&self) -> bool {
        self.running.lock().ok().and_then(|g| g.as_ref().map(|r| r.live)).unwrap_or(false)
    }

    /// Ask the run to stop; kill it if it has not exited after `grace`.
    pub fn stop(&self, app: &AppHandle, reason: &str, grace: Duration) {
        let id = {
            let Ok(mut guard) = self.running.lock() else { return };
            let Some(run) = guard.as_mut() else { return };
            if let Some(stdin) = run.stdin.as_mut() {
                let _ = writeln!(stdin, "{}", json!({"type": "stop", "reason": reason}));
                let _ = stdin.flush();
            }
            run.id
        };
        let app = app.clone();
        thread::spawn(move || {
            thread::sleep(grace);
            let brain = app.state::<Brain>();
            let Ok(mut guard) = brain.running.lock() else { return };
            if let Some(run) = guard.as_mut() {
                if run.id == id && run.child.try_wait().ok().flatten().is_none() {
                    run.stdin = None;
                    let _ = run.child.kill();
                }
            }
        });
    }

    /// Stop now, for app exit.
    pub fn kill(&self) {
        if let Ok(mut guard) = self.running.lock() {
            if let Some(mut run) = guard.take() {
                run.stdin = None;
                let _ = run.child.kill();
                let _ = run.child.wait();
            }
        }
    }
}

/// Where freefall.exe is: settings, FREEFALL_BIN, a `.venv` above the app, the `.venv`
/// of the checkout the app was built from, PATH.
pub fn locate(s: &settings::Settings) -> Result<PathBuf, String> {
    if !s.freefall_path.is_empty() {
        let p = PathBuf::from(&s.freefall_path);
        return if p.is_file() { Ok(p) } else { Err(format!("not found: {}", p.display())) };
    }
    if let Some(p) = env::var_os("FREEFALL_BIN").map(PathBuf::from).filter(|p| p.is_file()) {
        return Ok(p);
    }
    if let Ok(exe) = env::current_exe() {
        for dir in exe.ancestors().skip(1).take(8) {
            let c = dir.join(".venv").join("Scripts").join("freefall.exe");
            if c.is_file() {
                return Ok(c);
            }
        }
    }
    // The checkout this app was built from: an installed copy still finds that .venv.
    if let Some(root) = Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(2) {
        let c = root.join(".venv").join("Scripts").join("freefall.exe");
        if c.is_file() {
            return Ok(c);
        }
    }
    if let Some(paths) = env::var_os("PATH") {
        for d in env::split_paths(&paths) {
            let c = d.join("freefall.exe");
            if c.is_file() {
                return Ok(c);
            }
        }
    }
    Err("freefall.exe not found. Install it with scripts\\install.ps1 or set its path in Settings.".into())
}

fn base_command(exe: &Path, s: &settings::Settings) -> Command {
    let mut cmd = Command::new(exe);
    for (env, value) in keys::saved() {
        cmd.env(env, value);
    }
    if !s.compat_base_url.is_empty() {
        cmd.env("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", &s.compat_base_url);
    }
    cmd.env("PYTHONUNBUFFERED", "1").env("PYTHONIOENCODING", "utf-8");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

#[tauri::command]
pub fn start_task(app: AppHandle, brain: State<'_, Brain>, text: String, live: bool) -> Result<u64, String> {
    let text = text.trim().to_string();
    if text.is_empty() {
        return Err("write what to do".into());
    }
    let mut guard = brain.running.lock().map_err(|_| "brain state poisoned")?;
    if let Some(run) = guard.as_mut() {
        if run.child.try_wait().ok().flatten().is_none() {
            return Err("a task is already running".into());
        }
    }
    let s = settings::load(&app);
    let exe = locate(&s)?;
    let runs = settings::data_dir(&app)?.join("runs");
    let mut cmd = base_command(&exe, &s);
    cmd.args(["run", "--events", "--text"])
        .arg(&text)
        .args(["--provider", &s.provider, "--decider", &s.decider, "--max-turns"])
        .arg(s.max_turns.to_string())
        .arg("--runs-dir")
        .arg(&runs);
    if live {
        cmd.args(["--live", "--yes-live"]);
    } else {
        cmd.arg("--dry-run");
    }
    cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("could not start {}: {e}", exe.display()))?;
    let id = brain.seq.fetch_add(1, Ordering::SeqCst) + 1;
    let stdout = child.stdout.take().ok_or("no stdout")?;
    let stderr = child.stderr.take().ok_or("no stderr")?;
    let stdin = child.stdin.take();
    *guard = Some(Running { id, child, stdin, live });
    drop(guard);

    let tail: Arc<Mutex<VecDeque<String>>> = Arc::default();
    let tail_w = tail.clone();
    thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            if let Ok(mut t) = tail_w.lock() {
                if t.len() == STDERR_TAIL {
                    t.pop_front();
                }
                t.push_back(line);
            }
        }
    });

    let app_r = app.clone();
    thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            let Ok(mut ev) = serde_json::from_str::<Value>(&line) else { continue };
            let kind = ev.get("type").and_then(Value::as_str).unwrap_or_default().to_owned();
            if matches!(kind.as_str(), "timing" | "session" | "decision") {
                continue; // bulky and not shown
            }
            if let Some(obj) = ev.as_object_mut() {
                obj.remove("context"); // the full model prompt of each turn
                obj.insert("task".into(), id.into());
            }
            if kind == "confirm_request" {
                ui::show_for_confirm(&app_r);
            }
            let _ = app_r.emit("brain-event", ev);
        }
        // stdout closed: the run is over
        let code = {
            let brain = app_r.state::<Brain>();
            let mut guard = brain.running.lock().ok();
            match guard.as_mut().and_then(|g| g.take_if(|r| r.id == id)) {
                Some(mut run) => {
                    run.stdin = None;
                    run.child.wait().ok().and_then(|s| s.code())
                }
                None => None,
            }
        };
        thread::sleep(Duration::from_millis(50)); // let stderr drain
        let stderr_tail: Vec<String> = tail.lock().map(|t| t.iter().cloned().collect()).unwrap_or_default();
        let _ = app_r.emit("brain-event", json!({"type": "exit", "task": id, "code": code, "stderr": stderr_tail}));
        ui::on_task_end(&app_r);
    });

    ui::on_task_start(&app, live);
    Ok(id)
}

#[tauri::command]
pub fn stop_task(app: AppHandle, brain: State<'_, Brain>) -> Result<(), String> {
    brain.stop(&app, "stopped in the app", Duration::from_secs(3));
    Ok(())
}

#[tauri::command]
pub fn answer_confirm(app: AppHandle, brain: State<'_, Brain>, id: u64, ok: bool) -> Result<(), String> {
    let res = brain.send(&json!({"type": "confirm", "id": id, "ok": ok}));
    ui::after_confirm(&app, brain.is_live());
    res
}

/// What the panel needs to know before the first task.
#[tauri::command]
pub fn env_info(app: AppHandle) -> Value {
    let s = settings::load(&app);
    // Keys already set in the user's environment also reach the brain.
    let env_keys: Vec<&str> = keys::KEY_ENVS
        .iter()
        .map(|(e, _)| *e)
        .filter(|e| env::var_os(e).is_some_and(|v| !v.is_empty()))
        .collect();
    let hotkey_ok = !app.state::<ui::UiState>().hotkey_failed.load(std::sync::atomic::Ordering::SeqCst);
    match locate(&s) {
        Ok(p) => json!({"freefall": p.display().to_string(), "error": null, "env_keys": env_keys, "hotkey_ok": hotkey_ok}),
        Err(e) => json!({"freefall": null, "error": e, "env_keys": env_keys, "hotkey_ok": hotkey_ok}),
    }
}

/// `freefall doctor` with the saved keys, for the settings page.
#[tauri::command]
pub async fn run_doctor(app: AppHandle) -> Result<String, String> {
    let s = settings::load(&app);
    let exe = locate(&s)?;
    tauri::async_runtime::spawn_blocking(move || {
        let out = base_command(&exe, &s)
            .arg("doctor")
            .stdin(Stdio::null())
            .output()
            .map_err(|e| format!("could not start {}: {e}", exe.display()))?;
        let mut text = String::from_utf8_lossy(&out.stdout).into_owned();
        text.push_str(&String::from_utf8_lossy(&out.stderr));
        Ok(text)
    })
    .await
    .map_err(|e| e.to_string())?
}
