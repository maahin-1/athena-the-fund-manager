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

/// The coding agents that cannot have their own tools switched off and are run contained (Python's `{n for n, s in AGENTS.items() if s.contained}`). `tests/test_model_picker_limits.py` keeps the two equal.
pub const CONTAINED_AGENTS: [&str; 2] = ["codex", "gemini-cli"];
/// The version of the acknowledgement text each contained agent is acknowledged at (Python's `athena.llm.acks.ACK_VERSIONS`; kept equal by the same test). Changing a text means changing its version here and there.
pub const ACK_VERSIONS: [(&str, &str); 2] = [("codex", "codex-2026-12-24"), ("gemini-cli", "gemini-cli-2026-12-24")];
/// The longest body of the acknowledgement routes (`{"version": ...}`).
pub const ACK_BODY_MAX: usize = 1024;

/// A contained agent, by name.
pub fn contained_ok(name: &str) -> bool {
    CONTAINED_AGENTS.contains(&name)
}

/// Whether `v` is the version of the text now in code for the contained agent `name`.
pub fn ack_version_ok(name: &str, v: &str) -> bool {
    ACK_VERSIONS.iter().any(|(n, version)| *n == name && *version == v)
}

/// The roles a model can be picked for. Python's `picks.ROLES`; `tests/test_model_picker_limits.py` keeps the two equal.
pub const PICK_ROLES: [&str; 3] = ["specialist", "judge", "chat"];
/// The limits of section 5.2 of the picker's design. Each equals its Python twin in `athena.llm.custom` and `athena.llm.agent_client`.
pub const CUSTOM_ID_MAX: usize = 24;
pub const LABEL_MAX: usize = 40;
pub const BASE_URL_MAX: usize = 200;
pub const CUSTOM_MODELS_MAX: usize = 8;
pub const MODEL_ID_MAX: usize = 100;

/// The words of section 6 of the design for a custom id of the wrong shape. Python's `_MSG_ID`; `tests/test_model_picker_limits.py` keeps the two equal.
pub const CUSTOM_ID_SHAPE_TEXT: &str = "A name is 1 to 24 lowercase letters, digits and -, starting with a letter.";
/// The words of section 6 for a well-formed custom id that is a provider's or a coding agent's name. Python's `_MSG_CLASH`; kept equal by the same test.
pub const CUSTOM_ID_CLASH_TEXT: &str = "That name belongs to a built-in provider or coding agent.";

/// `^[a-z][a-z0-9-]{0,23}$`, the shape alone.
fn custom_id_shape_ok(s: &str) -> bool {
    let b = s.as_bytes();
    (1..=CUSTOM_ID_MAX).contains(&b.len()) && b[0].is_ascii_lowercase() && b.iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'-')
}

/// Why a custom id is refused, in the words of section 6, or `None`: the wrong shape (checked first, as Python does) or a built-in name (a route named `openai` is the provider).
pub fn custom_id_refusal(s: &str) -> Option<&'static str> {
    if !custom_id_shape_ok(s) {
        Some(CUSTOM_ID_SHAPE_TEXT)
    } else if provider_ok(s) || agent_ok(s) {
        Some(CUSTOM_ID_CLASH_TEXT)
    } else {
        None
    }
}

/// `^[a-z][a-z0-9-]{0,23}$`, and not the name of a provider or a coding agent.
pub fn custom_id_ok(s: &str) -> bool {
    custom_id_refusal(s).is_none()
}

/// A provider, a coding agent, or `custom:<id>`. Whether the route is usable is Python's to say (`codex` has a name but is not supported).
pub fn route_ok(s: &str) -> bool {
    provider_ok(s) || agent_ok(s) || s.strip_prefix("custom:").is_some_and(custom_id_ok)
}

/// `^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}$`.
pub fn model_id_ok(s: &str) -> bool {
    let b = s.as_bytes();
    (1..=MODEL_ID_MAX).contains(&b.len()) && b[0].is_ascii_alphanumeric() && b.iter().all(|c| c.is_ascii_alphanumeric() || b"._:/[]-".contains(c))
}

/// 1 to 40 characters, none a control character.
pub fn label_ok(s: &str) -> bool {
    let n = s.chars().count();
    (1..=LABEL_MAX).contains(&n) && !s.chars().any(char::is_control)
}

/// Why a base URL has the wrong shape, in the words of section 6 of the design, or `None`. Only the shape: the address rules (private ranges, name clashes, resolution) are Python's, and a shape that passes here may still be refused there.
pub fn base_url_refusal(s: &str) -> Option<&'static str> {
    if s.is_empty() || s.len() > BASE_URL_MAX || !s.bytes().all(|b| b.is_ascii_graphic()) || s.contains('\\') {
        return Some("A base URL is at most 200 ASCII characters with no spaces.");
    }
    if s.contains(['@', '?', '#']) {
        return Some("A base URL cannot hold a user name, password, ?query or #fragment. Put the key in the key field.");
    }
    if s.contains('[') {
        return Some("An IPv6 address cannot be used yet; use a host name.");
    }
    const SCHEME: &str = "A base URL starts with https://, or http://127.0.0.1 or http://localhost for a program on this computer.";
    let host_of = |rest: &str| rest.split(['/', ':']).next().unwrap_or("").to_string();
    if let Some(rest) = s.strip_prefix("https://") {
        return if host_of(rest).is_empty() { Some(SCHEME) } else { None };
    }
    if let Some(rest) = s.strip_prefix("http://") {
        // plain http is for this computer: a host name other than `localhost` is refused here; a numeric address is judged by Python (only 127.0.0.1 passes there)
        let host = host_of(rest);
        let numeric = !host.is_empty() && host.bytes().all(|b| b.is_ascii_digit() || b == b'.');
        return if host == "localhost" || numeric { None } else { Some(SCHEME) };
    }
    Some(SCHEME)
}

/// The shape check of section 5.2: length, character set, scheme and no `@ ? # [ \`.
pub fn base_url_shape_ok(s: &str) -> bool {
    base_url_refusal(s).is_none()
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

    /// A check without the sandbox probe.
    #[cfg_attr(not(test), allow(dead_code))]
    pub fn start(self: &Arc<Self>, agent: &str) -> Result<(), CheckStart> {
        self.start_with(agent, false)
    }

    /// The program of one job: the launcher's command, and `--probe` after it when the probe was asked for.
    fn command_for(&self, agent: &str, probe: bool) -> Command {
        let mut cmd = (self.launch)(agent);
        if probe {
            cmd.arg("--probe");
        }
        cmd
    }

    /// As `start`; `probe` makes the job the optional sandbox probe (`athena models check --agent <name> --probe`).
    pub fn start_with(self: &Arc<Self>, agent: &str, probe: bool) -> Result<(), CheckStart> {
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
        tokio::spawn(async move { me.run(agent, probe).await });
        Ok(())
    }

    async fn run(self: Arc<Self>, agent: String, probe: bool) {
        let mut cmd = self.command_for(&agent, probe);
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

/// The longest a refresh of the detected model lists has: it asks each provider, and Codex, for the names it offers.
pub const REFRESH_LIMIT: Duration = Duration::from_secs(90);
/// The most routes one refresh may name.
pub const REFRESH_ROUTES_MAX: usize = 12;
const REFRESH_MAX_OUTPUT: u64 = 64 * 1024;

/// 1 to `REFRESH_ROUTES_MAX` route names, each `route_ok`, none twice.
pub fn refresh_routes_ok(routes: &[String]) -> bool {
    (1..=REFRESH_ROUTES_MAX).contains(&routes.len()) && routes.iter().enumerate().all(|(i, route)| route_ok(route) && !routes[..i].contains(route))
}

#[derive(Debug, PartialEq)]
pub enum RefreshStart {
    BadRequest,
    /// A refresh is running: of which routes (`"all"`, or their names).
    Busy(Value),
}

/// How the refresh is started, before its `--route` arguments are added. Replaced in tests.
pub type RefreshLauncher = Arc<dyn Fn() -> Command + Send + Sync>;

enum RefreshState {
    Idle,
    Running { routes: Value, since: Instant },
    Done { routes: Value, result: Value },
    Failed { routes: Value, error: String },
}

/// The refresh of the detected model lists: `python -m athena.agent models refresh [--route R]...`, one at a time. It sends no prompt. The program prints one JSON envelope; only `read_refresh`'s fields are kept.
pub struct ModelsRefresh {
    state: Mutex<RefreshState>,
    launch: RefreshLauncher,
    limit: Duration,
}

impl ModelsRefresh {
    pub fn new(launch: RefreshLauncher) -> Arc<Self> {
        Self::with_limit(launch, REFRESH_LIMIT)
    }

    pub fn with_limit(launch: RefreshLauncher, limit: Duration) -> Arc<Self> {
        Arc::new(ModelsRefresh { state: Mutex::new(RefreshState::Idle), launch, limit })
    }

    pub fn standard(python: &str) -> Arc<Self> {
        let python = python.to_string();
        Self::new(Arc::new(move || {
            let mut cmd = Command::new(&python);
            cmd.args(["-m", "athena.agent", "models", "refresh"]);
            cmd
        }))
    }

    pub fn status(&self) -> Value {
        match &*self.state.lock().unwrap() {
            RefreshState::Idle => json!({"state": "idle", "routes": null, "result": null}),
            RefreshState::Running { routes, since } => json!({"state": "running", "routes": routes, "result": null, "seconds": since.elapsed().as_secs()}),
            RefreshState::Done { routes, result } => json!({"state": "done", "routes": routes, "result": result}),
            RefreshState::Failed { routes, error } => json!({"state": "failed", "routes": routes, "result": {"ok": false, "error": error}}),
        }
    }

    /// The program of one job: the launcher's command, and each route after it as its own `--route` argument. No route named is every route.
    fn command_for(&self, routes: Option<&[String]>) -> Command {
        let mut cmd = (self.launch)();
        for route in routes.unwrap_or_default() {
            cmd.args(["--route", route]);
        }
        cmd
    }

    /// Start the job for `routes`, or for every route when `None`.
    pub fn start(self: &Arc<Self>, routes: Option<Vec<String>>) -> Result<(), RefreshStart> {
        if routes.as_deref().is_some_and(|r| !refresh_routes_ok(r)) {
            return Err(RefreshStart::BadRequest);
        }
        let shown = routes.as_ref().map_or_else(|| json!("all"), |r| json!(r));
        {
            let mut g = self.state.lock().unwrap();
            if let RefreshState::Running { routes: running, .. } = &*g {
                return Err(RefreshStart::Busy(running.clone()));
            }
            *g = RefreshState::Running { routes: shown.clone(), since: Instant::now() };
        }
        let me = self.clone();
        tokio::spawn(async move {
            let outcome = me.run(routes).await;
            *me.state.lock().unwrap() = match outcome {
                Ok(result) => RefreshState::Done { routes: shown, result },
                Err(error) => RefreshState::Failed { routes: shown, error },
            };
        });
        Ok(())
    }

    async fn run(&self, routes: Option<Vec<String>>) -> Result<Value, String> {
        const NOT_STARTED: &str = "the refresh could not be started";
        let mut cmd = self.command_for(routes.as_deref());
        cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).kill_on_drop(true);
        crate::process::background(cmd.as_std_mut());
        let mut child = cmd.spawn().map_err(|_| NOT_STARTED.to_string())?;
        let stdout = child.stdout.take().ok_or_else(|| NOT_STARTED.to_string())?;
        let read = async {
            let mut out = Vec::new();
            let _ = stdout.take(REFRESH_MAX_OUTPUT).read_to_end(&mut out).await;
            out
        };
        let result = match tokio::time::timeout(self.limit, read).await {
            Err(_) => Err("the refresh took too long and was stopped".to_string()),
            Ok(out) => read_refresh(&out),
        };
        let _ = child.kill().await; // ended and waited for, whatever happened
        result
    }
}

/// The last line of the program's output as an envelope. Of each route only `route`, `source`, `shown` and `error` are kept (a key that is not a route name is dropped); of a failure the error and hint.
pub fn read_refresh(out: &[u8]) -> Result<Value, String> {
    const UNREADABLE: &str = "the refresh gave an answer this page cannot read";
    let line = String::from_utf8_lossy(out).lines().rev().find(|l| !l.trim().is_empty()).map(str::to_string).ok_or_else(|| UNREADABLE.to_string())?;
    let v: Value = serde_json::from_str(&line).map_err(|_| UNREADABLE.to_string())?;
    match v["ok"].as_bool() {
        Some(true) => {
            let routes = v["data"]["routes"].as_object().ok_or_else(|| UNREADABLE.to_string())?;
            let rows: Vec<Value> = routes
                .iter()
                .filter(|(route, row)| route_ok(route) && row.is_object())
                .map(|(route, row)| json!({"route": route, "source": text(&row["source"]), "shown": row["shown"].as_u64(), "error": text(&row["error"])}))
                .collect();
            Ok(json!({"ok": true, "data": {"routes": rows}}))
        }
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
    fn route_and_model_id_shapes() {
        assert_eq!((PICK_ROLES, CUSTOM_ID_MAX, LABEL_MAX, BASE_URL_MAX, CUSTOM_MODELS_MAX, MODEL_ID_MAX), (["specialist", "judge", "chat"], 24, 40, 200, 8, 100));
        let long_custom = format!("custom:a{}", "b".repeat(23));
        for good in ["openrouter", "nvidia", "openai", "claude-code", "codex", "gemini-cli", "custom:ollama", "custom:a", "custom:a-b-1", long_custom.as_str()] {
            assert!(route_ok(good), "{good:?}");
        }
        let too_long_custom = format!("custom:a{}", "b".repeat(24));
        for bad in ["", "custom", "custom:", "custom:A", "custom:openai", "custom:claude-code", "custom:codex", "custom:a_b", "custom:-a", "custom:1a", "custom::a", "custom:ollama ", "Custom:a", "OpenAI", "none", "azure", "openai ", too_long_custom.as_str()] {
            assert!(!route_ok(bad), "{bad:?}");
        }
        let id100 = format!("a{}", "b".repeat(99));
        for good in ["sonnet", "gpt-5.4", "llama3.1:8b", "nvidia/nemotron-3-super-120b-a12b:free", "claude-opus-4-5[1m]", "a", "A1", id100.as_str()] {
            assert!(model_id_ok(good), "{good:?}");
        }
        let id101 = format!("a{}", "b".repeat(100));
        for bad in ["", "-a", ".a", "_a", "/a", "[a", "a b", "a\n", "a;b", "a@b", "a\\b", "a$b", "\u{e9}", "a\u{e9}", id101.as_str()] {
            assert!(!model_id_ok(bad), "{bad:?}");
        }
    }

    #[test]
    fn custom_id_label_and_base_url_shapes() {
        assert!(custom_id_ok("ollama") && custom_id_ok("a") && custom_id_ok("a-b-2") && custom_id_ok(&format!("a{}", "b".repeat(23))));
        for bad in ["", "A", "a_b", "-a", "1a", "a b", "a.b", "openrouter", "nvidia", "openai", "claude-code", "codex", "gemini-cli", &format!("a{}", "b".repeat(24)), "\u{e9}a"] {
            assert!(!custom_id_ok(bad), "{bad:?}");
        }
        assert!(label_ok("Ollama on this PC") && label_ok("a") && label_ok(&"x".repeat(40)) && label_ok(&"\u{20b9}".repeat(40)));
        for bad in ["", &"x".repeat(41), "a\nb", "a\tb", "a\u{7f}", "a\0", "\u{85}"] {
            assert!(!label_ok(bad), "{bad:?}");
        }
        for good in ["https://api.example.com/v1", "https://api.openai.com/v1", "http://127.0.0.1:11434/v1", "http://localhost:11434/v1", "http://localhost", &format!("https://{}", "a".repeat(192))] {
            assert!(base_url_shape_ok(good), "{good:?}");
        }
        // a shape only: a private address passes here and is refused by Python
        assert!(base_url_shape_ok("http://10.0.0.1") && base_url_shape_ok("https://192.168.1.1/v1"));
        for bad in [
            "", "ftp://x.test", "https://", "http://", "example.com", "http://example.com", "http://localhost.evil.test", "http://127.0.0.1.evil.test", "HTTPS://x.test",
            "https://u@h.test", "https://u:p@h.test", "https://h.test/?a=1", "https://h.test/#f", "https://[::1]/v1", "http://[::1]:11434", "https://h.test\\x", "https://a b.test", "https://h.test/\n",
            "https://h\u{e9}.test", &format!("https://{}", "a".repeat(193)),
        ] {
            assert!(!base_url_shape_ok(bad), "{bad:?}");
        }
        // every refusal is fixed text that never holds the value
        for bad in ["https://u:SECRETPART@h.test", "ftp://SECRETPART", "https://[SECRETPART]", &format!("https://{}", "SECRETPART".repeat(30))] {
            assert!(!base_url_refusal(bad).unwrap().contains("SECRETPART"), "{bad:?}");
        }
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
    fn contained_agents_and_ack_versions() {
        assert_eq!(CONTAINED_AGENTS, ["codex", "gemini-cli"]);
        assert_eq!(ACK_VERSIONS, [("codex", "codex-2026-12-24"), ("gemini-cli", "gemini-cli-2026-12-24")]);
        assert_eq!(ACK_BODY_MAX, 1024);
        assert!(contained_ok("codex") && contained_ok("gemini-cli"));
        for bad in ["", "claude-code", "Codex", "codex ", "gemini", "openai", "--help", "custom:codex"] {
            assert!(!contained_ok(bad), "{bad:?}");
        }
        assert!(CONTAINED_AGENTS.iter().all(|n| agent_ok(n)), "a contained agent is a known agent");
        assert!(ack_version_ok("codex", "codex-2026-12-24") && ack_version_ok("gemini-cli", "gemini-cli-2026-12-24"));
        for (name, version) in [
            ("codex", "gemini-cli-2026-12-24"), ("gemini-cli", "codex-2026-12-24"), ("codex", "codex-2026-12-23"), ("codex", "codex-2026-12-25"), ("codex", ""), ("codex", "codex-2026-12-24 "),
            ("codex", "CODEX-2026-12-24"), ("codex", "codex"), ("claude-code", "claude-code-2026-12-24"), ("claude-code", ""), ("", ""), ("", "codex-2026-12-24"), ("openai", "codex-2026-12-24"),
        ] {
            assert!(!ack_version_ok(name, version), "{name:?} {version:?}");
        }
    }

    #[test]
    fn check_launcher_probe_argument() {
        let check = ModelsCheck::standard("python");
        let args = |agent: &str, probe: bool| -> Vec<String> { check.command_for(agent, probe).as_std_mut().get_args().map(|a| a.to_string_lossy().into_owned()).collect() };
        assert_eq!(args("codex", false), ["-m", "athena.agent", "models", "check", "--agent", "codex"], "no probe unless asked");
        assert_eq!(args("codex", true), ["-m", "athena.agent", "models", "check", "--agent", "codex", "--probe"]);
        assert_eq!(args("gemini-cli", true).last().map(String::as_str), Some("--probe"));
        assert_eq!(args("claude-code", false).iter().filter(|a| *a == "--probe").count(), 0);
    }

    #[tokio::test]
    async fn start_with_hands_the_probe_choice_to_the_job_and_start_never_probes() {
        let Some(py) = python() else { return };
        // the stand-in reports its own extra arguments as the agent field of the one envelope
        let c = ModelsCheck::new(Arc::new(move |_agent| {
            let mut c = Command::new(py);
            c.args(["-c", "import sys, json\nprint(json.dumps({'ok': True, 'data': {'agent': ','.join(sys.argv[1:]), 'version': '1', 'reason': 'passed'}}))"]);
            c
        }));
        c.start_with("codex", true).unwrap();
        assert_eq!(settled(&c).await["result"]["data"]["agent"], "--probe");
        c.start_with("codex", false).unwrap();
        assert_eq!(settled(&c).await["result"]["data"]["agent"], "");
        c.start("codex").unwrap();
        assert_eq!(settled(&c).await["result"]["data"]["agent"], "");
        assert_eq!(c.start_with("nope", true), Err(CheckStart::BadRequest));
    }

    #[test]
    fn the_standard_check_names_the_agent_as_an_argument_and_nothing_else() {
        let mut c = (ModelsCheck::standard("python").launch)("codex");
        let args: Vec<String> = c.as_std_mut().get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(args, ["-m", "athena.agent", "models", "check", "--agent", "codex"]);
    }

    // ---- the refresh of the detected model lists ----

    fn routes(names: &[&str]) -> Vec<String> {
        names.iter().map(|n| n.to_string()).collect()
    }

    async fn refreshed(r: &Arc<ModelsRefresh>) -> Value {
        for _ in 0..400 {
            let s = r.status();
            if s["state"] != "running" {
                return s;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        r.status()
    }

    fn running_code(code: &'static str) -> Option<RefreshLauncher> {
        let py = python()?;
        Some(Arc::new(move || {
            let mut c = Command::new(py);
            c.args(["-c", code]);
            c
        }))
    }

    #[test]
    fn refresh_takes_one_to_twelve_different_known_routes() {
        assert_eq!((REFRESH_LIMIT, REFRESH_ROUTES_MAX), (Duration::from_secs(90), 12));
        let many = |n: usize| (0..n).map(|i| format!("custom:r{i}")).collect::<Vec<_>>();
        assert!(refresh_routes_ok(&routes(&["openai"])));
        assert!(refresh_routes_ok(&routes(&["openrouter", "nvidia", "openai", "codex", "claude-code", "gemini-cli", "custom:ollama"])));
        assert!(refresh_routes_ok(&many(12)));
        assert!(!refresh_routes_ok(&[]));
        assert!(!refresh_routes_ok(&many(13)));
        for bad in [&["openai", "openai"][..], &["openai", "codex", "openai"], &["all"], &["azure"], &["--help"], &["openai", ""], &["custom:openai"], &["openai --route codex"], &["OpenAI"]] {
            assert!(!refresh_routes_ok(&routes(bad)), "{bad:?}");
        }
    }

    #[test]
    fn refresh_launcher_gives_each_route_its_own_argument() {
        let refresh = ModelsRefresh::standard("python");
        let args = |list: Option<&[&str]>| -> Vec<String> { refresh.command_for(list.map(routes).as_deref()).as_std_mut().get_args().map(|a| a.to_string_lossy().into_owned()).collect() };
        assert_eq!(args(None), ["-m", "athena.agent", "models", "refresh"], "every route: none is named");
        assert_eq!(args(Some(&["openai"])), ["-m", "athena.agent", "models", "refresh", "--route", "openai"]);
        assert_eq!(args(Some(&["custom:ollama", "codex"])), ["-m", "athena.agent", "models", "refresh", "--route", "custom:ollama", "--route", "codex"]);
    }

    #[test]
    fn read_refresh_keeps_only_route_source_shown_and_error() {
        let long = "e".repeat(500);
        let out = format!(
            "noise\n{}\n\n",
            json!({"ok": true, "as_of": "SECRETVALUE", "data": {"extra": "SECRETVALUE", "routes": {
                "openai": {"source": "detected", "shown": 3, "total": 9, "error": null, "models": ["SECRETVALUE"]},
                "custom:ollama": {"source": "failed", "shown": "SECRETVALUE", "error": long, "key": "SECRETVALUE"},
                "SECRETVALUE": {"source": "detected", "shown": 1, "error": null},
                "codex": "SECRETVALUE",
            }}})
        );
        let read = read_refresh(out.as_bytes()).unwrap();
        assert!(!read.to_string().contains("SECRETVALUE"), "{read}");
        assert_eq!(read["ok"], true);
        let mut rows = read["data"]["routes"].as_array().unwrap().clone();
        rows.sort_by_key(|r| r["route"].as_str().unwrap().to_string());
        assert_eq!(rows, vec![
            json!({"route": "custom:ollama", "source": "failed", "shown": null, "error": "e".repeat(400)}),
            json!({"route": "openai", "source": "detected", "shown": 3, "error": null}),
        ]);
        let failed = json!({"ok": false, "error": "x".repeat(500), "hint": "h", "extra": "SECRETVALUE"}).to_string();
        assert_eq!(read_refresh(failed.as_bytes()).unwrap(), json!({"ok": false, "error": "x".repeat(400), "hint": "h"}));
        for bad in ["", "   \n", "not json", "[]", "{}", r#"{"ok":true}"#, r#"{"ok":true,"data":{}}"#, r#"{"ok":true,"data":{"routes":[]}}"#, r#"{"ok":"yes"}"#] {
            assert_eq!(read_refresh(bad.as_bytes()), Err("the refresh gave an answer this page cannot read".to_string()), "{bad:?}");
        }
    }

    #[tokio::test]
    async fn refresh_job_one_at_a_time_and_limit() {
        // the stand-in reports its own extra arguments as the error text of the one route
        let Some(launch) = running_code("import sys, json, time\ntime.sleep(0.4)\nprint(json.dumps({'ok': True, 'data': {'routes': {'openai': {'source': 'detected', 'shown': 2, 'total': 2, 'error': ' '.join(sys.argv[1:])}}}}))") else { return };
        let r = ModelsRefresh::new(launch);
        assert_eq!(r.status(), json!({"state": "idle", "routes": null, "result": null}));
        assert_eq!(r.start(Some(routes(&[]))), Err(RefreshStart::BadRequest));
        assert_eq!(r.start(Some(routes(&["nope"]))), Err(RefreshStart::BadRequest));
        assert_eq!(r.status()["state"], "idle", "a refused start starts nothing");
        r.start(Some(routes(&["openai", "codex"]))).unwrap();
        let running = r.status();
        assert_eq!((running["state"].as_str(), running["routes"].clone(), running["result"].clone()), (Some("running"), json!(["openai", "codex"]), Value::Null));
        assert!(running["seconds"].is_u64());
        assert_eq!(r.start(None), Err(RefreshStart::Busy(json!(["openai", "codex"]))));
        assert_eq!(r.start(Some(routes(&["nvidia"]))), Err(RefreshStart::Busy(json!(["openai", "codex"]))));
        let done = refreshed(&r).await;
        assert_eq!(done, json!({"state": "done", "routes": ["openai", "codex"], "result": {"ok": true, "data": {"routes": [{"route": "openai", "source": "detected", "shown": 2, "error": "--route openai --route codex"}]}}}));
        r.start(None).unwrap(); // the job is free again
        let done = refreshed(&r).await;
        assert_eq!((done["routes"].as_str(), done["result"]["data"]["routes"][0]["error"].as_str()), (Some("all"), Some("")));

        let Some(launch) = running_code("import time\ntime.sleep(30)") else { return };
        let r = ModelsRefresh::with_limit(launch, Duration::from_millis(300));
        r.start(None).unwrap();
        assert_eq!(refreshed(&r).await, json!({"state": "failed", "routes": "all", "result": {"ok": false, "error": "the refresh took too long and was stopped"}}));
    }

    #[tokio::test]
    async fn a_refresh_that_cannot_start_or_be_read_fails_with_a_fixed_text() {
        let r = ModelsRefresh::new(Arc::new(|| Command::new("no-such-program-xyz")));
        r.start(None).unwrap();
        assert_eq!(refreshed(&r).await["result"], json!({"ok": false, "error": "the refresh could not be started"}));
        let Some(launch) = running_code("print('Traceback SECRETVALUE')") else { return };
        let r = ModelsRefresh::new(launch);
        r.start(None).unwrap();
        assert_eq!(refreshed(&r).await["result"], json!({"ok": false, "error": "the refresh gave an answer this page cannot read"}));
    }
}
