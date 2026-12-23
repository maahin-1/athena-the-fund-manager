//! The dashboard's model settings: what models are reached and by which keys, and storing or deleting a provider key. All three are Python's work, asked of a warm helper of its own.
//!
//! A key passes through here once, from the request to the helper's stdin. It is never kept, logged, put on a command line or sent back: a request is refused with fixed text before the helper sees a badly shaped one,
//! the pool records only the operation's name, and nothing is cached. As for the portfolio, the command is never run from here when the helper cannot do the work (the route says 503).
use std::future::Future;
use std::process::Stdio;
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tokio::io::AsyncReadExt;
use tokio::process::Command;

use crate::helper::{HelperOp, HelperResult, Helpers, Next};

/// The whole time one helper call has, wait and start included.
pub const LIMIT: Duration = Duration::from_secs(15);
/// The longest key accepted.
const KEY_MAX: usize = 256;

/// What asks the helper: the standard one calls it; a test gives a stand-in.
pub type SettingsSource = Arc<dyn Fn(HelperOp, Vec<String>) -> Pin<Box<dyn Future<Output = HelperResult> + Send>> + Send + Sync>;

/// Why there is no data.
#[derive(Debug, PartialEq)]
pub enum Fault {
    /// The envelope said it failed; its messages never hold a key.
    Refused { error: Value, hint: Value },
    /// The envelope said the key store itself could not be read or written: nothing the caller sent is at fault.
    Store { error: Value, hint: Value },
    /// The helper gave no answer (the reason says why).
    Unavailable(&'static str),
}

pub fn provider_ok(name: &str) -> bool {
    matches!(name, "openrouter" | "nvidia" | "openai")
}

/// 1 to 256 characters of printable ASCII without a space: a key is one word and goes into an HTTP header.
pub fn key_shape_ok(value: &str) -> bool {
    (1..=KEY_MAX).contains(&value.len()) && value.bytes().all(|b| b.is_ascii_graphic())
}

/// The coding agents the settings know, by name (`athena.llm.agent_client.AGENTS`).
pub fn agent_ok(name: &str) -> bool {
    matches!(name, "claude-code" | "codex" | "gemini-cli")
}

/// How long after one sign-in window was opened for a coding agent another may be.
pub const LOGIN_GAP: Duration = Duration::from_secs(30);

/// At most one sign-in window per agent per `LOGIN_GAP`: a page that presses the button in a loop must not fill the screen with consoles. Python has the same limit; this one answers before the helper is asked.
#[derive(Default)]
pub struct LoginGate {
    last: Mutex<std::collections::HashMap<String, Instant>>,
}

impl LoginGate {
    /// True, and the window begins, when no start for `agent` is younger than `LOGIN_GAP`.
    pub fn try_start(&self, agent: &str, now: Instant) -> bool {
        let mut last = self.last.lock().unwrap();
        if last.get(agent).is_some_and(|began| now.saturating_duration_since(*began) < LOGIN_GAP) {
            return false;
        }
        last.insert(agent.to_string(), now);
        true
    }

    /// The window of a start the helper refused (nothing was opened) is given back, so the person can try again after fixing what it said.
    pub fn forget(&self, agent: &str) {
        self.last.lock().unwrap().remove(agent);
    }
}

pub struct ModelsAdmin {
    source: SettingsSource,
    login: LoginGate,
}

impl ModelsAdmin {
    pub fn new(source: SettingsSource) -> Arc<Self> {
        Arc::new(ModelsAdmin { source, login: LoginGate::default() })
    }

    /// The sign-in windows opened through this server.
    pub fn login_gate(&self) -> &LoginGate {
        &self.login
    }

    pub fn standard(helpers: Arc<Helpers>) -> Arc<Self> {
        Self::new(Arc::new(move |op, args| {
            let helpers = helpers.clone();
            Box::pin(async move { helpers.run(op, &args, LIMIT).await })
        }))
    }

    pub async fn status(&self) -> Result<Value, Fault> {
        self.ask(HelperOp::ModelsStatus, Vec::new()).await
    }

    /// The caller has checked `provider_ok` and `key_shape_ok`.
    pub async fn set_key(&self, provider: String, value: String) -> Result<Value, Fault> {
        self.ask(HelperOp::ModelsKeySet, vec![provider, value]).await
    }

    pub async fn delete_key(&self, provider: String) -> Result<Value, Fault> {
        self.ask(HelperOp::ModelsKeyDelete, vec![provider]).await
    }

    /// The envelope's data, for any operation of the settings helper (the chat's operations go through the same one).
    pub async fn ask(&self, op: HelperOp, args: Vec<String>) -> Result<Value, Fault> {
        let out = match (self.source)(op, args).await.next(op.idempotent()) {
            Next::Output(out) => out,
            Next::RunCommand => return Err(Fault::Unavailable("helper_failed")),
            Next::Stop(why) => return Err(Fault::Unavailable(why.reason())),
        };
        let Ok(mut envelope) = serde_json::from_slice::<Value>(&out) else { return Err(Fault::Unavailable("bad_reply")) };
        match envelope["ok"] {
            Value::Bool(true) if envelope["data"].is_object() => Ok(envelope["data"].take()),
            Value::Bool(false) => {
                let (error, hint) = (envelope["error"].take(), envelope["hint"].take());
                Err(if envelope["fault"] == "store" { Fault::Store { error, hint } } else { Fault::Refused { error, hint } })
            }
            _ => Err(Fault::Unavailable("bad_reply")),
        }
    }
}

/// The longest the check of a coding agent has: it starts the agent and sends it one prompt.
pub const CHECK_LIMIT: Duration = Duration::from_secs(200);
const CHECK_MAX_OUTPUT: u64 = 64 * 1024;
const CHECK_MAX_TEXT: usize = 400;

#[derive(Debug, PartialEq, Eq)]
pub enum CheckStart {
    BadRequest,
    /// A check is running: for which agent.
    Busy(String),
}

/// How the check is started, given the agent's name. Replaced in tests.
pub type CheckLauncher = Arc<dyn Fn(&str) -> Command + Send + Sync>;

enum CheckState {
    Idle,
    Running { agent: String, since: Instant },
    Done { agent: String, result: Value },
    Failed { agent: String, error: String },
}

/// The Check button of the settings: `python -m athena.agent models check --agent <name>`, one at a time, like the forensic job. The program prints one JSON envelope; only its own fields are kept.
pub struct ModelsCheck {
    state: Mutex<CheckState>,
    launch: CheckLauncher,
    limit: Duration,
}

impl ModelsCheck {
    pub fn new(launch: CheckLauncher) -> Arc<Self> {
        Self::with_limit(launch, CHECK_LIMIT)
    }

    pub fn with_limit(launch: CheckLauncher, limit: Duration) -> Arc<Self> {
        Arc::new(ModelsCheck { state: Mutex::new(CheckState::Idle), launch, limit })
    }

    pub fn standard(python: &str) -> Arc<Self> {
        let python = python.to_string();
        Self::new(Arc::new(move |agent| {
            let mut cmd = Command::new(&python);
            cmd.args(["-m", "athena.agent", "models", "check", "--agent", agent]);
            cmd
        }))
    }

    pub fn status(&self) -> Value {
        match &*self.state.lock().unwrap() {
            CheckState::Idle => json!({"state": "idle", "agent": null, "result": null}),
            CheckState::Running { agent, since } => json!({"state": "running", "agent": agent, "result": null, "seconds": since.elapsed().as_secs()}),
            CheckState::Done { agent, result } => json!({"state": "done", "agent": agent, "result": result}),
            CheckState::Failed { agent, error } => json!({"state": "failed", "agent": agent, "result": {"ok": false, "error": error}}),
        }
    }

    pub fn start(self: &Arc<Self>, agent: &str) -> Result<(), CheckStart> {
        if !agent_ok(agent) {
            return Err(CheckStart::BadRequest);
        }
        {
            let mut g = self.state.lock().unwrap();
            if let CheckState::Running { agent: running, .. } = &*g {
                return Err(CheckStart::Busy(running.clone()));
            }
            *g = CheckState::Running { agent: agent.to_string(), since: Instant::now() };
        }
        let (me, agent) = (self.clone(), agent.to_string());
        tokio::spawn(async move { me.run(agent).await });
        Ok(())
    }

    async fn run(self: Arc<Self>, agent: String) {
        let mut cmd = (self.launch)(&agent);
        cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).kill_on_drop(true);
        let outcome = match { crate::process::background(cmd.as_std_mut()); cmd.spawn() } {
            Err(_) => Err("the check could not be started".to_string()),
            Ok(mut child) => {
                let Some(stdout) = child.stdout.take() else { return self.finish(agent, Err("the check could not be started".into())) };
                let read = async {
                    let mut out = Vec::new();
                    let _ = stdout.take(CHECK_MAX_OUTPUT).read_to_end(&mut out).await;
                    out
                };
                let result = match tokio::time::timeout(self.limit, read).await {
                    Err(_) => Err("the check took too long and was stopped".to_string()),
                    Ok(out) => read_check(&out),
                };
                let _ = child.kill().await; // ended and waited for, whatever happened
                result
            }
        };
        self.finish(agent, outcome);
    }

    fn finish(&self, agent: String, outcome: Result<Value, String>) {
        *self.state.lock().unwrap() = match outcome {
            Ok(result) => CheckState::Done { agent, result },
            Err(error) => CheckState::Failed { agent, error },
        };
    }
}

fn text(v: &Value) -> Option<String> {
    v.as_str().map(|s| s.chars().take(CHECK_MAX_TEXT).collect())
}

/// The last line of the program's output as an envelope: only `ok`, and the data's agent, version and reason or the error and hint, are kept.
pub fn read_check(out: &[u8]) -> Result<Value, String> {
    const UNREADABLE: &str = "the check gave an answer this page cannot read";
    let line = String::from_utf8_lossy(out).lines().rev().find(|l| !l.trim().is_empty()).map(str::to_string).ok_or_else(|| UNREADABLE.to_string())?;
    let v: Value = serde_json::from_str(&line).map_err(|_| UNREADABLE.to_string())?;
    match v["ok"].as_bool() {
        Some(true) => Ok(json!({"ok": true, "data": {"agent": text(&v["data"]["agent"]), "version": text(&v["data"]["version"]), "reason": text(&v["data"]["reason"])}})),
        Some(false) => Ok(json!({"ok": false, "error": text(&v["error"]).unwrap_or_default(), "hint": text(&v["hint"]).unwrap_or_default()})),
        None => Err(UNREADABLE.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_is_one_word_of_at_most_256_printable_ascii_characters() {
        assert!(key_shape_ok("a") && key_shape_ok(&"a".repeat(256)) && key_shape_ok("sk-or-v1_A.b+c/d=~!"));
        for bad in ["", " ", "a b", "a\n", "a\t", "a\u{7f}", "\u{20b9}", &"a".repeat(257)] {
            assert!(!key_shape_ok(bad), "{bad:?}");
        }
        assert!(provider_ok("openrouter") && provider_ok("nvidia") && provider_ok("openai"));
        assert!(!provider_ok("azure") && !provider_ok("OpenAI") && !provider_ok(""));
    }

    /// The real pool in front of a stand-in child: neither its status nor the job records hold what was sent.
    #[tokio::test]
    async fn the_work_status_never_holds_the_key_that_went_through_the_helper() {
        let Some(python) = ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists()) else { return };
        let code = r#"
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    print(json.dumps({"id": r["id"], "ok": True, "out": json.dumps({"ok": True, "data": {"op": r["op"], "count": len(r["args"])}})}), flush=True)
"#;
        let helpers = Arc::new(Helpers::new(vec![python.into(), "-c".into(), code.into()], 1));
        let admin = ModelsAdmin::standard(helpers.clone());
        let data = admin.set_key("openai".into(), "sk-test-1234567890abcdef".into()).await.unwrap();
        assert_eq!(data, serde_json::json!({"op": "models_key_set", "count": 2}));
        let status = helpers.pool_view().status().to_string();
        assert!(status.contains("models_key_set") && !status.contains("sk-test"), "{status}");
        helpers.shutdown().await;
    }

    fn python() -> Option<&'static str> {
        ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists())
    }

    async fn settled(c: &Arc<ModelsCheck>) -> Value {
        for _ in 0..400 {
            let s = c.status();
            if s["state"] != "running" {
                return s;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        c.status()
    }

    fn printing(body: &'static str) -> Option<CheckLauncher> {
        let py = python()?;
        Some(Arc::new(move |_agent| {
            let mut c = Command::new(py);
            c.args(["-c", &format!("import sys\nsys.stdout.write({body:?})")]);
            c
        }))
    }

    #[test]
    fn only_the_known_agents_are_named() {
        assert!(agent_ok("claude-code") && agent_ok("codex") && agent_ok("gemini-cli"));
        for bad in ["", "Claude-Code", "claude", "--help", "claude-code ", "a;b"] {
            assert!(!agent_ok(bad), "{bad:?}");
        }
    }

    #[test]
    fn the_login_gate_allows_one_start_per_agent_per_thirty_seconds() {
        let gate = LoginGate::default();
        let t0 = Instant::now();
        assert!(gate.try_start("claude-code", t0));
        assert!(!gate.try_start("claude-code", t0), "the same instant");
        assert!(!gate.try_start("claude-code", t0 + Duration::from_secs(29)));
        assert!(gate.try_start("codex", t0 + Duration::from_secs(1)), "another agent has its own window");
        assert!(!gate.try_start("codex", t0 + Duration::from_secs(30)), "the window of codex began at 1 s");
        assert!(gate.try_start("claude-code", t0 + Duration::from_secs(30)), "30 s after the start it may be opened again");
        assert!(!gate.try_start("claude-code", t0 + Duration::from_secs(59)), "and that start began a new window");
        // a start that was refused by the helper (nothing opened) gives its window back
        gate.forget("codex");
        assert!(gate.try_start("codex", t0 + Duration::from_secs(31)));
        // a clock that reads earlier than the recorded start (it cannot) holds the window, it does not open it
        assert!(!gate.try_start("codex", t0));
    }

    #[tokio::test]
    async fn a_check_reads_the_one_envelope_and_keeps_only_its_own_fields() {
        let Some(launch) = printing("{\"ok\": true, \"data\": {\"agent\": \"codex\", \"version\": \"1.2\", \"reason\": \"passed\", \"extra\": \"SECRETVALUE\"}, \"token\": \"SECRETVALUE\"}\n") else { return };
        let c = ModelsCheck::new(launch);
        assert_eq!(c.status(), json!({"state": "idle", "agent": null, "result": null}));
        assert_eq!(c.start("nope"), Err(CheckStart::BadRequest));
        c.start("codex").unwrap();
        let s = settled(&c).await;
        assert_eq!(s, json!({"state": "done", "agent": "codex", "result": {"ok": true, "data": {"agent": "codex", "version": "1.2", "reason": "passed"}}}));
    }

    #[tokio::test]
    async fn a_failed_check_carries_its_error_and_a_second_check_waits_for_the_first() {
        let Some(launch) = printing("{\"ok\": false, \"error\": \"no tools check\", \"hint\": \"see docs\"}\n") else { return };
        let c = ModelsCheck::new(launch);
        c.start("codex").unwrap();
        assert_eq!(c.start("claude-code"), Err(CheckStart::Busy("codex".into())));
        let s = settled(&c).await;
        assert_eq!(s["result"], json!({"ok": false, "error": "no tools check", "hint": "see docs"}));
        let Some(launch) = printing("not json") else { return };
        let c = ModelsCheck::new(launch);
        c.start("codex").unwrap();
        let s = settled(&c).await;
        assert_eq!((s["state"].as_str(), s["result"]["ok"].clone()), (Some("failed"), json!(false)));
    }

    #[tokio::test]
    async fn a_check_past_its_limit_is_stopped() {
        let Some(py) = python() else { return };
        let c = ModelsCheck::with_limit(Arc::new(move |_| {
            let mut c = Command::new(py);
            c.args(["-c", "import time\ntime.sleep(30)"]);
            c
        }), Duration::from_millis(300));
        c.start("codex").unwrap();
        let s = settled(&c).await;
        assert_eq!((s["state"].as_str(), s["result"]["error"].as_str()), (Some("failed"), Some("the check took too long and was stopped")));
    }

    #[test]
    fn the_standard_check_names_the_agent_as_an_argument_and_nothing_else() {
        let mut c = (ModelsCheck::standard("python").launch)("codex");
        let args: Vec<String> = c.as_std_mut().get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(args, ["-m", "athena.agent", "models", "check", "--agent", "codex"]);
    }
}
