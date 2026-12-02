//! Starts and supervises the Python backend process.

use std::{
    env, fs,
    net::{SocketAddr, TcpStream},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    thread,
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};

const DEFAULT_PORT: u16 = 8765;
const STARTUP_TIMEOUT: Duration = Duration::from_secs(45);
const POLL_INTERVAL: Duration = Duration::from_millis(400);

#[derive(Clone, Debug, Serialize)]
#[serde(tag = "status", rename_all = "lowercase")]
pub enum BackendStatus {
    Starting,
    Ready { port: u16, token: String },
    Failed { error: String },
}

const MAX_RESTARTS: u32 = 3;
const SUPERVISE_INTERVAL: Duration = Duration::from_secs(2);

pub struct BackendState {
    status: Mutex<BackendStatus>,
    child: Mutex<Option<Child>>,
    starting: Mutex<()>,
    stopping: AtomicBool,
}

impl Default for BackendState {
    fn default() -> Self {
        Self {
            status: Mutex::new(BackendStatus::Starting),
            child: Mutex::new(None),
            starting: Mutex::new(()),
            stopping: AtomicBool::new(false),
        }
    }
}

impl BackendState {
    pub fn status(&self) -> BackendStatus {
        self.status.lock().unwrap().clone()
    }

    /// Blocks until the backend is reachable (spawning it if needed) and records the result,
    /// including a fresh token. A concurrent call returns immediately.
    pub fn start(&self) {
        let Ok(_guard) = self.starting.try_lock() else {
            return;
        };
        *self.status.lock().unwrap() = BackendStatus::Starting;
        let result = self.ensure_running();
        if let Err(error) = &result {
            eprintln!("[zoro] backend failed to start: {error}");
        }
        *self.status.lock().unwrap() = match result {
            Ok((port, token)) => BackendStatus::Ready { port, token },
            Err(error) => BackendStatus::Failed { error },
        };
    }

    /// Restarts a backend this shell spawned if it exits unexpectedly (bounded).
    pub fn supervise(&self) {
        let mut restarts = 0;
        loop {
            thread::sleep(SUPERVISE_INTERVAL);
            if self.stopping.load(Ordering::SeqCst) {
                return;
            }
            let exited = match self.child.lock().unwrap().as_mut() {
                Some(child) => matches!(child.try_wait(), Ok(Some(_))),
                None => false,
            };
            if !exited {
                continue;
            }
            self.child.lock().unwrap().take();
            if restarts >= MAX_RESTARTS {
                *self.status.lock().unwrap() = BackendStatus::Failed {
                    error: format!(
                        "The backend stopped unexpectedly {MAX_RESTARTS} times. See {}",
                        logs_dir().join("zoro.log").display()
                    ),
                };
                return;
            }
            restarts += 1;
            eprintln!("[zoro] backend exited; restarting ({restarts}/{MAX_RESTARTS})");
            self.start();
        }
    }

    /// Kills the backend if this shell started it. An externally started backend is left alone.
    pub fn stop(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        if let Some(mut child) = self.child.lock().unwrap().take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }

    fn ensure_running(&self) -> Result<(u16, String), String> {
        let port = configured_port();
        if !port_open(port) {
            self.spawn(port)?;
        }
        let deadline = Instant::now() + STARTUP_TIMEOUT;
        loop {
            if port_open(port) {
                if let Some(token) = read_runtime_token(port) {
                    return Ok((port, token));
                }
            }
            if let Some(child) = self.child.lock().unwrap().as_mut() {
                if let Ok(Some(status)) = child.try_wait() {
                    return Err(format!(
                        "The backend exited during startup ({status}). See {}",
                        logs_dir().join("zoro.log").display()
                    ));
                }
            }
            if Instant::now() > deadline {
                return Err(format!(
                    "The backend did not become ready within {} seconds.",
                    STARTUP_TIMEOUT.as_secs()
                ));
            }
            thread::sleep(POLL_INTERVAL);
        }
    }

    fn spawn(&self, port: u16) -> Result<(), String> {
        let dir = backend_dir();
        let python = python_exe(&dir);
        if !python.exists() {
            return Err(format!(
                "Python environment not found at {}. Run scripts\\setup.ps1 first.",
                python.display()
            ));
        }
        let mut cmd = Command::new(&python);
        cmd.args(["-m", "zoro"])
            .current_dir(&dir)
            .env("ZORO_PARENT_PID", std::process::id().to_string())
            .env("ZORO_PORT", port.to_string())
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        let child = cmd
            .spawn()
            .map_err(|e| format!("Could not launch {}: {e}", python.display()))?;
        *self.child.lock().unwrap() = Some(child);
        Ok(())
    }
}

#[derive(Deserialize)]
struct RuntimeFile {
    port: u16,
    token: String,
}

fn configured_port() -> u16 {
    env::var("ZORO_PORT")
        .ok()
        .and_then(|p| p.parse().ok())
        .unwrap_or(DEFAULT_PORT)
}

fn port_open(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok()
}

fn data_dir() -> PathBuf {
    if let Ok(dir) = env::var("ZORO_DATA_DIR") {
        return PathBuf::from(dir);
    }
    let base = env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".into());
    PathBuf::from(base).join("ZORO")
}

fn logs_dir() -> PathBuf {
    data_dir().join("logs")
}

fn read_runtime_token(port: u16) -> Option<String> {
    let text = fs::read_to_string(data_dir().join("runtime").join("backend.json")).ok()?;
    let runtime: RuntimeFile = serde_json::from_str(&text).ok()?;
    (runtime.port == port).then_some(runtime.token)
}

/// The backend lives next to the desktop app in the repository. Override with ZORO_BACKEND_DIR.
fn backend_dir() -> PathBuf {
    if let Ok(dir) = env::var("ZORO_BACKEND_DIR") {
        return PathBuf::from(dir);
    }
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("backend")
}

fn python_exe(backend_dir: &std::path::Path) -> PathBuf {
    if let Ok(python) = env::var("ZORO_PYTHON") {
        return PathBuf::from(python);
    }
    backend_dir.join(".venv").join("Scripts").join("python.exe")
}
