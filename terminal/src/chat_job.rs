//! The chat's turns: one message, or one click on a card, is one run of `python -m athena.chat.job`. The page starts a turn and polls it; one turn runs at a time.
//!
//! The request goes to the program on its standard input and the input is then closed: a message is never on a command line, where other programs can read it. The program answers in JSON
//! lines (`step` events, then one `done` or `failed`); each line is read with a size limit, checked against the shape this server knows and copied field by field, so nothing the program
//! adds is passed on. Its error output is discarded. A turn that passes its limit is ended (the program, and with it, on Windows, the agent's job object) before the next turn may start.
use std::process::Stdio;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::Command;

/// The longest a turn may take: eight model calls, and the tools between them.
pub const TURN_LIMIT: Duration = Duration::from_secs(900);
/// The longest line read from the program, newline apart.
const MAX_LINE: usize = 64 * 1024;
/// How long a program that has given its answer has to end by itself.
const GRACE: Duration = Duration::from_secs(5);
const MAX_MESSAGE: usize = 4000;
const MAX_ERROR: usize = 240;
const MAX_REPLY: usize = 20_000;
const MAX_LINES: usize = 20;
const MAX_CARD_TEXT: usize = 600;
pub const UNREADABLE: &str = "the chat gave an answer this page cannot read";
pub const NO_ANSWER: &str = "the chat ended without an answer";
pub const TOO_LONG: &str = "the chat took too long and was stopped";
pub const NOT_STARTED: &str = "the chat could not be started";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ChatRequest {
    Message(String),
    Confirm { action: String, run: bool },
}

/// 1 to 4000 characters once trimmed, and no NUL.
pub fn message_ok(text: &str) -> bool {
    (1..=MAX_MESSAGE).contains(&text.trim().chars().count()) && !text.contains('\0')
}

/// A card's id: 16 lowercase hexadecimal characters.
pub fn action_ok(id: &str) -> bool {
    id.len() == 16 && id.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl ChatRequest {
    fn valid(&self) -> bool {
        match self {
            ChatRequest::Message(text) => message_ok(text),
            ChatRequest::Confirm { action, .. } => action_ok(action),
        }
    }

    /// What the program reads on its standard input.
    fn wire(&self) -> Vec<u8> {
        match self {
            ChatRequest::Message(text) => json!({"kind": "message", "text": text}),
            ChatRequest::Confirm { action, run } => json!({"kind": "confirm", "action": action, "decision": if *run { "run" } else { "dismiss" }}),
        }
        .to_string()
        .into_bytes()
    }
}

/// How the program is started: the same command each time, with no request in it. Replaced in tests.
pub type Launcher = Arc<dyn Fn() -> Command + Send + Sync>;

#[derive(Debug, PartialEq, Eq)]
pub enum StartError {
    BadRequest,
    /// A turn is running: its job.
    Busy(u64),
    /// The history is being cleared: a turn started now could lose its first line.
    Clearing,
}

/// A clear of the history is under way. Dropping it ends the hold; `cleared` also forgets the last turn's reply, card and error (the job id keeps counting).
pub struct ClearHold {
    jobs: Arc<ChatJobs>,
}

impl ClearHold {
    pub fn cleared(self) {
        let mut t = self.jobs.state.lock().unwrap();
        *t = Turn { id: t.id, clearing: true, phase: Phase::Idle, since: Instant::now(), seconds: 0, step: Value::Null, reply: Value::Null, card: Value::Null, disclaimer: false, steps: 0, route: "model", model: Value::Null, error: None };
    }
}

impl Drop for ClearHold {
    fn drop(&mut self) {
        self.jobs.state.lock().unwrap().clearing = false;
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Idle,
    Running,
    Done,
    Failed,
}

struct Turn {
    id: u64,
    /// A clear of the history is under way: no turn starts.
    clearing: bool,
    phase: Phase,
    since: Instant,
    seconds: u64,
    step: Value,
    reply: Value,
    card: Value,
    disclaimer: bool,
    steps: u64,
    /// `"model"` or `"fast"`: how the last answer was made.
    route: &'static str,
    /// The model badge of the last answer, or Null.
    model: Value,
    error: Option<String>,
}

/// What a finished program said.
struct Answer {
    reply: Value,
    card: Value,
    disclaimer: bool,
    steps: u64,
    route: &'static str,
    model: Value,
}

pub struct ChatJobs {
    state: Mutex<Turn>,
    launch: Launcher,
    limit: Duration,
}

impl ChatJobs {
    pub fn new(launch: Launcher) -> Arc<Self> {
        Self::with_limit(launch, TURN_LIMIT)
    }

    /// As `new`, with another limit (the tests' short one).
    pub fn with_limit(launch: Launcher, limit: Duration) -> Arc<Self> {
        let idle = Turn { id: 0, clearing: false, phase: Phase::Idle, since: Instant::now(), seconds: 0, step: Value::Null, reply: Value::Null, card: Value::Null, disclaimer: false, steps: 0, route: "model", model: Value::Null, error: None };
        Arc::new(ChatJobs { state: Mutex::new(idle), launch, limit })
    }

    pub fn standard(python: &str) -> Arc<Self> {
        let python = python.to_string();
        Self::new(Arc::new(move || {
            let mut cmd = Command::new(&python);
            cmd.args(["-m", "athena.chat.job"]);
            cmd
        }))
    }

    pub fn is_running(&self) -> Option<u64> {
        let t = self.state.lock().unwrap();
        (t.phase == Phase::Running).then_some(t.id)
    }

    /// Hold the chat for a clear of the history: `Err(job)` while a turn runs (or another clear does, with the last job), else a hold under which `start` is refused. `ClearHold::cleared` then forgets the last turn.
    pub fn begin_clear(self: &Arc<Self>) -> Result<ClearHold, u64> {
        let mut t = self.state.lock().unwrap();
        if t.phase == Phase::Running || t.clearing {
            return Err(t.id);
        }
        t.clearing = true;
        Ok(ClearHold { jobs: self.clone() })
    }

    /// The running turn, or the last one.
    pub fn status(&self) -> Value {
        let t = self.state.lock().unwrap();
        let (state, seconds) = match t.phase {
            Phase::Idle => ("idle", 0),
            Phase::Running => ("running", t.since.elapsed().as_secs()),
            Phase::Done => ("done", t.seconds),
            Phase::Failed => ("failed", t.seconds),
        };
        json!({"id": t.id, "state": state, "seconds": seconds, "step": t.step, "reply": t.reply, "card": t.card, "disclaimer": t.disclaimer, "steps": t.steps, "route": t.route, "model": t.model, "error": t.error})
    }

    /// Start a turn unless one is running.
    pub fn start(self: &Arc<Self>, request: ChatRequest) -> Result<u64, StartError> {
        if !request.valid() {
            return Err(StartError::BadRequest);
        }
        let id = {
            let mut t = self.state.lock().unwrap();
            if t.phase == Phase::Running {
                return Err(StartError::Busy(t.id));
            }
            if t.clearing {
                return Err(StartError::Clearing);
            }
            let id = t.id + 1;
            *t = Turn { id, clearing: false, phase: Phase::Running, since: Instant::now(), seconds: 0, step: Value::Null, reply: Value::Null, card: Value::Null, disclaimer: false, steps: 0, route: "model", model: Value::Null, error: None };
            id
        };
        let me = self.clone();
        tokio::spawn(async move { me.run(id, request).await });
        Ok(id)
    }

    async fn run(self: Arc<Self>, id: u64, request: ChatRequest) {
        let mut cmd = (self.launch)();
        cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).kill_on_drop(true);
        let spawned = { crate::process::background(cmd.as_std_mut()); cmd.spawn() };
        let outcome = match spawned {
            Err(_) => Err(NOT_STARTED.to_string()),
            Ok(mut child) => {
                let outcome = match (child.stdin.take(), child.stdout.take()) {
                    (Some(stdin), Some(stdout)) => match tokio::time::timeout(self.limit, self.converse(id, request.wire(), stdin, stdout)).await {
                        Err(_) => Err(TOO_LONG.to_string()),
                        Ok(result) => result,
                    },
                    _ => Err(NOT_STARTED.to_string()),
                };
                // the program ends by itself after its answer; otherwise (a limit, a bad line, a silent program that still runs) it is ended, and waited for, before this turn counts as over
                match outcome {
                    Ok(_) if tokio::time::timeout(GRACE, child.wait()).await.is_ok() => {}
                    _ => {
                        let _ = child.kill().await;
                    }
                }
                outcome
            }
        };
        let mut t = self.state.lock().unwrap();
        if t.id != id {
            return;
        }
        t.seconds = t.since.elapsed().as_secs();
        match outcome {
            Ok(Ok(answer)) => {
                (t.phase, t.reply, t.card, t.disclaimer, t.steps) = (Phase::Done, answer.reply, answer.card, answer.disclaimer, answer.steps);
                (t.route, t.model) = (answer.route, answer.model);
            }
            Ok(Err(text)) | Err(text) => (t.phase, t.error) = (Phase::Failed, Some(text)),
        }
    }

    /// Send the request, then read lines until the program's one final line. `Ok(Ok(answer))` is `done`; `Ok(Err(text))` is the program's own `failed`; `Err(text)` is a program that could not be read.
    async fn converse(&self, id: u64, request: Vec<u8>, mut stdin: tokio::process::ChildStdin, stdout: tokio::process::ChildStdout) -> Result<Result<Answer, String>, String> {
        let _ = stdin.write_all(&request).await; // a program that has already ended shows in what it printed
        let _ = stdin.shutdown().await;
        drop(stdin);
        let mut reader = BufReader::new(stdout);
        loop {
            let mut line = Vec::new();
            let n = (&mut reader).take(MAX_LINE as u64 + 1).read_until(b'\n', &mut line).await.map_err(|_| UNREADABLE.to_string())?;
            if n == 0 {
                return Err(NO_ANSWER.to_string());
            }
            if !line.ends_with(b"\n") && line.len() > MAX_LINE {
                return Err(UNREADABLE.to_string());
            }
            let trimmed = line.trim_ascii();
            if trimmed.is_empty() {
                continue;
            }
            let value: Value = serde_json::from_slice(trimmed).map_err(|_| UNREADABLE.to_string())?;
            match value["event"].as_str() {
                Some("step") => {
                    let step = read_step(&value).ok_or_else(|| UNREADABLE.to_string())?;
                    let mut t = self.state.lock().unwrap();
                    if t.id == id {
                        t.step = step;
                    }
                }
                Some("done") => return read_done(&value).map(Ok).ok_or_else(|| UNREADABLE.to_string()),
                Some("failed") => {
                    let error = value["error"].as_str().ok_or_else(|| UNREADABLE.to_string())?;
                    return Ok(Err(error.chars().take(MAX_ERROR).collect()));
                }
                _ => return Err(UNREADABLE.to_string()),
            }
        }
    }
}

fn short(value: &Value, most: usize) -> Option<String> {
    value.as_str().map(|s| s.chars().take(most).collect())
}

fn read_step(v: &Value) -> Option<Value> {
    let tool = match &v["tool"] {
        Value::Null => Value::Null,
        t => json!(short(t, 60)?),
    };
    Some(json!({"n": v["n"].as_u64()?, "tool": tool, "say": short(&v["say"], 200).unwrap_or_default()}))
}

fn read_done(v: &Value) -> Option<Answer> {
    let reply = match &v["reply"] {
        Value::Null => Value::Null,
        r => json!(short(r, MAX_REPLY)?),
    };
    let card = match &v["card"] {
        Value::Null => Value::Null,
        c => {
            // a card with more lines than the page shows is cut, not refused: the click is still the user's to make
            let lines = c["lines"].as_array()?.iter().take(MAX_LINES).map(|l| short(l, MAX_CARD_TEXT)).collect::<Option<Vec<_>>>()?;
            json!({"id": short(&c["id"], 64)?, "kind": short(&c["kind"], 32)?, "title": short(&c["title"], MAX_CARD_TEXT)?, "lines": lines})
        }
    };
    let route = if v["route"].as_str() == Some("fast") { "fast" } else { "model" };
    Some(Answer { reply, card, disclaimer: v["disclaimer"].as_bool()?, steps: v["steps"].as_u64()?, route, model: read_model(&v["model"]) })
}

/// The model badge, copied field by field and cut to its lengths; any other shape (a missing field, a route that is not known, a non-object) is Null, and the answer is still accepted.
fn read_model(v: &Value) -> Value {
    let read = || -> Option<Value> {
        let route = match v["route"].as_str()? {
            r @ ("api" | "agent" | "unknown") => r,
            _ => return None,
        };
        Some(json!({"source": short(&v["source"], 120)?, "provider": short(&v["provider"], 40)?, "model": short(&v["model"], 100)?, "family": short(&v["family"], 32)?, "family_name": short(&v["family_name"], 40)?, "line": short(&v["line"], 40)?, "route": route}))
    };
    read().unwrap_or(Value::Null)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn python() -> Option<&'static str> {
        ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists())
    }

    /// A launcher that runs a Python program.
    pub fn running(code: &str) -> Option<Launcher> {
        let py = python()?;
        let code = code.to_string();
        Some(Arc::new(move || {
            let mut c = Command::new(py);
            c.args(["-c", &code]);
            c
        }))
    }

    async fn settled(j: &Arc<ChatJobs>) -> Value {
        for _ in 0..1200 {
            let s = j.status();
            if s["state"] != "running" {
                return s;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        j.status()
    }

    fn message(text: &str) -> ChatRequest {
        ChatRequest::Message(text.into())
    }

    const ANSWER: &str = r#"
import json, sys
sys.stdin.read()
print(json.dumps({"event": "step", "n": 1, "tool": "status", "say": "looking"}), flush=True)
print(json.dumps({"event": "step", "n": 2, "tool": None, "say": ""}), flush=True)
print(json.dumps({"event": "done", "reply": "All is well.", "card": None, "disclaimer": True, "steps": 2}), flush=True)
"#;

    #[test]
    fn a_message_is_one_to_four_thousand_characters_without_nul_and_an_action_is_sixteen_hex() {
        assert!(message_ok("hi") && message_ok("  x  ") && message_ok(&"\u{20b9}".repeat(4000)));
        for bad in ["", "   \n", "a\0b", &"x".repeat(4001)] {
            assert!(!message_ok(bad), "{bad:?}");
        }
        assert!(action_ok("0123456789abcdef"));
        for bad in ["", "0123456789ABCDEF", "0123456789abcde", "0123456789abcdef0", "0123456789abcdeg", "../../etc/passwd!!"] {
            assert!(!action_ok(bad), "{bad}");
        }
    }

    #[tokio::test]
    async fn chat_job_reports_steps_then_the_reply() {
        let Some(launch) = running(ANSWER) else { return };
        let j = ChatJobs::new(launch);
        assert_eq!(j.status()["state"], "idle");
        let id = j.start(message("how are things?")).unwrap();
        assert_eq!(id, 1);
        let s = settled(&j).await;
        assert_eq!((s["id"].as_u64(), s["state"].as_str(), s["reply"].as_str()), (Some(1), Some("done"), Some("All is well.")));
        assert_eq!((s["disclaimer"].clone(), s["steps"].clone(), s["card"].clone(), s["error"].clone()), (json!(true), json!(2), Value::Null, Value::Null));
        assert_eq!(s["step"], json!({"n": 2, "tool": null, "say": ""}), "the last step the program reported");
        assert_eq!(j.start(message("again")).unwrap(), 2, "the next turn has the next job");
    }

    #[tokio::test]
    async fn a_card_is_copied_field_by_field_and_nothing_the_program_adds_is_passed_on() {
        let Some(launch) = running(
            r#"
import json, sys
sys.stdin.read()
card = {"id": "0123456789abcdef", "kind": "tool", "title": "Run a backtest?", "lines": ["a", "b"], "tool": "backtest", "secret": "SECRETTOKEN"}
print(json.dumps({"event": "done", "reply": None, "card": card, "disclaimer": False, "steps": 1, "token": "SECRETTOKEN"}), flush=True)
"#,
        ) else { return };
        let j = ChatJobs::new(launch);
        j.start(message("backtest")).unwrap();
        let s = settled(&j).await;
        assert_eq!(s["card"], json!({"id": "0123456789abcdef", "kind": "tool", "title": "Run a backtest?", "lines": ["a", "b"]}));
        assert!(!s.to_string().contains("SECRET"), "{s}");
    }

    #[tokio::test]
    async fn a_done_line_carries_the_route_and_only_the_known_model_fields() {
        let Some(launch) = running(
            r#"
import json, sys
sys.stdin.read()
model = {"source": "nvidia", "provider": "nvidia", "model": "llama-3", "family": "meta", "family_name": "Meta Llama", "line": "Llama 3", "route": "api", "key": "SECRETKEY"}
print(json.dumps({"event": "done", "reply": "hi", "card": None, "disclaimer": False, "steps": 1, "route": "fast", "model": model}), flush=True)
"#,
        ) else { return };
        let j = ChatJobs::new(launch);
        j.start(message("hi")).unwrap();
        let s = settled(&j).await;
        assert_eq!(s["state"], "done");
        assert_eq!(s["route"], "fast");
        assert_eq!(s["model"], json!({"source": "nvidia", "provider": "nvidia", "model": "llama-3", "family": "meta", "family_name": "Meta Llama", "line": "Llama 3", "route": "api"}));
        assert!(!s.to_string().contains("SECRETKEY"), "{s}");
    }

    #[tokio::test]
    async fn a_model_badge_of_the_wrong_shape_becomes_null() {
        let Some(launch) = running("import json, sys\nsys.stdin.read()\nprint(json.dumps({'event': 'done', 'reply': 'kept', 'card': None, 'disclaimer': False, 'steps': 1, 'route': 'weird', 'model': 5}))") else { return };
        let j = ChatJobs::new(launch);
        j.start(message("hi")).unwrap();
        let s = settled(&j).await;
        assert_eq!((s["state"].as_str(), s["reply"].as_str(), s["route"].as_str()), (Some("done"), Some("kept"), Some("model")), "the reply is kept and an unknown route is the model's");
        assert_eq!(s["model"], Value::Null);
    }

    #[test]
    fn a_model_badge_is_cut_to_its_lengths_and_an_unknown_route_or_missing_field_is_refused() {
        let mut badge = json!({"source": "s".repeat(500), "provider": "p".repeat(500), "model": "m".repeat(500), "family": "f".repeat(500), "family_name": "n".repeat(500), "line": "l".repeat(500), "route": "agent"});
        let done = |model: Value| json!({"event": "done", "reply": null, "card": null, "disclaimer": false, "steps": 0, "model": model});
        let m = read_done(&done(badge.clone())).unwrap().model;
        let lens: Vec<usize> = ["source", "provider", "model", "family", "family_name", "line"].iter().map(|k| m[*k].as_str().unwrap().len()).collect();
        assert_eq!(lens, [120, 40, 100, 32, 40, 40]);
        badge["route"] = json!("elsewhere");
        assert_eq!(read_done(&done(badge.clone())).unwrap().model, Value::Null);
        badge["route"] = json!("unknown");
        badge.as_object_mut().unwrap().remove("line");
        assert_eq!(read_done(&done(badge)).unwrap().model, Value::Null);
        assert_eq!(read_done(&json!({"event": "done", "reply": null, "card": null, "disclaimer": false, "steps": 0})).unwrap().route, "model", "a done line without a route is the model's");
    }

    #[tokio::test]
    async fn the_message_goes_on_stdin_never_on_the_command_line() {
        // the launcher takes no request: there is nothing to put on a command line
        let standard = ChatJobs::standard("python");
        let _ = standard; // built; its command is the fixed one below
        let launch: Launcher = {
            let py = python();
            Arc::new(move || {
                let mut c = Command::new(py.unwrap_or("no-such-program-xyz"));
                c.args(["-c", "import json, sys\nsys.stdout.write(json.dumps({'event': 'done', 'reply': sys.stdin.read(), 'card': None, 'disclaimer': False, 'steps': 0}) + '\\n')"]);
                c
            })
        };
        if python().is_none() {
            return;
        }
        let j = ChatJobs::new(launch);
        j.start(message("TOPSECRETTEXT with \"quotes\"")).unwrap();
        let s = settled(&j).await;
        let echoed: Value = serde_json::from_str(s["reply"].as_str().unwrap()).unwrap();
        assert_eq!(echoed, json!({"kind": "message", "text": "TOPSECRETTEXT with \"quotes\""}));
        j.start(ChatRequest::Confirm { action: "0123456789abcdef".into(), run: false }).unwrap();
        let s = settled(&j).await;
        let echoed: Value = serde_json::from_str(s["reply"].as_str().unwrap()).unwrap();
        assert_eq!(echoed, json!({"kind": "confirm", "action": "0123456789abcdef", "decision": "dismiss"}));
        // the standard command is fixed
        let mut c = (Arc::try_unwrap(ChatJobs::standard("python")).ok().unwrap().launch)();
        let args: Vec<String> = c.as_std_mut().get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(args, ["-m", "athena.chat.job"]);
    }

    #[tokio::test]
    async fn a_second_start_while_a_turn_runs_is_busy_with_the_running_job() {
        let Some(launch) = running("import sys, time\nsys.stdin.read()\ntime.sleep(30)") else { return };
        let j = ChatJobs::new(launch);
        let id = j.start(message("one")).unwrap();
        assert_eq!(j.start(message("two")), Err(StartError::Busy(id)));
        assert_eq!(j.is_running(), Some(id));
        assert_eq!(j.status()["state"], "running");
    }

    #[tokio::test]
    async fn a_card_with_more_than_twenty_lines_is_cut_to_twenty_and_not_refused() {
        let Some(launch) = running("import json, sys\nsys.stdin.read()\nprint(json.dumps({'event': 'done', 'reply': None, 'card': {'id': '0123456789abcdef', 'kind': 'tool', 'title': 't', 'lines': [str(n) for n in range(25)]}, 'disclaimer': False, 'steps': 1}))") else { return };
        let j = ChatJobs::new(launch);
        j.start(message("go")).unwrap();
        let s = settled(&j).await;
        assert_eq!(s["state"], "done");
        let lines = s["card"]["lines"].as_array().unwrap();
        assert_eq!((lines.len(), lines[0].as_str(), lines[19].as_str()), (20, Some("0"), Some("19")));
    }

    #[tokio::test]
    async fn a_clear_holds_the_chat_and_forgets_the_last_turn_but_not_its_number() {
        let Some(launch) = running(ANSWER_NOW) else { return };
        let j = ChatJobs::new(launch);
        j.start(message("one")).unwrap();
        assert_eq!(settled(&j).await["state"], "done");
        let hold = j.begin_clear().unwrap();
        assert_eq!(j.start(message("two")), Err(StartError::Clearing));
        assert!(j.begin_clear().is_err(), "one clear at a time");
        assert_eq!(j.status()["state"], "done", "nothing is forgotten before the clear worked");
        hold.cleared();
        let s = j.status();
        assert_eq!((s["state"].as_str(), s["id"].as_u64(), s["reply"].clone(), s["card"].clone(), s["error"].clone()), (Some("idle"), Some(1), Value::Null, Value::Null, Value::Null));
        assert_eq!(j.start(message("two")).unwrap(), 2, "the next job is numbered on from the last");
    }

    #[tokio::test]
    async fn a_clear_that_failed_ends_the_hold_and_keeps_the_last_turn() {
        let Some(launch) = running(ANSWER_NOW) else { return };
        let j = ChatJobs::new(launch);
        j.start(message("one")).unwrap();
        assert_eq!(settled(&j).await["state"], "done");
        drop(j.begin_clear().unwrap());
        assert_eq!(j.status()["reply"], "now");
        assert_eq!(j.start(message("two")).unwrap(), 2);
    }

    #[tokio::test]
    async fn a_clear_is_refused_while_a_turn_runs() {
        let Some(launch) = running("import sys, time\nsys.stdin.read()\ntime.sleep(30)") else { return };
        let j = ChatJobs::new(launch);
        let id = j.start(message("one")).unwrap();
        assert_eq!(j.begin_clear().err(), Some(id));
    }

    const ANSWER_NOW: &str = "import json, sys\nsys.stdin.read()\nprint(json.dumps({'event': 'done', 'reply': 'now', 'card': None, 'disclaimer': False, 'steps': 1}))";

    #[tokio::test]
    async fn a_bad_request_starts_nothing() {
        let j = ChatJobs::new(Arc::new(|| Command::new("no-such-program-xyz")));
        assert_eq!(j.start(message("  ")), Err(StartError::BadRequest));
        assert_eq!(j.start(ChatRequest::Confirm { action: "../x".into(), run: true }), Err(StartError::BadRequest));
        assert_eq!(j.status()["state"], "idle");
    }

    #[tokio::test]
    async fn a_turn_past_its_limit_is_stopped_and_failed() {
        let Some(py) = python() else { return };
        let dir = std::env::temp_dir().join(format!("athena-chat-limit-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let beat = dir.join("beat.txt");
        let code = format!("import sys, time\nsys.stdin.read()\nwhile True:\n    open({:?}, 'a').write('x')\n    time.sleep(0.05)", beat.to_string_lossy());
        let launch: Launcher = Arc::new(move || {
            let mut c = Command::new(py);
            c.args(["-c", &code]);
            c
        });
        let j = ChatJobs::with_limit(launch, Duration::from_secs(3)); // wide: a busy machine may take a second to start Python, and the beat must show it started;
        j.start(message("hang")).unwrap();
        let s = settled(&j).await;
        assert_eq!((s["state"].as_str(), s["error"].as_str()), (Some("failed"), Some(TOO_LONG)));
        let size = std::fs::metadata(&beat).map(|m| m.len()).unwrap_or(0);
        assert!(size > 0, "the program had started");
        tokio::time::sleep(Duration::from_millis(1000)).await;
        assert_eq!(std::fs::metadata(&beat).unwrap().len(), size, "the program was ended before the turn counted as over");
        assert!(j.start(message("next")).is_ok(), "the next turn may start");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn an_unreadable_line_fails_the_turn_with_a_fixed_text() {
        let cases = [
            ("print('Traceback with SECRETKEY')", UNREADABLE),
            ("print('{\"event\": \"mystery\"}')", UNREADABLE),
            ("print('{\"event\": \"step\", \"n\": \"one\"}')", UNREADABLE),
            ("print('{\"event\": \"done\", \"reply\": 5, \"card\": None, \"disclaimer\": False, \"steps\": 1}'.replace('None', 'null').replace('False', 'false'))", UNREADABLE),
            ("print('{\"event\": \"done\", \"reply\": \"a\"}')", UNREADABLE),
            ("print('{\"event\": \"done\", \"reply\": \"' + 'x' * 70000 + '\", \"card\": null, \"disclaimer\": false, \"steps\": 1}')", UNREADABLE),
            ("import sys\nsys.stdout.write('x' * 70000)", UNREADABLE),
            ("pass", NO_ANSWER),
        ];
        for (code, expected) in cases {
            let Some(launch) = running(&format!("import sys\nsys.stdin.read()\n{code}")) else { return };
            let j = ChatJobs::new(launch);
            j.start(message("hello")).unwrap();
            let s = settled(&j).await;
            assert_eq!((s["state"].as_str(), s["error"].as_str()), (Some("failed"), Some(expected)), "{code}");
            assert!(!s.to_string().contains("SECRETKEY"), "{s}");
        }
    }

    #[tokio::test]
    async fn the_programs_own_failure_is_shown_short_and_a_program_that_cannot_start_is_a_failure() {
        let Some(launch) = running(&format!("import json, sys\nsys.stdin.read()\nprint(json.dumps({{'event': 'failed', 'error': {:?}}}))", "e".repeat(500))) else { return };
        let j = ChatJobs::new(launch);
        j.start(message("hello")).unwrap();
        assert_eq!(settled(&j).await["error"].as_str().unwrap().len(), MAX_ERROR);
        let j = ChatJobs::new(Arc::new(|| Command::new("no-such-program-xyz")));
        j.start(message("hello")).unwrap();
        assert_eq!(settled(&j).await["error"], NOT_STARTED);
    }
}
