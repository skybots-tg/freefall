//! Runs `freefall run --events --wait-task` for each task and relays its JSON events.
//!
//! stdout: one JSON event per line, re-emitted to the webviews as `brain-event`.
//! stdin:  the task first, then control messages (stop, confirmation answers).
//!         Closing it stops the run.
//! stderr: the human log; its tail is attached to the final `exit` event.
//!
//! The brain is started when the panel opens, before the user has finished typing:
//! Python then has its modules loaded when the task arrives, which saves about 0.4 s
//! a task. A brain that got no task is closed after `WARM_IDLE` with the panel hidden.

use crate::{keys, settings, ui};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::env;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, ChildStderr, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, State};

const STDERR_TAIL: usize = 40;
/// How long a started brain may wait for a task while the panel is hidden.
const WARM_IDLE: Duration = Duration::from_secs(300);

struct Running {
    id: u64,
    child: Child,
    stdin: Option<ChildStdin>,
    live: bool,
}

/// A brain that has loaded and waits for its task on stdin.
struct Warm {
    id: u64,
    child: Child,
    stdin: ChildStdin,
    /// What it was started with (model, keys, paths): a task never runs on stale settings.
    sig: u64,
    born_ms: u64,
}

impl Warm {
    fn alive(&mut self) -> bool {
        self.child.try_wait().ok().flatten().is_none()
    }

    fn close(mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[derive(Default)]
pub struct Brain {
    running: Mutex<Option<Running>>,
    warm: Mutex<Option<Warm>>,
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
        if let Some(w) = self.warm.lock().ok().and_then(|mut g| g.take()) {
            w.close();
        }
    }
}

/// Everything a started brain depends on. Keys are hashed, never kept.
fn signature(exe: &Path, s: &settings::Settings, runs: &Path) -> u64 {
    let mut h = DefaultHasher::new();
    (exe, runs, &s.provider, &s.decider, s.max_turns, &s.compat_base_url).hash(&mut h);
    keys::saved().hash(&mut h);
    for e in ["FREEFALL_BIN", "PATH"] {
        env::var_os(e).hash(&mut h);
    }
    h.finish()
}

struct Plan {
    exe: PathBuf,
    s: settings::Settings,
    runs: PathBuf,
    sig: u64,
}

fn plan(app: &AppHandle) -> Result<Plan, String> {
    let s = settings::load(app);
    let exe = locate(&s)?;
    let runs = settings::data_dir(app)?.join("runs");
    let sig = signature(&exe, &s, &runs);
    Ok(Plan { exe, s, runs, sig })
}

/// Start a brain that loads and then waits for its task on stdin.
fn spawn_brain(app: &AppHandle, p: &Plan) -> Result<Warm, String> {
    let mut cmd = base_command(&p.exe, &p.s);
    cmd.args(["run", "--events", "--wait-task", "--provider", &p.s.provider, "--decider", &p.s.decider, "--max-turns"])
        .arg(p.s.max_turns.to_string())
        .arg("--runs-dir")
        .arg(&p.runs);
    cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("could not start {}: {e}", p.exe.display()))?;
    let id = app.state::<Brain>().seq.fetch_add(1, Ordering::SeqCst) + 1;
    let (Some(stdin), Some(stdout), Some(stderr)) = (child.stdin.take(), child.stdout.take(), child.stderr.take()) else {
        let _ = child.kill();
        let _ = child.wait();
        return Err("could not connect to the brain".into());
    };
    relay(app, id, stdout, stderr);
    Ok(Warm { id, child, stdin, sig: p.sig, born_ms: ui::now_ms() })
}

/// Have a brain ready for the next task, unless one with the same settings already is.
pub fn prewarm(app: &AppHandle) {
    let Ok(p) = plan(app) else { return };
    let brain = app.state::<Brain>();
    let Ok(mut guard) = brain.warm.lock() else { return };
    if let Some(w) = guard.as_mut() {
        if w.sig == p.sig && w.alive() {
            return;
        }
    }
    if let Some(old) = guard.take() {
        old.close();
    }
    if let Ok(w) = spawn_brain(app, &p) {
        close_when_idle(app, w.id);
        *guard = Some(w);
    }
}

/// `prewarm` off the calling thread: starting a process takes a few milliseconds.
pub fn prewarm_soon(app: &AppHandle) {
    let app = app.clone();
    thread::spawn(move || prewarm(&app));
}

/// Close a waiting brain once the panel has been hidden for `WARM_IDLE`.
fn close_when_idle(app: &AppHandle, id: u64) {
    let app = app.clone();
    thread::spawn(move || loop {
        thread::sleep(Duration::from_secs(30));
        // Ask the window before taking the lock: `start_task` runs on the main thread
        // and takes it, while a window query waits for the main thread.
        let (visible, shown) = (ui::panel_visible(&app), ui::last_shown_ms(&app));
        let brain = app.state::<Brain>();
        let Ok(mut guard) = brain.warm.lock() else { return };
        let Some(w) = guard.as_ref().filter(|w| w.id == id) else { return };
        if !visible && ui::now_ms().saturating_sub(w.born_ms.max(shown)) > WARM_IDLE.as_millis() as u64 {
            if let Some(w) = guard.take() {
                w.close();
            }
            return;
        }
    });
}

/// Relay the brain's events to the webviews until its stdout closes.
fn relay(app: &AppHandle, id: u64, stdout: ChildStdout, stderr: ChildStderr) {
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
        // stdout closed. `start_task` files a brain under `running` before it lets go of
        // that lock, so a brain not found there never got a task: close it quietly.
        let brain = app_r.state::<Brain>();
        let run = brain.running.lock().ok().and_then(|mut g| g.take_if(|r| r.id == id));
        let Some(mut run) = run else {
            if let Some(w) = brain.warm.lock().ok().and_then(|mut g| g.take_if(|w| w.id == id)) {
                w.close();
            }
            return;
        };
        run.stdin = None;
        let code = run.child.wait().ok().and_then(|s| s.code());
        thread::sleep(Duration::from_millis(50)); // let stderr drain
        let stderr_tail: Vec<String> = tail.lock().map(|t| t.iter().cloned().collect()).unwrap_or_default();
        let _ = app_r.emit("brain-event", json!({"type": "exit", "task": id, "code": code, "stderr": stderr_tail}));
        ui::on_task_end(&app_r);
    });
}

fn send_task(w: &mut Warm, msg: &str) -> std::io::Result<()> {
    writeln!(w.stdin, "{msg}")?;
    w.stdin.flush()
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
    let p = plan(&app)?;
    let msg = json!({"type": "task", "text": text, "live": live}).to_string();
    // The brain started when the panel opened, if it is still up and has the same settings.
    let mut ready = None;
    if let Some(mut w) = brain.warm.lock().ok().and_then(|mut g| g.take()) {
        if w.sig == p.sig && w.alive() && send_task(&mut w, &msg).is_ok() {
            ready = Some(w);
        } else {
            w.close();
        }
    }
    let w = match ready {
        Some(w) => w,
        None => {
            let mut w = spawn_brain(&app, &p)?;
            if let Err(e) = send_task(&mut w, &msg) {
                w.close();
                return Err(format!("the brain stopped listening: {e}"));
            }
            w
        }
    };
    let id = w.id;
    *guard = Some(Running { id, child: w.child, stdin: Some(w.stdin), live });
    drop(guard);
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
