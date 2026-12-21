//! The live analysis: the project's own Python dashboard service, kept running as one worker process (`athena.dashboard.worker`).
//! It is started when the terminal starts (building the service takes about 15 seconds), or on the first request if that failed, and then answers one request at a time over
//! JSON lines.
//!
//! Since T6 the requests go through a bounded queue (`bounded.rs`): one worker (the conservative count the terminal always had), four places for waiting requests, and one deadline per request
//! that covers its wait in the queue, the worker's start and the answer (300 s in all, 180 s of it at most for a start). A request past the queue's capacity is refused at once (`Busy`); a request whose
//! deadline passes ends with `TimedOut(job)`; a worker that did not answer, or whose request was cancelled, is ended (terminate, wait, kill, wait) and released only when its exit is confirmed. A worker that
//! cannot be confirmed gone is held (`Held` for new requests) until its exit is confirmed later or a person resolves it (`/api/work`).
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use chrono::NaiveDate;
use serde_json::{json, Value};

use crate::bounded::{Limits, Outcome, Pool, PoolView, ProcessLauncher, Refusal};

const MAX_QUERY: usize = 60;
const MAX_ERROR: usize = 240;

#[derive(Debug, PartialEq, Eq)]
pub enum AnalyseError {
    /// The query is empty, too long or has characters no instrument name has.
    BadQuery,
    /// The worker could not start, died, or did not answer.
    Unavailable,
    /// The worker answered with a failure; the text is the project's own message.
    Failed(String),
    /// The queue is full: refused at once, nothing was queued (T6).
    Busy,
    /// The job's deadline (queue wait plus execution) passed; the number is the job's ID (T6).
    TimedOut(u64),
    /// A worker that could not be confirmed gone is held, and no new job may take it until it is resolved (T6).
    Held,
    /// The request failed and its worker could not be confirmed gone (the number is the job's ID): whatever it was doing may still be going.
    Unconfirmed(u64),
    /// The service is shutting down.
    Closed,
    /// Every symbol of a backtest failed: each one with its own reason (the reasons are kept apart so a limit on one cannot hide another). Answered as 422.
    BacktestFailed(Vec<(String, String)>),
    /// A request the terminal itself refuses before the worker hears of it; the text says what to change and is answered as 400 `{"error": ...}`.
    BadRequest(&'static str),
}

/// The most a strategy tree may weigh as JSON (the strategy model's own limits keep a valid one far below this).
pub const MAX_STRATEGY_BYTES: usize = 20_000;

/// The most symbols one backtest takes (the worker's `MAX_SYMBOLS`).
pub const MAX_BACKTEST_SYMBOLS: usize = 10;
/// How much sooner than the job's deadline the worker stops starting symbols.
const WORKER_MARGIN: Duration = Duration::from_secs(60);

/// The route's JSON body as it arrives: nothing is checked yet.
#[derive(serde::Deserialize, Debug, Default)]
pub struct BacktestBody {
    /// One symbol (the earlier form of the request).
    #[serde(default)]
    pub symbol: Option<String>,
    /// One to ten symbols.
    #[serde(default)]
    pub symbols: Option<Vec<String>>,
    #[serde(default)]
    pub from: Option<String>,
    #[serde(default)]
    pub to: Option<String>,
    #[serde(default)]
    pub rule: Option<String>,
    #[serde(default)]
    pub preset: Option<String>,
    /// The user's own strategy as a tree; absent for the built-in rules.
    #[serde(default)]
    pub strategy: Option<Value>,
    /// The name of a saved strategy.
    #[serde(default)]
    pub saved: Option<String>,
}

/// A backtest request that passed `backtest_request`.
#[derive(Debug, PartialEq, Clone)]
pub struct BacktestRequest {
    pub symbols: Vec<String>,
    pub from: Option<NaiveDate>,
    pub to: Option<NaiveDate>,
    pub rule: Option<String>,
    pub preset: Option<String>,
    pub strategy: Option<Value>,
    pub saved: Option<String>,
}

/// A ticker as the engine writes it: upper case letters and digits with `&`, `.` and `-`, at most 20 characters.
fn ticker_ok(symbol: &str) -> bool {
    let mut chars = symbol.chars();
    chars.next().is_some_and(|c| c.is_ascii_digit() || c.is_ascii_uppercase())
        && symbol.chars().count() <= 20
        && chars.all(|c| c.is_ascii_digit() || c.is_ascii_uppercase() || "&.-".contains(c))
}

/// A preset's or a saved strategy's name: 1 to 60 letters, digits, spaces, `_` and `-`.
fn name_ok(name: &str) -> bool {
    !name.trim().is_empty() && name.chars().count() <= 60 && name.chars().all(|c| c.is_alphanumeric() || " _-".contains(c))
}

/// Put the tree of the saved strategy a request names into the request, from the terminal's own saved-strategies document (`document`, None when none
/// is kept), so that the worker never reads a file of its own: a terminal started with another lists folder (a test copy, the end-to-end run) uses that one.
/// A strategy given as a tree beside it stays; the two run together.
pub fn resolve_saved(mut request: BacktestRequest, document: Option<&str>) -> Result<BacktestRequest, AnalyseError> {
    let Some(name) = request.saved.take() else { return Ok(request) };
    let doc: Value = match document {
        None => return Err(AnalyseError::BadRequest("no saved strategy has that name; save one in the strategy builder first")),
        Some(text) => serde_json::from_str(text).map_err(|_| AnalyseError::BadRequest("the saved strategies could not be read"))?,
    };
    let wanted = name.trim().to_lowercase();
    let Some(entry) = doc["strategies"].as_array().into_iter().flatten().find(|e| e["name"].as_str().is_some_and(|n| n.trim().to_lowercase() == wanted)) else {
        return Err(AnalyseError::BadRequest("no saved strategy has that name"));
    };
    let tree = match &entry["tree"] {
        tree if tree.is_object() && tree.to_string().len() <= MAX_STRATEGY_BYTES => tree.clone(),
        _ => return Err(AnalyseError::BadRequest("that saved strategy has no strategy tree: open it in the strategy builder and save it once, then it can run")),
    };
    request.strategy = Some(match request.strategy.take() {
        None => tree,
        Some(own) => Value::Array(vec![own, tree]),
    });
    Ok(request)
}

/// The earliest date a backtest may name, and how far ahead of today (in India) the latest may be: the worker's own bounds.
const EARLIEST_DAY: (i32, u32, u32) = (1990, 1, 1);
const DAYS_AHEAD: i64 = 366;

fn day(text: &str, bad: &'static str) -> Result<NaiveDate, AnalyseError> {
    if text.len() != 10 {
        return Err(AnalyseError::BadRequest(bad));
    }
    let parsed = NaiveDate::parse_from_str(text, "%Y-%m-%d").map_err(|_| AnalyseError::BadRequest(bad))?;
    let today = (chrono::Utc::now() + chrono::Duration::minutes(330)).date_naive();
    if parsed < NaiveDate::from_ymd_opt(EARLIEST_DAY.0, EARLIEST_DAY.1, EARLIEST_DAY.2).unwrap() || parsed > today + chrono::Duration::days(DAYS_AHEAD) {
        return Err(AnalyseError::BadRequest("a date must lie between 1990-01-01 and a year from today"));
    }
    Ok(parsed)
}

/// A blank option is an option that was not given.
fn given(value: Option<String>) -> Option<String> {
    value.map(|t| t.trim().to_string()).filter(|t| !t.is_empty())
}

/// Check the body before the worker hears of it. The worker checks everything again, so this guards the queue and the wire: the shapes, the sizes and the dates.
pub fn backtest_request(body: BacktestBody) -> Result<BacktestRequest, AnalyseError> {
    let listed = match (given(body.symbol), body.symbols) {
        (Some(_), Some(_)) => return Err(AnalyseError::BadRequest("give symbol or symbols, not both")),
        (Some(one), None) => vec![one],
        (None, Some(many)) => many,
        (None, None) => return Err(AnalyseError::BadRequest("give at least one symbol, for example SBIN")),
    };
    if listed.is_empty() {
        return Err(AnalyseError::BadRequest("give at least one symbol, for example SBIN"));
    }
    if listed.len() > MAX_BACKTEST_SYMBOLS {
        return Err(AnalyseError::BadRequest("a backtest takes at most 10 symbols"));
    }
    let mut symbols = Vec::with_capacity(listed.len());
    for item in listed {
        let symbol = item.trim().to_uppercase();
        if !query_ok(&symbol) || !ticker_ok(&symbol) {
            return Err(AnalyseError::BadRequest("every symbol must be a ticker such as SBIN or M&M"));
        }
        symbols.push(symbol);
    }
    let from = given(body.from).map(|t| day(&t, "from must be a date written like 2024-01-31")).transpose()?;
    let to = given(body.to).map(|t| day(&t, "to must be a date written like 2024-01-31")).transpose()?;
    if let (Some(a), Some(b)) = (from, to) {
        if a > b {
            return Err(AnalyseError::BadRequest("the start date is after the end date"));
        }
    }
    let rule = given(body.rule);
    if rule.as_deref().is_some_and(|r| !["trend", "persona", "both"].contains(&r)) {
        return Err(AnalyseError::BadRequest("rule must be trend, persona or both"));
    }
    let preset = given(body.preset);
    if preset.as_deref().is_some_and(|n| !name_ok(n)) {
        return Err(AnalyseError::BadRequest("a preset name is 1 to 60 letters, digits, spaces, _ or -"));
    }
    let saved = given(body.saved);
    if saved.as_deref().is_some_and(|n| !name_ok(n)) {
        return Err(AnalyseError::BadRequest("a saved strategy's name is 1 to 60 letters, digits, spaces, _ or -"));
    }
    let strategy = match body.strategy {
        None | Some(Value::Null) => None,
        Some(tree) if tree.is_object() && tree.to_string().len() <= MAX_STRATEGY_BYTES => Some(tree),
        Some(_) => return Err(AnalyseError::BadRequest("strategy must be a strategy tree (a JSON object) of at most 20000 bytes")),
    };
    Ok(BacktestRequest { symbols, from, to, rule, preset, strategy, saved })
}

/// The job's deadline for a backtest of `symbols` symbols: five minutes for the first and one more for each other, at most fifteen (decision BT6). It covers the wait in the queue.
pub fn backtest_deadline(symbols: usize) -> Duration {
    Duration::from_secs((300 + 60 * symbols.saturating_sub(1) as u64).min(900))
}

pub struct AnalyseWorker {
    pool: Arc<Pool<ProcessLauncher>>,
}

/// Characters in a ticker, an ISIN or a company name.
pub fn query_ok(query: &str) -> bool {
    let q = query.trim();
    !q.is_empty() && q.chars().count() <= MAX_QUERY && q.chars().all(|c| c.is_alphanumeric() || " &.,-^_'()".contains(c))
}

impl AnalyseWorker {
    pub fn new(command: Vec<String>) -> Self {
        Self::with_limits(command, Limits::default())
    }

    /// The project's worker; with a journal file, a worker that could not be confirmed gone is remembered across a restart.
    pub fn standard(python: &str, journal: Option<std::path::PathBuf>) -> Self {
        let command = vec![python.into(), "-m".into(), "athena.dashboard.worker".into()];
        match journal {
            Some(path) => AnalyseWorker { pool: Arc::new(Pool::with_journal("analyse", ProcessLauncher::new(command, Stdio::null), Limits::default(), path)) },
            None => Self::new(command),
        }
    }

    pub fn with_limits(command: Vec<String>, limits: Limits) -> Self {
        AnalyseWorker { pool: Arc::new(Pool::new("analyse", ProcessLauncher::new(command, Stdio::null), limits)) }
    }

    /// The pool as the status and resolve routes see it.
    pub fn pool_view(&self) -> Arc<dyn PoolView> {
        self.pool.clone()
    }

    /// Start the worker now (about 15 seconds) so the first analysis asked for does not wait for it. It goes through the queue, so a request that comes meanwhile waits its turn on the same deadline.
    pub async fn warm(&self) {
        self.pool.warm().await;
    }

    /// The dashboard view for a typed ticker, ISIN or name, as the worker built it (`relatives` lists related instruments).
    pub async fn view(&self, query: &str, relatives: bool) -> Result<Value, AnalyseError> {
        if !query_ok(query) {
            return Err(AnalyseError::BadQuery);
        }
        self.call("view", json!({"op": "view", "query": query.trim(), "relatives": relatives})).await
    }

    /// A backtest of one to ten symbols, optionally between two dates, with the built-in rules or the rule, preset, strategy tree or saved strategy chosen
    /// (the request is checked by `backtest_request`; the worker checks it again). The job's deadline grows with the symbols (`backtest_deadline`) and the
    /// worker is told, as an absolute time, to stop starting symbols 60 s before it.
    pub async fn backtest(&self, request: BacktestRequest) -> Result<Value, AnalyseError> {
        let deadline = backtest_deadline(request.symbols.len());
        // an absolute time, worked out now: the queue wait and the worker's start come out of the job's deadline, and a duration sent now would not know it
        let stop_starting = (SystemTime::now() + deadline.saturating_sub(WORKER_MARGIN)).duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0);
        let mut payload = json!({"op": "backtest", "symbols": request.symbols, "deadline_unix_ms": stop_starting});
        if let Some(day) = request.from {
            payload["from"] = json!(day.to_string());
        }
        if let Some(day) = request.to {
            payload["to"] = json!(day.to_string());
        }
        for (key, value) in [("rule", &request.rule), ("preset", &request.preset), ("saved", &request.saved)] {
            if let Some(text) = value {
                payload[key] = json!(text);
            }
        }
        if let Some(tree) = request.strategy {
            payload["strategy"] = tree;
        }
        self.call_within("backtest", payload, Some(deadline)).await
    }

    async fn call(&self, kind: &'static str, payload: Value) -> Result<Value, AnalyseError> {
        self.call_within(kind, payload, None).await
    }

    /// As `call`, with the job's own deadline (wait in the queue, start and answer together) instead of the pool's.
    async fn call_within(&self, kind: &'static str, payload: Value, deadline: Option<Duration>) -> Result<Value, AnalyseError> {
        let ticket = match self.pool.enqueue(kind, payload, deadline) {
            Ok(t) => t,
            Err(Refusal::QueueFull { .. }) => return Err(AnalyseError::Busy),
            Err(Refusal::Held { .. }) => return Err(AnalyseError::Held),
            Err(Refusal::Closed) => return Err(AnalyseError::Closed),
            Err(Refusal::Unrecovered) => return Err(AnalyseError::Held),
        };
        let id = ticket.id;
        match ticket.result().await {
            Outcome::Reply(reply) if reply["ok"] == true => Ok(reply["result"].clone()),
            Outcome::Reply(reply) if reply["symbols"].is_array() => {
                let rows = reply["symbols"].as_array().into_iter().flatten().take(MAX_BACKTEST_SYMBOLS);
                let each = |row: &Value, key: &str| row[key].as_str().unwrap_or("").chars().take(MAX_ERROR).collect::<String>();
                Err(AnalyseError::BacktestFailed(rows.map(|row| (each(row, "symbol"), each(row, "error"))).collect()))
            }
            Outcome::Reply(reply) => {
                let text = reply["error"].as_str().unwrap_or("the analysis failed");
                Err(AnalyseError::Failed(text.chars().take(MAX_ERROR).collect()))
            }
            Outcome::Expired(_) => Err(AnalyseError::TimedOut(id)),
            Outcome::Unconfirmed(_) => Err(AnalyseError::Unconfirmed(id)),
            Outcome::Failed(_) | Outcome::Cancelled => Err(AnalyseError::Unavailable),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_saved_name_follows_the_one_rule_the_python_and_the_web_tests_use_too() {
        let table: Value = serde_json::from_str(include_str!("../web/test/fixtures/strategy-names.json")).unwrap();
        for name in table["ok"].as_array().unwrap() {
            assert!(name_ok(name.as_str().unwrap()), "{name}");
        }
        for name in table["bad"].as_array().unwrap() {
            assert!(!name_ok(name.as_str().unwrap()), "{name}");
        }
    }

    fn asking_for(saved: &str) -> BacktestRequest {
        BacktestRequest { symbols: vec!["SBIN".into()], from: None, to: None, rule: None, preset: None, strategy: None, saved: Some(saved.into()) }
    }

    #[test]
    fn a_saved_strategy_is_taken_from_the_terminals_own_document() {
        let doc = r#"{"version":1,"strategies":[
            {"name":"Typed","form":{"entry":"close > 1"}},
            {"name":"Agent one","form":{},"source":"agent","tree":{"name":"Agent one","entry":{},"exit":{}}}]}"#;
        let found = resolve_saved(asking_for("agent ONE"), Some(doc)).unwrap();
        assert_eq!((found.saved.clone(), found.strategy.clone()), (None, Some(json!({"name": "Agent one", "entry": {}, "exit": {}}))));
        let mut both = asking_for("Agent one");
        both.strategy = Some(json!({"name": "Own"}));
        assert_eq!(resolve_saved(both, Some(doc)).unwrap().strategy.unwrap().as_array().map(|a| a.len()), Some(2), "a tree given beside it runs too");
        assert!(matches!(resolve_saved(asking_for("Typed"), Some(doc)), Err(AnalyseError::BadRequest(m)) if m.contains("no strategy tree")));
        assert!(matches!(resolve_saved(asking_for("nope"), Some(doc)), Err(AnalyseError::BadRequest(m)) if m.contains("no saved strategy")));
        assert!(matches!(resolve_saved(asking_for("x"), None), Err(AnalyseError::BadRequest(m)) if m.contains("no saved strategy")));
        assert!(matches!(resolve_saved(asking_for("x"), Some("not json")), Err(AnalyseError::BadRequest(m)) if m.contains("could not be read")));
        let plain = BacktestRequest { saved: None, ..asking_for("x") };
        assert_eq!(resolve_saved(plain.clone(), None).unwrap(), plain, "a request that names none is left alone");
    }

    #[test]
    fn queries_are_names_tickers_and_isins_only() {
        for good in ["TCS", "M&M", "INE467B01029", "Tata Consultancy Services", "BAJAJ-AUTO", "Nifty 50"] {
            assert!(query_ok(good), "{good}");
        }
        for bad in ["", "   ", "a;b", "x\n y", "$(rm)", "a/b", &"x".repeat(61)] {
            assert!(!query_ok(bad), "{bad}");
        }
    }

    // a stand-in worker written in Python so the protocol is exercised end to end; skipped where the project's Python is not at hand
    fn fake(script: &str) -> Option<AnalyseWorker> {
        let python = ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists())?;
        Some(AnalyseWorker::new(vec![python.into(), "-c".into(), script.into()]))
    }

    const ECHO: &str = r#"
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    if r["query"] == "BOOM":
        print(json.dumps({"id": r["id"], "ok": False, "error": "no such instrument"}), flush=True)
    elif r["query"] == "DIE":
        sys.exit(0)
    else:
        print("noise that is not json", flush=True)
        print(json.dumps({"id": 99999, "ok": True, "result": "someone else's"}), flush=True)
        print(json.dumps({"id": r["id"], "ok": True, "result": {"query": r["query"], "relatives": r["relatives"]}}), flush=True)
"#;

    #[tokio::test]
    async fn a_request_gets_its_own_answer_and_a_failure_keeps_the_worker() {
        let Some(w) = fake(ECHO) else { return };
        assert_eq!(w.view("TCS", true).await.unwrap(), json!({"query": "TCS", "relatives": true}));
        assert_eq!(w.view("BOOM", false).await, Err(AnalyseError::Failed("no such instrument".into())));
        assert_eq!(w.view("INFY", false).await.unwrap()["query"], "INFY"); // the same process went on
    }

    fn body(json: Value) -> BacktestBody {
        serde_json::from_value(json).unwrap()
    }

    const BACKTEST_ECHO: &str = r#"
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    print(json.dumps({"id": r["id"], "ok": True, "result": r}), flush=True)
"#;

    #[tokio::test]
    async fn a_backtest_body_takes_symbols_dates_and_inputs_and_passes_them_whole() {
        let Some(w) = fake(BACKTEST_ECHO) else { return };
        let tree = json!({"version": 1, "name": "x", "entry": {"op": "gt", "left": {"price": "close"}, "right": {"const": 1}}});
        let request = backtest_request(body(json!({
            "symbols": ["sbin", " M&M "], "from": "2019-01-01", "to": "2023-12-31", "rule": "trend", "preset": "golden_cross", "strategy": tree, "saved": "My cross"
        })))
        .unwrap();
        assert_eq!(request.symbols, vec!["SBIN", "M&M"]);
        assert_eq!((request.from, request.to), (NaiveDate::from_ymd_opt(2019, 1, 1), NaiveDate::from_ymd_opt(2023, 12, 31)));
        let sent = w.backtest(request).await.unwrap();
        assert_eq!(sent["op"], "backtest");
        assert_eq!(
            (sent["symbols"].clone(), sent["from"].clone(), sent["to"].clone(), sent["rule"].clone(), sent["preset"].clone(), sent["saved"].clone()),
            (json!(["SBIN", "M&M"]), json!("2019-01-01"), json!("2023-12-31"), json!("trend"), json!("golden_cross"), json!("My cross"))
        );
        assert_eq!(sent["strategy"], tree, "the tree goes on whole");
        let now_ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64;
        let stop = sent["deadline_unix_ms"].as_i64().unwrap();
        assert!((stop - now_ms - (360 - 60) * 1000).abs() < 5_000, "two symbols: 360 s for the job, 60 s less for the worker: {stop} vs {now_ms}");
        // what is not given is not sent
        let bare = w.backtest(backtest_request(body(json!({"symbols": ["TCS"]}))).unwrap()).await.unwrap();
        for key in ["from", "to", "rule", "preset", "strategy", "saved", "symbol"] {
            assert!(bare.get(key).is_none(), "{key} was not given: {bare}");
        }
        assert!(bare.get("deadline_seconds").is_none() && bare["deadline_unix_ms"].is_u64());
    }

    #[tokio::test]
    async fn a_single_symbol_body_is_still_accepted() {
        let Some(w) = fake(BACKTEST_ECHO) else { return };
        let request = backtest_request(body(json!({"symbol": " sbin "}))).unwrap();
        assert_eq!(request, BacktestRequest { symbols: vec!["SBIN".into()], from: None, to: None, rule: None, preset: None, strategy: None, saved: None });
        assert_eq!(w.backtest(request).await.unwrap()["symbols"], json!(["SBIN"]));
        // null and empty options are options that were not given
        assert!(backtest_request(body(json!({"symbol": "SBIN", "from": null, "to": "", "rule": "", "strategy": null}))).is_ok());
    }

    #[test]
    fn bad_dates_a_start_after_the_end_too_many_or_bad_symbols_are_400_with_a_reason_before_the_worker() {
        let tree = json!({"name": "x".repeat(MAX_STRATEGY_BYTES)});
        let eleven: Vec<String> = (0..11).map(|n| format!("S{n}")).collect();
        let cases: Vec<(Value, &str)> = vec![
            (json!({}), "at least one symbol"),
            (json!({"symbols": []}), "at least one symbol"),
            (json!({"symbol": "SBIN", "symbols": ["TCS"]}), "not both"),
            (json!({"symbols": eleven}), "at most 10"),
            (json!({"symbols": ["SBIN", "a;b"]}), "ticker"),
            (json!({"symbols": ["Tata Consultancy Services"]}), "ticker"),
            (json!({"symbols": ["X".repeat(21)]}), "ticker"),
            (json!({"symbols": [""]}), "ticker"),
            (json!({"symbol": "SBIN", "from": "2024-13-01"}), "from must be a date"),
            (json!({"symbol": "SBIN", "from": "2024-1-5"}), "from must be a date"),
            (json!({"symbol": "SBIN", "from": "0001-01-01"}), "between 1990-01-01"),
            (json!({"symbol": "SBIN", "to": "1989-12-31"}), "between 1990-01-01"),
            (json!({"symbol": "SBIN", "to": "2999-01-01"}), "between 1990-01-01"),
            (json!({"symbol": "SBIN", "to": "yesterday"}), "to must be a date"),
            (json!({"symbol": "SBIN", "from": "2024-02-01", "to": "2024-01-31"}), "after the end"),
            (json!({"symbol": "SBIN", "rule": "momentum"}), "trend, persona or both"),
            (json!({"symbol": "SBIN", "preset": "a;b"}), "preset name"),
            (json!({"symbol": "SBIN", "preset": "x".repeat(61)}), "preset name"),
            (json!({"symbol": "SBIN", "saved": "../etc"}), "saved strategy"),
            (json!({"symbol": "SBIN", "strategy": "close > 1"}), "strategy tree"),
            (json!({"symbol": "SBIN", "strategy": [1]}), "strategy tree"),
            (json!({"symbol": "SBIN", "strategy": tree}), "strategy tree"),
        ];
        for (input, reason) in cases {
            match backtest_request(body(input.clone())) {
                Err(AnalyseError::BadRequest(text)) => assert!(text.contains(reason), "{input}: {text}"),
                other => panic!("{input} should be refused with {reason:?}: {other:?}"),
            }
        }
        // a start equal to the end, and ten symbols, are fine
        assert!(backtest_request(body(json!({"symbol": "SBIN", "from": "2024-01-31", "to": "2024-01-31"}))).is_ok());
        assert!(backtest_request(body(json!({"symbols": (0..10).map(|n| format!("S{n}")).collect::<Vec<_>>()}))).is_ok());
    }

    #[test]
    fn the_backtest_deadline_grows_with_the_symbols_and_is_capped_at_fifteen_minutes() {
        let secs = |n| backtest_deadline(n).as_secs();
        assert_eq!((secs(0), secs(1), secs(2), secs(5), secs(10)), (300, 300, 360, 540, 840));
        assert_eq!((secs(11), secs(100)), (900, 900), "capped");
        assert!((1..=MAX_BACKTEST_SYMBOLS).all(|n| secs(n) < secs(n + 1) && secs(n) <= 900), "each symbol adds a minute until the cap");
    }

    #[tokio::test]
    async fn a_backtest_job_has_its_own_deadline_not_the_pools() {
        // the pool's deadline is 1 s, the backtest's is 300 s: a 1.2 s answer is still an answer
        let script = r#"
import json, sys, time
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    time.sleep(1.2)
    print(json.dumps({"id": r["id"], "ok": True, "result": {"slept": True}}), flush=True)
"#;
        let python = ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists());
        let Some(python) = python else { return };
        let w = AnalyseWorker::with_limits(vec![python.into(), "-c".into(), script.into()], Limits { workers: 1, capacity: 2, deadline: Duration::from_millis(1_000), start_limit: Duration::from_secs(20), grace: Duration::from_millis(300), recheck: Duration::from_secs(5), history: 50 });
        w.warm().await;
        assert_eq!(w.backtest(backtest_request(body(json!({"symbol": "SBIN"}))).unwrap()).await.unwrap(), json!({"slept": true}));
        assert!(matches!(w.view("TCS", false).await, Err(AnalyseError::TimedOut(_))), "the pool's own deadline still applies to a view");
    }

    #[tokio::test]
    async fn a_queued_backtest_is_told_the_time_the_job_began_not_a_fresh_duration() {
        // a view that takes 1.2 s goes first; the backtest waits behind it, and what it is sent is the same absolute time as if it had been first
        let script = r#"
import json, sys, time
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    if r["op"] == "view":
        time.sleep(1.2)
    print(json.dumps({"id": r["id"], "ok": True, "result": {"received": time.time() * 1000, "stop": r.get("deadline_unix_ms")}}), flush=True)
"#;
        let Some(w) = fake(script) else { return };
        let w = Arc::new(w);
        w.warm().await;
        let first = tokio::spawn({ let w = w.clone(); async move { w.view("TCS", false).await } });
        tokio::time::sleep(Duration::from_millis(100)).await;
        let asked_ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as f64;
        let got = w.backtest(backtest_request(body(json!({"symbol": "SBIN"}))).unwrap()).await.unwrap();
        let (stop, received) = (got["stop"].as_f64().unwrap(), got["received"].as_f64().unwrap());
        assert!((stop - (asked_ms + 240_000.0)).abs() < 2_000.0, "300 s for the job less the 60 s margin, counted from the request: {stop} vs {asked_ms}");
        assert!(received - asked_ms > 900.0, "it did wait behind the view: {}", received - asked_ms);
        assert!(stop - received < 240_000.0 - 900.0, "so what is left for the worker is shorter by that wait");
        assert!(first.await.unwrap().is_ok());
    }

    #[tokio::test]
    async fn every_failed_symbol_keeps_its_own_reason_and_none_is_lost_to_a_length_limit() {
        let script = r#"
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    rows = [{"symbol": s, "error": s + " " + "reason " * 60} for s in r["symbols"]]
    print(json.dumps({"id": r["id"], "ok": False, "error": "no symbol could be backtested", "symbols": rows}), flush=True)
"#;
        let Some(w) = fake(script) else { return };
        let names: Vec<String> = (0..10).map(|n| format!("S{n}")).collect();
        let Err(AnalyseError::BacktestFailed(rows)) = w.backtest(backtest_request(body(json!({"symbols": names}))).unwrap()).await else { panic!("not a failed backtest") };
        assert_eq!(rows.iter().map(|r| r.0.as_str()).collect::<Vec<_>>(), names.iter().map(String::as_str).collect::<Vec<_>>(), "all ten, in order");
        assert!(rows.iter().all(|(s, reason)| reason.starts_with(s.as_str()) && reason.chars().count() == MAX_ERROR), "each reason cut by itself, not the whole");
    }

    #[tokio::test]
    async fn a_dead_worker_is_reported_and_replaced_on_the_next_request() {
        let Some(w) = fake(ECHO) else { return };
        assert!(w.view("TCS", false).await.is_ok());
        assert_eq!(w.view("DIE", false).await, Err(AnalyseError::Unavailable));
        assert!(w.view("TCS", false).await.is_ok()); // a fresh process
    }

    #[tokio::test]
    async fn a_missing_program_and_a_bad_query_are_refused_without_hanging() {
        assert_eq!(AnalyseWorker::new(vec!["no-such-program-xyz".into()]).view("TCS", false).await, Err(AnalyseError::Unavailable));
        assert_eq!(AnalyseWorker::new(vec![]).view("a;b", false).await, Err(AnalyseError::BadQuery));
    }

    // ---- T6: bounded queue, deadlines that include the wait and the start, and children ended before their worker is released (real Python children, short real limits) ----
    use crate::bounded::Limits;
    use std::time::{Duration, Instant};

    /// Queries starting with `S` take 1.2 s, `HANG` takes a minute (and ignores its input closing), anything else answers at once.
    const SLOWISH: &str = r#"
import json, sys, time, os
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    q = r["query"]
    time.sleep(60 if q == "HANG" else 1.2 if q.startswith("S") else 0)
    print(json.dumps({"id": r["id"], "ok": True, "result": {"pid": os.getpid(), "query": q}}), flush=True)
"#;

    fn limits(capacity: usize, deadline_ms: u64) -> Limits {
        Limits { workers: 1, capacity, deadline: Duration::from_millis(deadline_ms), start_limit: Duration::from_secs(20), grace: Duration::from_millis(300), recheck: Duration::from_secs(5), history: 50 }
    }
    fn slowish(l: Limits) -> Option<Arc<AnalyseWorker>> {
        let python = ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists())?;
        Some(Arc::new(AnalyseWorker::with_limits(vec![python.into(), "-c".into(), SLOWISH.into()], l)))
    }

    #[tokio::test]
    async fn a_full_queue_is_refused_at_once_and_the_accepted_requests_still_finish() {
        let Some(w) = slowish(limits(1, 60_000)) else { return };
        let (a, b) = (tokio::spawn({ let w = w.clone(); async move { w.view("S1", false).await } }), tokio::spawn({ let w = w.clone(); async move { w.view("S2", false).await } }));
        tokio::time::sleep(Duration::from_millis(100)).await; // both are in: one runs, one waits
        let t = Instant::now();
        assert_eq!(w.view("S3", false).await, Err(AnalyseError::Busy));
        assert!(t.elapsed() < Duration::from_millis(500), "refused without waiting: {:?}", t.elapsed());
        assert!(a.await.unwrap().is_ok() && b.await.unwrap().is_ok(), "the running and the queued request were not disturbed");
    }

    #[tokio::test]
    async fn the_deadline_includes_the_wait_so_a_second_request_behind_a_long_one_times_out_on_the_same_clock() {
        let Some(w) = slowish(limits(2, 2_000)) else { return };
        // (warmed first, so the first request's 2 s is its 1.2 s answer and not also a Python start: on a busy machine a start of a second or more made this test fail now and then)
        w.warm().await;
        let first = tokio::spawn({ let w = w.clone(); async move { w.view("S1", false).await } });
        tokio::time::sleep(Duration::from_millis(50)).await;
        let t = Instant::now();
        let second = w.view("S2", false).await; // waits ~1.2 s, then needs 1.2 s with ~0.75 s of its 2 s left
        assert!(matches!(second, Err(AnalyseError::TimedOut(_))), "{second:?}");
        assert!(t.elapsed() > Duration::from_millis(1_400) && t.elapsed() < Duration::from_millis(2_600), "it ended near its own 2 s deadline, not 1.2 + 1.2 s: {:?}", t.elapsed());
        assert!(first.await.unwrap().is_ok());
    }

    #[tokio::test]
    async fn a_request_past_its_deadline_has_its_child_ended_and_confirmed_before_the_next_gets_a_worker() {
        // (2.5 s, and warmed first: with a deadline near a Python start's time, a slow start on a busy machine ended the first request in its start, or the next one before its fresh child answered)
        let Some(w) = slowish(limits(2, 2_500)) else { return };
        w.warm().await;
        // (the test's own bound, so a worker that ignores its deadline fails this test instead of hanging it)
        let hung = tokio::time::timeout(Duration::from_secs(10), w.view("HANG", false)).await.expect("the request ended near its deadline");
        let Err(AnalyseError::TimedOut(id)) = hung else { panic!("{hung:?}") };
        let ok = w.view("OK", false).await.expect("a fresh child answers");
        assert!(ok["pid"].is_u64());
        let status = w.pool_view().status();
        let job = status["recent"].as_array().unwrap().iter().find(|r| r["id"] == id).cloned().unwrap();
        assert_eq!((job["state"].as_str(), job["reason"].as_str()), (Some("expired"), Some("deadline_exceeded")), "{status}");
        assert_eq!(status["retained"].as_array().unwrap().len(), 0, "the child was confirmed gone, so nothing is held");
    }
}
