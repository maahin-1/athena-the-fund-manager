//! The local server: the page, the push WebSocket and a small API. Local only: requests from other hosts or origins are refused, and every `/api/*` route but three public reads needs
//! the launch token the served page carries. The page is given only to a browser that opened the launch link; the built static files are public.
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::body::Bytes;
use axum::extract::{Path, Query, RawQuery, Request, State};
use axum::http::{HeaderMap, Method, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use tokio::sync::watch;
use tokio::time::{interval, MissedTickBehavior};
use tower_http::services::ServeDir;

use crate::angel::stream::FeedStatus;
use crate::analysis::analysis;
use crate::verdict_job::{symbol_ok as verdict_symbol_ok, StartError, VerdictJobs};
use crate::bars::{yahoo_params, Bars, DEFAULT_LIMIT};
use crate::fundamentals::{FundError, FundamentalsJobs};
use crate::helper::HelperOp;
use crate::hub::Hub;
use crate::launch_token::{LaunchToken, OpenCode, TOKEN_HEADER, TOKEN_META};
use crate::layouts::{LayoutError, LayoutStore};

pub const FRAME_INTERVAL: Duration = Duration::from_millis(16);
/// How long a request for intraday bars waits for a fetch that is running before it answers with what there is.
pub const INTRADAY_WAIT: Duration = Duration::from_secs(4);
/// How often a page's socket renews the contracts it named (they are let go after `deriv_quotes::WANTED_FOR` without a renewal).
pub const DERIV_RENEW: Duration = Duration::from_secs(5);

#[derive(Clone)]
pub struct AppState {
    pub hub: Hub,
    pub status: watch::Sender<FeedStatus>,
    pub port: u16,
    pub web_dir: PathBuf,
    pub bars: Arc<Bars>,
    pub layouts: Arc<LayoutStore>,
    pub verdicts: VerdictJobs,
    pub analyse: Arc<crate::analyse_worker::AnalyseWorker>,
    /// The bounded queues of the Python workers (T6): their status, with per-job queue wait and running time, and the way out of a worker that could not be confirmed gone.
    pub work: Arc<crate::bounded::WorkRegistry>,
    pub fundamentals: Arc<FundamentalsJobs>,
    pub flow_board: Arc<crate::flow_board::FlowBoard>,
    pub chart_explain: Arc<crate::chart_explain::ChartExplain>,
    pub sentiment: Arc<crate::sentiment::SentimentJobs>,
    pub ipo: Arc<crate::ipo::IpoJobs>,
    /// The Analyse button of the IPO tab: the forensic checks on one draft offer document.
    pub forensic: Arc<crate::forensic_job::ForensicJobs>,
    pub indices: crate::indices::IndexStore,
    pub search: Arc<crate::search::SearchCache>,
    pub fund_fetch: Arc<crate::fund_fetch::FundFetch>,
    /// Documents the page keeps on the server beside the layouts (the watchlists), one fixed name each.
    pub lists: Arc<LayoutStore>,
    /// The Python indicator files the user placed in a folder, switched on one by one.
    pub pyind: Arc<crate::pyind::PyInd>,
    /// The futures and options contracts of NFO, BFO and MCX, from the instrument list.
    pub derivs: crate::derivs::DerivsStore,
    /// What the stream last said about the futures and options pages asked for.
    pub deriv_quotes: crate::deriv_quotes::DerivQuotes,
    /// False under the fake feed: there is no broker stream to ask, and the quotes route says so.
    pub live_derivs: bool,
    /// The portfolio column's funds and holdings, read through a warm helper and kept 30 s.
    pub portfolio: Arc<crate::portfolio::PortfolioCache>,
    /// Model settings and provider keys, through a helper of their own.
    pub models: Arc<crate::models::ModelsAdmin>,
    /// The chat's turns, one at a time.
    pub chat: Arc<crate::chat_job::ChatJobs>,
    /// The Check button of a coding agent.
    pub models_check: Arc<crate::models::ModelsCheck>,
    /// The refresh of the detected model lists.
    pub models_refresh: Arc<crate::models::ModelsRefresh>,
    /// Made at this start; private routes need it back.
    pub token: Arc<LaunchToken>,
    /// What the launcher's link carries: only a browser that opened the link is given the page, and so the token.
    pub open_key: Arc<LaunchToken>,
    /// What the link the server opens itself (`--open`) carries in the key's place.
    pub open_code: Arc<OpenCode>,
}

/// An Origin header is acceptable only when it is this server's own page.
pub fn origin_ok(origin: Option<&str>, port: u16) -> bool {
    matches!(origin, Some(o) if o == format!("http://127.0.0.1:{port}") || o == format!("http://localhost:{port}"))
}

/// The Host header must name this server; this blocks a hostile web page that points its own name at 127.0.0.1.
pub fn host_ok(host: Option<&str>, port: u16) -> bool {
    matches!(host, Some(h) if h == format!("127.0.0.1:{port}") || h == format!("localhost:{port}"))
}

/// `Sec-Fetch-Site` as a browser sets it: absent for a tool that is not a browser; `same-origin` for this page's own requests; `none` for one the person typed. Anything else is another site.
pub fn fetch_site_ok(value: Option<&str>) -> bool {
    matches!(value, None | Some("same-origin") | Some("none"))
}

fn header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers.get(name).and_then(|v| v.to_str().ok())
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Access {
    Public,
    Private,
}

/// Whether a request needs the launch token. Deny by default: every `/api/` route does, whatever its method, except GET and HEAD of `/api/status` (the `athena status` probe and the broker
/// quotes), `/api/derivs/*` (`scripts/derivs-market-check.py`) and `/api/fund/:symbol/export` (a download link, which cannot carry a header). Outside `/api/` there is no token to ask for.
pub fn access(method: &Method, path: &str) -> Access {
    if !path.starts_with("/api/") {
        return Access::Public;
    }
    let export = path.strip_prefix("/api/fund/").and_then(|rest| rest.strip_suffix("/export")).is_some_and(|symbol| !symbol.is_empty() && !symbol.contains('/'));
    if (method == Method::GET || method == Method::HEAD) && (path == "/api/status" || path.starts_with("/api/derivs/") || export) {
        Access::Public
    } else {
        Access::Private
    }
}

/// Every path needs a good Host: the page holds the launch token, and a host name rebound to 127.0.0.1 must not read it. `/ws` also needs a good Origin (browsers always send one for a
/// WebSocket); `/api/*` accepts a good Origin or none (a same-origin GET carries none). A private route then needs the launch token.
async fn guard(State(state): State<AppState>, request: Request, next: Next) -> Response {
    let path = request.uri().path().to_string();
    let headers = request.headers();
    if !host_ok(header(headers, "host"), state.port) {
        return StatusCode::FORBIDDEN.into_response();
    }
    if path == "/ws" || path.starts_with("/api/") {
        let origin = header(headers, "origin");
        let origin_fine = match origin {
            Some(_) => origin_ok(origin, state.port),
            // a same-origin GET carries no Origin; a request a web page makes to us from another site says so in Sec-Fetch-Site (a blind `<img src>` to a route that costs model credits)
            None => path != "/ws" && fetch_site_ok(header(headers, "sec-fetch-site")),
        };
        if !origin_fine {
            return StatusCode::FORBIDDEN.into_response();
        }
    }
    if access(request.method(), &path) == Access::Private && !state.token.matches(header(headers, TOKEN_HEADER)) {
        return (StatusCode::FORBIDDEN, Json(serde_json::json!({"error": "launch token missing or wrong", "code": "token", "hint": "reload the page"}))).into_response();
    }
    let mut response = next.run(request).await;
    // the page sets its own, stricter policy
    response.headers_mut().entry("content-security-policy").or_insert(axum::http::HeaderValue::from_static("frame-ancestors 'none'"));
    response.headers_mut().insert("x-content-type-options", axum::http::HeaderValue::from_static("nosniff"));
    response
}

/// The page with the launch token in one `<meta>` tag before the first `</head>`; `None` when it has no head to put it in.
pub fn inject_token(html: &str, token: &LaunchToken) -> Option<String> {
    let at = html.to_ascii_lowercase().find("</head>")?; // ASCII lowering keeps every byte where it was
    Some(format!("{}<meta name=\"{TOKEN_META}\" content=\"{}\">{}", &html[..at], token.as_str(), &html[at..]))
}

/// The one `<style>` element made by a script: the chart library's rule for its attribution logo. `terminal/web/test/csp.test.ts` works the hash out from the installed library.
const CHART_LOGO_STYLE: &str = "'sha256-3pRED1tOXas1FXFoPb9TGCjmYe9XQsmO9OV23khV2nY='";

/// What the page may load and talk to. Its own files; its own socket; and any http or https address, because a price alert posts to the webhook the person typed. No script but the
/// built one: no inline script, no `eval`; no inline style but the one named. `data:` images are the empty favicon.
pub fn page_policy(port: u16) -> String {
    format!("default-src 'self'; style-src 'self' {CHART_LOGO_STYLE}; script-src 'self'; connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port} http: https:; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
}

/// Whether the page, which carries the token, may be given out: to a navigation, to a tool that is not a browser, and to this page's own requests. Another site's `fetch`, image or script
/// tag says what it is in `Sec-Fetch-Mode`.
pub fn page_request_ok(mode: Option<&str>, site: Option<&str>) -> bool {
    matches!(mode, None | Some("navigate")) || matches!(site, Some("same-origin") | Some("none"))
}

/// The cookie that says a browser opened the launch link. The port is in its name because browsers do not separate cookies by port.
fn open_cookie_name(port: u16) -> String {
    format!("athena_open_{port}")
}

/// Whether the request carries that cookie with this run's open key. Any of several of the same name will do: another server on this address may have set one.
fn open_cookie_ok(headers: &HeaderMap, port: u16, key: &LaunchToken) -> bool {
    let name = open_cookie_name(port);
    headers
        .get_all("cookie")
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(';'))
        .filter_map(|pair| pair.trim().split_once('='))
        .any(|(n, value)| n == name && key.matches(Some(value)))
}

/// What anyone without the open key is shown instead of the page. Fixed text, with nothing from the request in it.
const CLOSED_PAGE: &str = "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Athena</title></head><body><p>This page opens only from the launcher's link. Start Athena with scripts\\terminal.ps1 (or the agent's dashboard start): it opens the page in your browser, and the script's window also shows the link. An old bookmark stops working after a restart.</p></body></html>";

fn closed_page() -> Response {
    (StatusCode::FORBIDDEN, [("content-type", "text/html; charset=utf-8"), ("cache-control", "no-store"), ("referrer-policy", "no-referrer")], CLOSED_PAGE).into_response()
}

/// `/` and `/index.html`: the built page, read on each request (so a rebuild shows), with this launch's token in it. Never cached: the next launch has another token.
/// A launch link (`?k=`) is answered with the cookie and a redirect to `/`, which takes `k` out of the address bar; the page itself needs that cookie. `k` is the open key, or once, on a
/// GET only (a HEAD or a link preview must not spend it), the code of the link the server opened itself.
async fn index_page(State(state): State<AppState>, method: Method, RawQuery(query): RawQuery, headers: HeaderMap) -> Response {
    if !page_request_ok(header(&headers, "sec-fetch-mode"), header(&headers, "sec-fetch-site")) {
        return StatusCode::FORBIDDEN.into_response();
    }
    if let Some(presented) = query.as_deref().and_then(|q| q.split('&').find_map(|pair| pair.strip_prefix("k="))) {
        if !(state.open_key.matches(Some(presented)) || method == Method::GET && state.open_code.spend(presented)) {
            return closed_page();
        }
        let cookie = format!("{}={}; HttpOnly; SameSite=Strict; Path=/", open_cookie_name(state.port), state.open_key.as_str());
        return (StatusCode::SEE_OTHER, [("location", "/".to_string()), ("set-cookie", cookie), ("cache-control", "no-store".to_string()), ("referrer-policy", "no-referrer".to_string())]).into_response();
    }
    if !open_cookie_ok(&headers, state.port, &state.open_key) {
        return closed_page();
    }
    let Ok(html) = tokio::fs::read_to_string(state.web_dir.join("index.html")).await else {
        return StatusCode::NOT_FOUND.into_response();
    };
    match inject_token(&html, &state.token) {
        Some(page) => (
            [
                ("content-type", "text/html; charset=utf-8".to_string()),
                ("cache-control", "no-store".to_string()),
                ("referrer-policy", "no-referrer".to_string()),
                ("content-security-policy", page_policy(state.port)),
                ("cross-origin-resource-policy", "same-origin".to_string()),
                ("cross-origin-opener-policy", "same-origin".to_string()),
            ],
            page,
        )
            .into_response(),
        None => (StatusCode::INTERNAL_SERVER_ERROR, "the page has no head element; rebuild it with npm --prefix terminal/web run build").into_response(),
    }
}

fn status_json(status: &FeedStatus) -> serde_json::Value {
    match status {
        FeedStatus::Connecting => serde_json::json!({"feed": "connecting"}),
        FeedStatus::On => serde_json::json!({"feed": "on"}),
        FeedStatus::Off(reason) => serde_json::json!({"feed": "off", "reason": reason}),
    }
}

async fn api_status(State(state): State<AppState>) -> Json<serde_json::Value> {
    let mut v = status_json(&state.status.borrow());
    v["clients"] = state.hub.client_count().into();
    v["live"] = state.live_derivs.into(); // false under the fake feed, whose quotes look like the stream's: an order desk must not price from them
    // how late the broker's ticks arrive: receipt time less the exchange's own time on the tick, over the recent ticks (null before any tick)
    v["stream_lag_ms"] = serde_json::to_value(state.hub.lag()).unwrap_or(serde_json::Value::Null);
    Json(v)
}

/// The background data jobs: what the supervisor last did and every job's status file (read from disk, so it also shows a job started by hand).
async fn api_jobs() -> Json<serde_json::Value> {
    Json(crate::jobs::read_jobs(std::path::Path::new(".athena/supervisor.json"), std::path::Path::new(".athena/status")))
}

#[derive(serde::Deserialize)]
struct BarsQuery {
    symbol: String,
    tf: Option<String>,
    limit: Option<usize>,
    /// `adj=0` asks for the bars as printed, without the split and bonus adjustment.
    adj: Option<u8>,
}

fn symbol_ok(symbol: &str) -> bool {
    // the first character is a letter, a digit or the `^` of an index: never `-`, which a command line would read as a flag
    symbol.chars().next().is_some_and(|c| c.is_ascii_alphanumeric() || c == '^') && symbol.len() <= 24 && symbol.chars().all(|c| c.is_ascii_alphanumeric() || " &-^".contains(c))
}

/// `note` followed by the sentence for each joined earlier symbol.
fn join_notes(note: String, joined: &[crate::bars::Joined]) -> String {
    std::iter::once(note).chain(joined.iter().map(|j| j.note.clone())).filter(|n| !n.is_empty()).collect::<Vec<_>>().join(" ")
}

async fn api_bars(State(state): State<AppState>, Query(q): Query<BarsQuery>) -> Response {
    if !symbol_ok(&q.symbol) {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let symbol = q.symbol.to_ascii_uppercase();
    let tf = q.tf.unwrap_or_else(|| "1D".to_string());
    // which data a daily answer came from (the real file, or a validated snapshot generation and why); null for an answer that is not from the warehouse
    let mut provenance = serde_json::Value::Null;
    let (bars, source, note) = if tf == "1D" {
        let path = state.bars.warehouse.clone();
        let (sym, limit) = (symbol.clone(), q.limit.unwrap_or(DEFAULT_LIMIT).clamp(1, 5000));
        // a stock's prices are adjusted for splits and bonuses (as Streamlit's were); an index has none, and if the adjustment cannot run the raw bars are shown and say so
        let raw_wanted = q.adj == Some(0);
        let adjusted = if raw_wanted || symbol.to_ascii_uppercase().starts_with("NIFTY ") { None } else { state.bars.adjusted.get_served(&symbol).await };
        // what is registered for /api/data-source is the provenance of this response, at the point it is given: a cache hit renews it, and it is never what some other open last got
        let variant = if raw_wanted { "raw" } else { "fallback" };
        match adjusted {
            Some((a, cache)) => {
                let from = a.bars.len().saturating_sub(limit);
                // the helper has already joined a renamed company's earlier symbols; the page is told which
                let note = join_notes(if a.flags.is_empty() { String::new() } else { format!("Price breaks no record explains: {}.", a.flags.join(", ")) }, &a.joined);
                let mut provenance = bars_provenance(a.provenance.clone(), a.bars.last().map(|b| b.t));
                if let Some(o) = provenance.as_object_mut() {
                    o.insert("cache".into(), serde_json::json!({"hit": cache.hit, "age_seconds": cache.age_secs})); // the data is as old as the answer was when it was computed, not as old as this request
                    crate::snapshot::record_served("bars", Some(&format!("{symbol}:adjusted")), provenance.clone());
                }
                return Json(serde_json::json!({"symbol": symbol, "tf": tf, "bars": &a.bars[from..], "source": "warehouse, adjusted", "note": note, "provenance": provenance})).into_response();
            }
            None => match tokio::task::spawn_blocking(move || crate::bars::daily_bars_with_provenance(&path, &sym, limit)).await {
                Ok(Ok((bars, joined, prov))) => {
                    let stock = !symbol.to_ascii_uppercase().starts_with("NIFTY ");
                    let note = if raw_wanted && stock { "Prices are as printed, not adjusted for splits and bonuses.".to_string() } else if stock { "Split and bonus adjustment is unavailable; prices are as printed.".to_string() } else { String::new() };
                    provenance = bars_provenance(Some(prov.to_value()), bars.last().map(|b| b.t));
                    crate::snapshot::record_served("bars", Some(&format!("{symbol}:{variant}")), provenance.clone());
                    (bars, if raw_wanted { "warehouse, raw" } else { "warehouse" }, join_notes(note, &joined))
                }
                Ok(Err(failure)) => {
                    provenance = failure.failure.unwrap_or(serde_json::Value::Null); // why the real file failed and why no snapshot generation replaced it
                    if !provenance.is_null() {
                        crate::snapshot::record_served("bars", Some(&format!("{symbol}:{variant}")), provenance.clone());
                    }
                    (Vec::new(), if raw_wanted { "warehouse, raw" } else { "warehouse" }, "warehouse busy".to_string())
                }
                Err(_) => (Vec::new(), if raw_wanted { "warehouse, raw" } else { "warehouse" }, "warehouse busy".to_string()),
            },
        }
    } else if yahoo_params(&tf).is_some() {
        // a first request waits a moment for the history rather than answering "loading" and having the page ask again
        let (bars, loading) = state.bars.intraday.get_waiting(&symbol, &tf, INTRADAY_WAIT).await;
        let live = crate::live_bars::width(&tf).map(|w| state.hub.live_bars().bars(&symbol, w)).unwrap_or_default();
        let note = if loading && live.is_empty() {
            "loading".to_string()
        } else if bars.is_empty() && live.is_empty() {
            format!("No {tf} bars for {symbol}: the free intraday source has none for it. Daily bars only.")
        } else {
            String::new()
        };
        let source = if live.is_empty() { "yahoo" } else { "yahoo, with today's bars from the live stream" };
        (crate::live_bars::merge(bars, &live), source, note)
    } else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    Json(serde_json::json!({"symbol": symbol, "tf": tf, "bars": bars, "source": source, "note": note, "provenance": provenance})).into_response()
}

/// A daily answer's provenance, with the date its own data stops at: the last bar it returned. A snapshot's manifest dates (per dataset) are kept beside it as `snapshot_data_as_of`; the date a copy was
/// taken (`snapshot_created_at`) is a different fact and is never used for either.
pub(crate) fn bars_provenance(provenance: Option<serde_json::Value>, last_t: Option<i64>) -> serde_json::Value {
    let Some(mut p) = provenance else { return serde_json::Value::Null };
    if let Some(o) = p.as_object_mut() {
        if let Some(manifest_dates) = o.remove("data_as_of").filter(|v| !v.is_null()) {
            o.insert("snapshot_data_as_of".into(), manifest_dates);
        }
        let day = last_t.and_then(|t| chrono::DateTime::from_timestamp(t, 0)).map(|d| d.date_naive().to_string());
        o.insert("data_as_of".into(), serde_json::json!(day));
    }
    p
}

/// What each reader of the warehouse last got: the real file or which snapshot generation and why, and whether recent answers came from different generations.
async fn api_data_source(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(crate::snapshot::data_sources_for(&state.bars.warehouse))
}

#[derive(serde::Deserialize)]
struct AnalyseBody {
    query: String,
    #[serde(default)]
    relatives: bool,
}

/// The live analysis of one instrument (all the specialists, as Streamlit's Analyse tab ran them). It calls the language model and can take a minute or more.
async fn api_analyse(State(state): State<AppState>, Json(body): Json<AnalyseBody>) -> Response {
    match state.analyse.view(&body.query, body.relatives).await {
        Ok(view) => Json(view).into_response(),
        Err(e) => analyse_error_response(e),
    }
}

/// What a failed analysis request says to the page (T6: a full queue, a deadline that passed and a held worker each have their own answer; the job's ID is in the body so the page's message and the
/// `/api/work` record can be matched).
pub fn analyse_error_response(error: crate::analyse_worker::AnalyseError) -> Response {
    use crate::analyse_worker::AnalyseError;
    match error {
        AnalyseError::BadQuery => StatusCode::BAD_REQUEST.into_response(),
        AnalyseError::BacktestFailed(rows) => (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(serde_json::json!({"error": "no symbol could be backtested; each reason is under symbols", "symbols": rows.into_iter().map(|(symbol, error)| serde_json::json!({"symbol": symbol, "error": error})).collect::<Vec<_>>()})),
        )
            .into_response(),
        AnalyseError::BadRequest(reason) => (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error": reason}))).into_response(),
        AnalyseError::Unavailable => (StatusCode::BAD_GATEWAY, Json(serde_json::json!({"error": "the analysis service did not answer; try again"}))).into_response(),
        AnalyseError::Failed(message) => (StatusCode::UNPROCESSABLE_ENTITY, Json(serde_json::json!({"error": message}))).into_response(),
        AnalyseError::Busy => (StatusCode::SERVICE_UNAVAILABLE, [("retry-after", "10")], Json(serde_json::json!({"error": "the analysis queue is full; try again shortly", "reason": "queue_full"}))).into_response(),
        AnalyseError::TimedOut(job) => (StatusCode::GATEWAY_TIMEOUT, Json(serde_json::json!({"error": format!("the analysis did not finish within its time limit (job {job}); the limit includes the time spent waiting in the queue"), "reason": "deadline", "job": job}))).into_response(),
        AnalyseError::Held => (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the analysis worker could not be confirmed stopped and is being held; see /api/work", "reason": "cancel_unconfirmed"}))).into_response(),
        AnalyseError::Unconfirmed(job) => (StatusCode::BAD_GATEWAY, Json(serde_json::json!({"error": format!("the analysis failed and its worker could not be confirmed stopped (job {job}); see /api/work"), "reason": "unconfirmed", "job": job}))).into_response(),
        AnalyseError::Closed => (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the terminal is shutting down", "reason": "shutting_down"}))).into_response(),
    }
}

/// The bounded queues: each pool's capacity, what is queued and running, the workers held because a child could not be confirmed gone, and the recent jobs with their queue wait and running time.
async fn api_work(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.work.status())
}

#[derive(serde::Deserialize)]
struct WorkResolveBody {
    pool: String,
    job: u64,
    /// `confirmed_gone` (a person has checked that the process is gone) or `retry` (try to end it again now).
    action: String,
    /// Who is doing this (recorded with the job).
    #[serde(default)]
    operator: String,
    /// Why (recorded with the job).
    #[serde(default)]
    reason: String,
}

/// The way out of a worker that could not be confirmed gone (T6): a person says the process is gone, or asks for another attempt to end it. Who and why are required and are recorded with the job.
async fn api_work_resolve(State(state): State<AppState>, Json(body): Json<WorkResolveBody>) -> Response {
    use crate::bounded::{NoteError, OverrideNote, RegistryError, Resolution};
    let how = match body.action.as_str() {
        "confirmed_gone" => Resolution::ConfirmedGone,
        "retry" => Resolution::Retry,
        "acknowledge_recovery" => Resolution::AcknowledgeRecovery,
        "retry_journal" => Resolution::RetryJournal,
        _ => return (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error": "action must be confirmed_gone, retry, acknowledge_recovery or retry_journal"}))).into_response(),
    };
    let note = match OverrideNote::new(&body.operator, &body.reason) {
        Ok(n) => n,
        Err(NoteError::Operator) => return (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error": "operator is required: who is doing this (1 to 64 characters)"}))).into_response(),
        Err(NoteError::Reason) => return (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error": "reason is required: why (1 to 240 characters)"}))).into_response(),
    };
    match state.work.resolve(&body.pool, body.job, how, note) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(RegistryError::NoPool) => (StatusCode::NOT_FOUND, Json(serde_json::json!({"error": "no such pool"}))).into_response(),
        Err(RegistryError::NotRetained) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "that job is not holding a worker"}))).into_response(),
        Err(RegistryError::JournalError) => (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({"error": "the recovery file could not be written or put aside, so nothing was changed", "reason": "journal_error"}))).into_response(),
        Err(RegistryError::NotBlocked) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "nothing is blocked on the recovery state: it is readable and the journal's last write worked", "reason": "not_blocked"}))).into_response(),
        Err(RegistryError::NoHandle) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "that worker is held from an earlier run of the terminal: there is no process to try again; only confirmed_gone applies", "reason": "no_handle"}))).into_response(),
    }
}

/// A backtest of one to ten symbols, optionally between two dates, each rule against buy and hold. The body is checked here (`backtest_request`) and again by the worker;
/// a refusal is 400 with the reason. The job's deadline grows with the symbols (five minutes, a minute more each, at most fifteen) and the route is private.
async fn api_backtest(State(state): State<AppState>, body: Result<Json<crate::analyse_worker::BacktestBody>, axum::extract::rejection::JsonRejection>) -> Response {
    let body = match body {
        Ok(Json(body)) => body,
        Err(rejection) if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE => {
            return (StatusCode::PAYLOAD_TOO_LARGE, Json(serde_json::json!({"error": "the request is too large"}))).into_response();
        }
        Err(_) => return analyse_error_response(crate::analyse_worker::AnalyseError::BadRequest("the body must be JSON: symbols a list of tickers, dates written like 2024-01-31, the others text")),
    };
    let request = match crate::analyse_worker::backtest_request(body) {
        Ok(request) => request,
        Err(e) => return analyse_error_response(e),
    };
    // a saved strategy is looked up in the lists folder this terminal runs with, so the worker (which has no say in where that is) reads no file of its own
    let request = if request.saved.is_some() {
        let document = match state.lists.get(STRATEGIES) {
            Ok(text) => Some(text),
            Err(LayoutError::Missing) => None,
            Err(_) => return analyse_error_response(crate::analyse_worker::AnalyseError::BadRequest("the saved strategies could not be read")),
        };
        match crate::analyse_worker::resolve_saved(request, document.as_deref()) {
            Ok(request) => request,
            Err(e) => return analyse_error_response(e),
        }
    } else {
        request
    };
    match state.analyse.backtest(request).await {
        Ok(view) => Json(view).into_response(),
        Err(e) => analyse_error_response(e),
    }
}

#[derive(serde::Deserialize)]
struct CalendarQuery {
    from: Option<String>,
    to: Option<String>,
}

/// The range asked for, or today (the India date) and the next 30 days for what was not given.
fn calendar_range(today: chrono::NaiveDate, from: Option<String>, to: Option<String>) -> (String, String) {
    (from.unwrap_or_else(|| today.to_string()), to.unwrap_or_else(|| (today + chrono::Duration::days(30)).to_string()))
}

/// Board meetings and corporate actions for a range of dates (default: today and the next 30 days).
async fn api_calendar(State(state): State<AppState>, Query(q): Query<CalendarQuery>) -> Response {
    let (from, to) = calendar_range(crate::derivs::today_ist(), q.from, q.to);
    let path = state.bars.warehouse.clone();
    match tokio::task::spawn_blocking(move || crate::calendar::calendar(&path, &from, &to)).await {
        Ok(Ok(body)) => Json(body).into_response(),
        Ok(Err(crate::calendar::CalendarError::BadRange)) => (StatusCode::BAD_REQUEST, "the dates must be YYYY-MM-DD, in order, at most 366 days apart").into_response(),
        _ => (StatusCode::SERVICE_UNAVAILABLE, "the warehouse is busy").into_response(),
    }
}

#[derive(serde::Deserialize)]
struct DerivsQuery {
    underlying: Option<String>,
    expiry: Option<String>,
    segment: Option<String>,
}

/// An underlying's name as the list spells it: letters, digits, `&`, `-` and `_`, at most 24 characters.
fn derivs_name(q: &DerivsQuery) -> Option<String> {
    let name = q.underlying.as_deref()?.trim().to_ascii_uppercase();
    (!name.is_empty() && name.len() <= 24 && name.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '&' | '-' | '_'))).then_some(name)
}

fn derivs_reply(result: Result<Result<serde_json::Value, crate::derivs::DerivsError>, crate::derivs::NotReady>) -> Response {
    use crate::derivs::{DerivsError::*, NotReady};
    match result {
        Ok(Ok(body)) => Json(body).into_response(),
        Ok(Err(UnknownUnderlying)) => (StatusCode::NOT_FOUND, "no contracts for that underlying").into_response(),
        Ok(Err(UnknownExpiry)) => (StatusCode::NOT_FOUND, "that underlying has no contracts expiring that day").into_response(),
        Ok(Err(BadDate)) => (StatusCode::BAD_REQUEST, "the expiry must be a date, YYYY-MM-DD").into_response(),
        Ok(Err(TooManyStrikes)) => (StatusCode::BAD_REQUEST, format!("more than {} strikes in that expiry", crate::derivs::MAX_STRIKES)).into_response(),
        Err(NotReady::Loading) => (StatusCode::SERVICE_UNAVAILABLE, "the contract list is loading").into_response(),
        Err(NotReady::Failed(why)) => (StatusCode::SERVICE_UNAVAILABLE, why).into_response(),
    }
}

async fn api_derivs_underlyings(State(state): State<AppState>, Query(q): Query<DerivsQuery>) -> Response {
    let segment = q.segment.as_deref().unwrap_or("ALL").to_ascii_uppercase();
    if segment != "ALL" && !crate::derivs::SEGMENTS.contains(&segment.as_str()) {
        return (StatusCode::BAD_REQUEST, "the segment must be NFO, BFO, MCX or ALL").into_response();
    }
    derivs_reply(state.derivs.with(|t| Ok(t.underlyings(&segment))))
}

async fn api_derivs_expiries(State(state): State<AppState>, Query(q): Query<DerivsQuery>) -> Response {
    let Some(name) = derivs_name(&q) else { return (StatusCode::BAD_REQUEST, "give an underlying").into_response() };
    derivs_reply(state.derivs.with(|t| t.expiries(&name)))
}

async fn api_derivs_chain(State(state): State<AppState>, Query(q): Query<DerivsQuery>) -> Response {
    let (Some(name), Some(expiry)) = (derivs_name(&q), q.expiry.clone()) else { return (StatusCode::BAD_REQUEST, "give an underlying and an expiry").into_response() };
    derivs_reply(state.derivs.with(|t| t.chain(&name, &expiry)))
}

#[derive(serde::Deserialize)]
struct QuotesQuery {
    tokens: Option<String>,
}

/// Live quotes for the contracts asked about (`tokens=NFO:123,MCX:45`). For a caller with the launch token it marks them as wanted, so the stream subscribes them; without it
/// (the route is public) it only answers what is already held and changes nothing. It answers with what the stream has
/// said so far (a contract it has not yet spoken about is simply absent: ask again in a moment). `live` says whether there is a stream at all; with none (the
/// fake feed, or the broker not connected) it answers `live: false` and the page keeps its synthetic prices.
async fn api_derivs_quotes(State(state): State<AppState>, headers: HeaderMap, Query(q): Query<QuotesQuery>) -> Response {
    let keys = match crate::deriv_quotes::parse_keys(q.tokens.as_deref().unwrap_or("")) {
        Ok(k) => k,
        Err(why) => return (StatusCode::BAD_REQUEST, why).into_response(),
    };
    let live = state.live_derivs && matches!(*state.status.borrow(), FeedStatus::On);
    if !live {
        return Json(serde_json::json!({ "live": false, "quotes": [], "now": unix_ms() })).into_response();
    }
    // a subscription takes a place on the broker's stream, which any local program or page image could otherwise fill
    if state.token.matches(header(&headers, TOKEN_HEADER)) {
        state.deriv_quotes.want(&keys, std::time::Instant::now());
    }
    // `now` is the server's own clock: the receipt times on the quotes are in it, so the page measures ages against it and not against a clock that may disagree
    Json(serde_json::json!({ "live": true, "quotes": state.deriv_quotes.get(&keys), "now": unix_ms() })).into_response()
}

async fn api_derivs_futures(State(state): State<AppState>, Query(q): Query<DerivsQuery>) -> Response {
    let Some(name) = derivs_name(&q) else { return (StatusCode::BAD_REQUEST, "give an underlying").into_response() };
    derivs_reply(state.derivs.with(|t| t.futures(&name)))
}

/// Answers kept in memory: the market screen until the warehouse file changes, the fundamentals counts for `FUND_STATUS_FOR`. Keyed by the file, as
/// tests run several servers in one process.
type Remembered = std::sync::Mutex<std::collections::HashMap<PathBuf, (SystemTime, std::time::Instant, Arc<serde_json::Value>)>>;
static SCREEN_ANSWERS: std::sync::LazyLock<Remembered> = std::sync::LazyLock::new(Default::default);
static FUND_COUNTS: std::sync::LazyLock<Remembered> = std::sync::LazyLock::new(Default::default);
/// The fundamentals store is written for hours while a backfill runs, so its counts are kept for a minute rather than until the file changes.
pub const FUND_STATUS_FOR: Duration = Duration::from_secs(60);

fn modified(path: &std::path::Path) -> Option<SystemTime> {
    std::fs::metadata(path).and_then(|m| m.modified()).ok()
}

async fn api_screen(State(state): State<AppState>) -> Response {
    let path = state.bars.warehouse.clone();
    let stamp = modified(&path);
    if let Some(stamp) = stamp {
        if let Some((at, _, body)) = SCREEN_ANSWERS.lock().unwrap().get(&path) {
            if *at == stamp {
                return Json(body.as_ref().clone()).into_response();
            }
        }
    }
    let read = path.clone();
    match tokio::task::spawn_blocking(move || crate::analysis::screen_all(&read)).await {
        Ok(Ok(body)) => {
            if let Some(stamp) = stamp {
                SCREEN_ANSWERS.lock().unwrap().insert(path, (stamp, std::time::Instant::now(), Arc::new(body.clone())));
            }
            Json(body).into_response()
        }
        _ => (StatusCode::SERVICE_UNAVAILABLE, "the warehouse is busy").into_response(),
    }
}

async fn api_known(State(state): State<AppState>, Query(q): Query<SymbolQuery>) -> Response {
    let symbol = q.symbol.to_ascii_uppercase();
    if !symbol_ok(&symbol) {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let path = state.bars.warehouse.clone();
    match tokio::task::spawn_blocking(move || crate::analysis::known(&path, &symbol)).await {
        Ok(Ok(body)) => Json(body).into_response(),
        _ => (StatusCode::SERVICE_UNAVAILABLE, "the warehouse is busy").into_response(),
    }
}

#[derive(serde::Deserialize)]
struct SymbolQuery {
    symbol: String,
}

async fn api_analysis(State(state): State<AppState>, Query(q): Query<SymbolQuery>) -> Response {
    let symbol = q.symbol.to_ascii_uppercase();
    if !verdict_symbol_ok(&symbol) {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let path = state.bars.warehouse.clone();
    match tokio::task::spawn_blocking(move || analysis(&path, &symbol)).await {
        Ok(Ok(body)) => Json(body).into_response(),
        _ => (StatusCode::SERVICE_UNAVAILABLE, "the warehouse is busy").into_response(),
    }
}

#[derive(serde::Deserialize)]
struct FundQuery {
    basis: Option<String>,
}

fn fund_error(e: FundError) -> Response {
    let (status, message) = match e {
        FundError::BadSymbol | FundError::BadBasis => return StatusCode::BAD_REQUEST.into_response(),
        FundError::NoData => (StatusCode::NOT_FOUND, "no statements stored".to_string()),
        FundError::Busy => (StatusCode::SERVICE_UNAVAILABLE, "the fundamentals store is busy; try again in a moment".to_string()),
        FundError::Overloaded => (StatusCode::SERVICE_UNAVAILABLE, "the fundamentals service is at its limit; try again shortly".to_string()),
        FundError::TimedOut => (StatusCode::GATEWAY_TIMEOUT, "the request did not finish within its time limit (the wait for a place counts against it)".to_string()),
        FundError::Failed(m) => (StatusCode::BAD_GATEWAY, m),
    };
    (status, Json(serde_json::json!({"error": message}))).into_response()
}

/// One company's statements, key figures, ratios and growth, from the stored filings (see `athena.fundamentals.page`).
async fn api_fund(State(state): State<AppState>, Path(symbol): Path<String>, Query(q): Query<FundQuery>) -> Response {
    let basis = q.basis.unwrap_or_else(|| "consolidated".to_string());
    match state.fundamentals.page(&symbol.to_ascii_uppercase(), &basis).await {
        Ok(doc) => Json(doc).into_response(),
        Err(e) => fund_error(e),
    }
}

/// One company's value range, cost of capital and assumptions (see `athena.valuation.page`).
async fn api_valuation(State(state): State<AppState>, Path(symbol): Path<String>, Query(q): Query<FundQuery>) -> Response {
    let basis = q.basis.unwrap_or_else(|| "consolidated".to_string());
    match state.fundamentals.valuation(&symbol.to_ascii_uppercase(), &basis).await {
        Ok(doc) => Json(doc).into_response(),
        Err(e) => fund_error(e),
    }
}

/// The same company as an Excel workbook.
async fn api_fund_export(State(state): State<AppState>, Path(symbol): Path<String>, Query(q): Query<FundQuery>) -> Response {
    let basis = q.basis.unwrap_or_else(|| "consolidated".to_string());
    let symbol = symbol.to_ascii_uppercase();
    match state.fundamentals.export(&symbol, &basis).await {
        Ok(bytes) => (
            [
                ("content-type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet".to_string()),
                ("content-disposition", format!("attachment; filename=\"{symbol}-{basis}.xlsx\"")),
            ],
            bytes,
        )
            .into_response(),
        Err(e) => fund_error(e),
    }
}

#[derive(serde::Deserialize)]
struct SentimentQuery {
    tone: Option<String>,
}

/// What the exchange, the press and (when set up) Reddit said about one stock, and on request a model's reading of the news (see `athena.sentiment.page`). Display only.
async fn api_sentiment(State(state): State<AppState>, Path(symbol): Path<String>, Query(q): Query<SentimentQuery>) -> Response {
    use crate::sentiment::SentimentError;
    let tone = match q.tone.as_deref() {
        None | Some("0") => false,
        Some("1") => true,
        Some(_) => return (StatusCode::BAD_REQUEST, "tone must be 0 or 1").into_response(),
    };
    match state.sentiment.page(&symbol.to_ascii_uppercase(), tone).await {
        Ok(doc) => Json(doc).into_response(),
        Err(SentimentError::BadSymbol) => (StatusCode::BAD_REQUEST, "not a symbol").into_response(),
        Err(SentimentError::Busy) => (StatusCode::TOO_MANY_REQUESTS, "two sentiment pages are already running; try again in a moment").into_response(),
        Err(SentimentError::Failed(why)) => (StatusCode::BAD_GATEWAY, why).into_response(),
    }
}

/// The IPO tab: open, coming, closed and listed issues and the drafts filed with SEBI (see `athena.ipo.page`). Display only.
async fn api_ipo(State(state): State<AppState>) -> Response {
    use crate::ipo::IpoError;
    match state.ipo.page().await {
        Ok(doc) => Json(doc).into_response(),
        Err(IpoError::Busy) => (StatusCode::TOO_MANY_REQUESTS, "the IPO page is already being built; try again in a moment").into_response(),
        Err(IpoError::Failed(why)) => (StatusCode::BAD_GATEWAY, why).into_response(),
    }
}

#[derive(serde::Deserialize)]
struct ForensicBody {
    url: String,
    company: String,
    #[serde(default = "default_kind")]
    kind: String,
}

fn default_kind() -> String {
    "DRHP".into()
}

/// Start the forensic checks on one draft offer document (the address of its PDF on SEBI's site). It takes minutes, so the page polls `GET /api/forensic`.
async fn forensic_start(State(state): State<AppState>, Json(body): Json<ForensicBody>) -> Response {
    use crate::forensic_job::StartError;
    match state.forensic.start(&body.url, &body.company, &body.kind) {
        Ok(()) => (StatusCode::ACCEPTED, Json(state.forensic.status())).into_response(),
        Err(StartError::BadRequest) => (StatusCode::BAD_REQUEST, "the address must be a PDF on https://www.sebi.gov.in and the names plain words").into_response(),
        Err(StartError::Busy(other)) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "another document is being analysed", "url": other}))).into_response(),
    }
}

async fn forensic_status(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.forensic.status())
}

/// A plain-language reading of the chart on the page, from a facts sheet worked out in code (see `athena.charting.explain`). A POST: it can cost a model call.
async fn api_chart_explain(State(state): State<AppState>, body: Bytes) -> Response {
    use crate::chart_explain::ExplainError;
    match state.chart_explain.explain(&body).await {
        Ok(doc) => Json(doc).into_response(),
        Err(ExplainError::BadRequest) => (StatusCode::BAD_REQUEST, "the request must be a JSON object of at most 400 KB").into_response(),
        Err(ExplainError::Busy) => (StatusCode::TOO_MANY_REQUESTS, "another explanation is running; try again in a moment").into_response(),
        Err(ExplainError::Failed(why)) => (StatusCode::BAD_GATEWAY, why).into_response(),
    }
}

/// The futures and options board: every underlying with futures on the latest day of the derivatives history, with what the detectors found (see `athena.flow.board`).
async fn api_flow_board(State(state): State<AppState>) -> Response {
    use crate::flow_board::BoardError;
    match state.flow_board.board().await {
        Ok(doc) => Json(doc).into_response(),
        Err(BoardError::NoData) => (StatusCode::NOT_FOUND, "no derivatives history is stored yet").into_response(),
        Err(BoardError::Busy) => (StatusCode::SERVICE_UNAVAILABLE, "the derivatives file is being loaded; try again in a moment").into_response(),
        Err(BoardError::Overloaded) => (StatusCode::SERVICE_UNAVAILABLE, "the board is at its limit; try again shortly").into_response(),
        Err(BoardError::TimedOut) => (StatusCode::GATEWAY_TIMEOUT, "the board did not finish within its time limit (the wait for a place counts against it)").into_response(),
        Err(BoardError::Failed(why)) => (StatusCode::BAD_GATEWAY, why).into_response(),
    }
}

async fn api_fund_status(State(state): State<AppState>) -> Response {
    let key = state.fundamentals.store_path().to_path_buf();
    if let Some((_, at, body)) = FUND_COUNTS.lock().unwrap().get(&key) {
        if at.elapsed() < FUND_STATUS_FOR {
            return Json(body.as_ref().clone()).into_response();
        }
    }
    let jobs = state.fundamentals.clone();
    match tokio::task::spawn_blocking(move || jobs.status()).await {
        Ok(Ok(body)) => {
            FUND_COUNTS.lock().unwrap().insert(key, (SystemTime::now(), std::time::Instant::now(), Arc::new(body.clone())));
            Json(body).into_response()
        }
        Ok(Err(e)) => fund_error(e),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

async fn verdict_start(State(state): State<AppState>, Path(symbol): Path<String>) -> Response {
    match state.verdicts.start(&symbol.to_ascii_uppercase()) {
        Ok(()) => StatusCode::ACCEPTED.into_response(),
        Err(StartError::BadSymbol) => StatusCode::BAD_REQUEST.into_response(),
        Err(StartError::Busy) => StatusCode::CONFLICT.into_response(),
    }
}

async fn verdict_status(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.verdicts.status())
}

fn layout_status(e: LayoutError) -> StatusCode {
    match e {
        LayoutError::BadName | LayoutError::NotAnObject => StatusCode::BAD_REQUEST,
        LayoutError::TooBig => StatusCode::PAYLOAD_TOO_LARGE,
        LayoutError::Missing => StatusCode::NOT_FOUND,
        LayoutError::Io => StatusCode::INTERNAL_SERVER_ERROR,
    }
}

async fn fund_fetch_status(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.fund_fetch.status())
}

/// Start fetching one company's filings (statements, shareholding, documents). 409 when another company is being fetched.
async fn fund_fetch_start(State(state): State<AppState>, Path(symbol): Path<String>) -> Response {
    use crate::fund_fetch::StartError;
    match state.fund_fetch.start(&symbol.to_ascii_uppercase()) {
        Ok(()) => (StatusCode::ACCEPTED, Json(state.fund_fetch.status())).into_response(),
        Err(StartError::BadSymbol) => StatusCode::BAD_REQUEST.into_response(),
        Err(StartError::Busy(other)) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "another company is being fetched", "symbol": other}))).into_response(),
    }
}

#[derive(serde::Deserialize)]
struct SearchQuery {
    q: String,
    limit: Option<usize>,
    /// Comma-separated kinds to keep (`stock`, `etf`, `sme`, `index`); all when absent.
    kinds: Option<String>,
}

/// Instruments matching what is typed: symbols, names, ISINs, index names. Answers at once from memory; 503 only when the warehouse has never been readable.
async fn api_search(State(state): State<AppState>, Query(q): Query<SearchQuery>) -> Response {
    if q.q.chars().count() > crate::search::MAX_QUERY {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let limit = q.limit.unwrap_or(10).clamp(1, 25);
    let (cache, names, text) = (state.search.clone(), state.indices.names(), q.q.clone());
    let kinds: Vec<String> = q.kinds.as_deref().unwrap_or("").split(',').map(|k| k.trim().to_string()).filter(|k| !k.is_empty()).collect();
    match tokio::task::spawn_blocking(move || cache.get(&names).map(|i| i.search(&text, limit, &kinds))).await {
        Ok(Some(hits)) => Json(serde_json::json!({"q": q.q, "results": hits})).into_response(),
        _ => (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the instrument list is not available"}))).into_response(),
    }
}

async fn api_indices(State(state): State<AppState>) -> Response {
    match state.indices.json() {
        Some(v) => Json(v).into_response(),
        None => (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "no index snapshot yet"}))).into_response(),
    }
}

const WATCHLISTS: &str = "watchlists";
const SCREENS: &str = "screens";
const FORMULAS: &str = "formulas";
const STRATEGIES: &str = "strategies";
const NOTEBOOK: &str = "notebook";

/// The name a symbol's drawings are kept under in the lists folder: `dr-` and the upper-cased symbol, where letters, digits, space and `-` stay and every other character
/// (including `_`) becomes `_` and two hex digits (`M&M` is `dr-M_26M`). None for a symbol outside `A-Z 0-9 & ^ space -` or one whose name would pass the store's 40 characters.
pub fn drawing_name(symbol: &str) -> Option<String> {
    let upper = symbol.trim().to_ascii_uppercase();
    if upper.is_empty() || upper.chars().count() > 24 {
        return None;
    }
    let mut out = String::from("dr-");
    for c in upper.chars() {
        match c {
            'A'..='Z' | '0'..='9' | ' ' | '-' => out.push(c),
            '&' | '^' | '_' => out.push_str(&format!("_{:02x}", c as u32)),
            _ => return None,
        }
    }
    (out.chars().count() <= 40).then_some(out)
}

async fn drawings_get(State(state): State<AppState>, Path(symbol): Path<String>) -> Response {
    let Some(name) = drawing_name(&symbol) else { return StatusCode::BAD_REQUEST.into_response() };
    match state.lists.get(&name) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(LayoutError::Missing) => StatusCode::NO_CONTENT.into_response(), // none drawn yet is not an error: the browser would log a 404
        Err(e) => layout_status(e).into_response(),
    }
}

async fn drawings_put(State(state): State<AppState>, Path(symbol): Path<String>, body: Bytes) -> Response {
    let Some(name) = drawing_name(&symbol) else { return StatusCode::BAD_REQUEST.into_response() };
    match state.lists.put(&name, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

/// The notebook: one document of the owner's notes, kept as the watchlists are (the page validates what is in it). It stays in the terminal's own folder on this machine.
async fn notebook_get(State(state): State<AppState>) -> Response {
    match state.lists.get(NOTEBOOK) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(LayoutError::Missing) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn notebook_put(State(state): State<AppState>, body: Bytes) -> Response {
    match state.lists.put(NOTEBOOK, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn watchlists_get(State(state): State<AppState>) -> Response {
    match state.lists.get(WATCHLISTS) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(LayoutError::Missing) => StatusCode::NO_CONTENT.into_response(), // none saved yet is not an error: the browser would log a 404
        Err(e) => layout_status(e).into_response(),
    }
}

async fn watchlists_put(State(state): State<AppState>, body: Bytes) -> Response {
    match state.lists.put(WATCHLISTS, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

/// The saved screens: one document, kept as the watchlists are (the page validates what is in it).
async fn screens_get(State(state): State<AppState>) -> Response {
    match state.lists.get(SCREENS) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(LayoutError::Missing) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn screens_put(State(state): State<AppState>, body: Bytes) -> Response {
    match state.lists.put(SCREENS, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

/// The user's saved formulas: one document, as the screens are (the page validates what is in it).
async fn formulas_get(State(state): State<AppState>) -> Response {
    match state.lists.get(FORMULAS) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(LayoutError::Missing) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn formulas_put(State(state): State<AppState>, body: Bytes) -> Response {
    match state.lists.put(FORMULAS, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

/// The user's saved strategies (the text of each entry and exit and its risk options): one document, validated by the page.
async fn strategies_get(State(state): State<AppState>) -> Response {
    match state.lists.get(STRATEGIES) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(LayoutError::Missing) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn strategies_put(State(state): State<AppState>, body: Bytes) -> Response {
    match state.lists.put(STRATEGIES, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

#[derive(serde::Deserialize)]
struct PyIndEnable {
    file: String,
    sha256: String,
}

#[derive(serde::Deserialize)]
struct PyIndDisable {
    file: String,
}

#[derive(serde::Deserialize)]
struct PyIndRun {
    file: String,
    bars: serde_json::Value,
}

fn pyind_status(e: crate::pyind::PyIndError) -> Response {
    use crate::pyind::PyIndError::*;
    match e {
        Bad(m) => (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error": m}))).into_response(),
        NotEnabled => (StatusCode::FORBIDDEN, Json(serde_json::json!({"error": "this indicator is not switched on, or the file changed after it was"}))).into_response(),
        Failed(m) => (StatusCode::UNPROCESSABLE_ENTITY, Json(serde_json::json!({"error": m}))).into_response(),
        TimedOut => (StatusCode::GATEWAY_TIMEOUT, Json(serde_json::json!({"error": "the indicator took too long and was stopped"}))).into_response(),
        Unavailable => (StatusCode::BAD_GATEWAY, Json(serde_json::json!({"error": "the indicator runner could not be started"}))).into_response(),
    }
}

/// The Python indicator files in the folder and whether each is switched on (a file is read, never run, to be listed).
async fn pyind_list(State(state): State<AppState>) -> Response {
    match state.pyind.list().await {
        Ok(body) => Json(body).into_response(),
        Err(e) => pyind_status(e),
    }
}

async fn pyind_enable(State(state): State<AppState>, Json(body): Json<PyIndEnable>) -> Response {
    match state.pyind.enable(&body.file, &body.sha256).await {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => pyind_status(e),
    }
}

async fn pyind_disable(State(state): State<AppState>, Json(body): Json<PyIndDisable>) -> Response {
    match state.pyind.disable(&body.file).await {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => pyind_status(e),
    }
}

async fn pyind_run(State(state): State<AppState>, Json(body): Json<PyIndRun>) -> Response {
    match state.pyind.run(&body.file, &body.bars).await {
        Ok(lines) => Json(lines).into_response(),
        Err(e) => pyind_status(e),
    }
}

async fn layouts_list(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(serde_json::json!({"names": state.layouts.list()}))
}

async fn layouts_get(State(state): State<AppState>, Path(name): Path<String>) -> Response {
    match state.layouts.get(&name) {
        Ok(body) => ([("content-type", "application/json")], body).into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn layouts_put(State(state): State<AppState>, Path(name): Path<String>, body: Bytes) -> Response {
    match state.layouts.put(&name, &body) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

async fn layouts_delete(State(state): State<AppState>, Path(name): Path<String>) -> Response {
    match state.layouts.delete(&name) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => layout_status(e).into_response(),
    }
}

/// The portfolio column: funds and holdings, read-only. 200 with the data and `fetched_at`; 502 when the broker read itself failed; 503 when the helper could not be had.
async fn api_portfolio(State(state): State<AppState>) -> Response {
    use crate::portfolio::Reply;
    match state.portfolio.get().await {
        Reply::Data(body) => Json(body).into_response(),
        Reply::Failed { error, hint } => (StatusCode::BAD_GATEWAY, Json(serde_json::json!({"error": error, "hint": hint}))).into_response(),
        Reply::Unavailable(reason) => (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the portfolio could not be read now", "reason": reason}))).into_response(),
    }
}

/// The longest body a key is taken from.
const KEY_BODY_MAX: usize = 4 * 1024;

fn models_unavailable(reason: &str) -> Response {
    (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "model settings could not be read now", "reason": reason}))).into_response()
}

fn models_store_fault(error: serde_json::Value, hint: serde_json::Value) -> Response {
    (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({"error": error, "hint": hint}))).into_response()
}

fn models_bad_request(error: serde_json::Value) -> Response {
    (StatusCode::BAD_REQUEST, Json(serde_json::json!({"error": error}))).into_response()
}

/// How models are reached: which keys are set (never their values), the coding agents and the judge.
async fn api_models_status(State(state): State<AppState>) -> Response {
    use crate::models::Fault;
    match state.models.status().await {
        Ok(data) => Json(data).into_response(),
        Err(Fault::Refused { error, hint }) => (StatusCode::BAD_GATEWAY, Json(serde_json::json!({"error": error, "hint": hint}))).into_response(),
        Err(Fault::Store { error, hint }) => models_store_fault(error, hint),
        Err(Fault::Unavailable(reason)) => models_unavailable(reason),
    }
}

/// Store one provider key. The body is read by hand: a JSON extractor's refusal quotes what it could not take, which here is a key.
async fn models_key_put(State(state): State<AppState>, Path(provider): Path<String>, body: Bytes) -> Response {
    use crate::models::{key_shape_ok, provider_ok, Fault};
    if !provider_ok(&provider) {
        return models_bad_request("unknown provider".into());
    }
    let body = serde_json::from_slice::<serde_json::Value>(&body).ok();
    let Some(value) = body.as_ref().and_then(|b| b["value"].as_str()) else {
        return models_bad_request("the body must be JSON with the key as the text field value".into());
    };
    if !key_shape_ok(value) {
        return models_bad_request("a key is one word of 1 to 256 ASCII characters".into());
    }
    match state.models.set_key(provider, value.to_string()).await {
        Ok(_) => StatusCode::NO_CONTENT.into_response(),
        Err(Fault::Refused { error, .. }) => models_bad_request(error),
        Err(Fault::Store { error, hint }) => models_store_fault(error, hint),
        Err(Fault::Unavailable(reason)) => models_unavailable(reason),
    }
}

async fn models_key_delete(State(state): State<AppState>, Path(provider): Path<String>) -> Response {
    use crate::models::{provider_ok, Fault};
    if !provider_ok(&provider) {
        return models_bad_request("unknown provider".into());
    }
    match state.models.delete_key(provider).await {
        Ok(data) => Json(data).into_response(),
        Err(Fault::Refused { error, .. }) => models_bad_request(error),
        Err(Fault::Store { error, hint }) => models_store_fault(error, hint),
        Err(Fault::Unavailable(reason)) => models_unavailable(reason),
    }
}

/// The longest body the chat and settings routes take (a message is at most 4000 characters, six bytes each as JSON escapes).
const CHAT_BODY_MAX: usize = 64 * 1024;
const SETTINGS_BODY_MAX: usize = 8 * 1024;

fn chat_error(status: StatusCode, error: &str) -> Response {
    (status, Json(serde_json::json!({"error": error}))).into_response()
}

/// The answer to a refused or unavailable helper operation of the chat. `bad` is the status for the helper's own refusal: 502 for a read, 400 for a change the caller asked for.
fn chat_fault(fault: crate::models::Fault, bad: StatusCode) -> Response {
    use crate::models::Fault;
    match fault {
        Fault::Refused { error, hint } => (bad, Json(serde_json::json!({"error": error, "hint": hint}))).into_response(),
        Fault::Store { error, hint } => models_store_fault(error, hint),
        Fault::Unavailable(reason) => (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the chat could not be reached now", "reason": reason}))).into_response(),
    }
}

/// A JSON object from a body read by hand: the refusal of a JSON extractor quotes what it could not take.
fn json_object(body: &[u8]) -> Option<serde_json::Map<String, serde_json::Value>> {
    match serde_json::from_slice::<serde_json::Value>(body).ok()? {
        serde_json::Value::Object(map) => Some(map),
        _ => None,
    }
}

async fn chat_started(state: &AppState, request: crate::chat_job::ChatRequest) -> Response {
    use crate::chat_job::StartError;
    match state.chat.start(request) {
        Ok(job) => (StatusCode::ACCEPTED, Json(serde_json::json!({"job": job}))).into_response(),
        Err(StartError::BadRequest) => chat_error(StatusCode::BAD_REQUEST, "that is not a request the chat can take"),
        Err(StartError::Busy(job)) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "a turn is running", "job": job}))).into_response(),
        Err(StartError::Clearing) => chat_error(StatusCode::CONFLICT, "the chat is being cleared; send again when it has finished"),
    }
}

async fn chat_post(State(state): State<AppState>, body: Bytes) -> Response {
    let Some(text) = json_object(&body).and_then(|m| m.get("text").and_then(|t| t.as_str().map(str::to_string))) else {
        return chat_error(StatusCode::BAD_REQUEST, "the body must be JSON with the message as the text field");
    };
    chat_started(&state, crate::chat_job::ChatRequest::Message(text)).await
}

async fn chat_confirm(State(state): State<AppState>, body: Bytes) -> Response {
    let map = json_object(&body);
    let field = |name: &str| map.as_ref().and_then(|m| m.get(name)).and_then(|v| v.as_str()).map(str::to_string);
    let (Some(action), Some(decision)) = (field("action"), field("decision")) else { return chat_error(StatusCode::BAD_REQUEST, "the body must be JSON with action and decision") };
    if !crate::chat_job::action_ok(&action) || !matches!(decision.as_str(), "run" | "dismiss") {
        return chat_error(StatusCode::BAD_REQUEST, "an action is 16 lowercase hex characters and a decision is run or dismiss");
    }
    chat_started(&state, crate::chat_job::ChatRequest::Confirm { action, run: decision == "run" }).await
}

async fn chat_job_status(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.chat.status())
}

async fn chat_history_get(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::ChatHistory, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_GATEWAY),
    }
}

async fn chat_history_delete(State(state): State<AppState>) -> Response {
    // held for the whole clear: no turn starts under it, and the last turn's reply is forgotten once it worked
    let hold = match state.chat.begin_clear() {
        Ok(hold) => hold,
        Err(job) => return (StatusCode::CONFLICT, Json(serde_json::json!({"error": "a turn is running; clear the chat when it has finished", "job": job}))).into_response(),
    };
    match state.models.ask(HelperOp::ChatClear, Vec::new()).await {
        Ok(data) => {
            hold.cleared();
            Json(data).into_response()
        }
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

async fn chat_settings_get(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::ChatSettingsGet, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_GATEWAY),
    }
}

async fn chat_settings_put(State(state): State<AppState>, body: Bytes) -> Response {
    let map = json_object(&body);
    let flag = |name: &str| map.as_ref().and_then(|m| m.get(name)).map(|v| v.as_bool());
    let word = |b: bool| if b { "true" } else { "false" };
    let Some(Some(broker)) = flag("broker_tools") else { return chat_error(StatusCode::BAD_REQUEST, "broker_tools must be true or false") };
    let mut args = vec![format!("broker_tools={}", word(broker))];
    match flag("allow_free_private") {
        None => {}
        Some(Some(free)) => args.push(format!("allow_free_private={}", word(free))),
        Some(None) => return chat_error(StatusCode::BAD_REQUEST, "allow_free_private must be true or false"),
    }
    match flag("always_use_model") {
        None => {}
        Some(Some(always)) => args.push(format!("always_use_model={}", word(always))),
        Some(None) => return chat_error(StatusCode::BAD_REQUEST, "always_use_model must be true or false"),
    }
    match state.models.ask(HelperOp::ChatSettingsSet, args).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

const CONTAINED_NEEDS_ACK: &str = "Codex and Gemini CLI need the warning in Connections ticked first (the acknowledgement is stored by Athena, not sent with a request)";

/// The helper's `name=value` words for a model settings body, or why the body is refused. Every name is checked against the fixed lists here, so nothing else reaches the helper.
fn models_settings_args(body: &[u8]) -> Result<Vec<String>, &'static str> {
    use crate::models::{agent_ok, provider_ok};
    const SHAPE: &str = "the body must be JSON with enabled (names to true or false), order (provider names), agent (a name or null) and judge_other_family";
    let map = json_object(body).ok_or(SHAPE)?;
    let enabled = map.get("enabled").and_then(|v| v.as_object()).ok_or(SHAPE)?;
    let order = map.get("order").and_then(|v| v.as_array()).ok_or(SHAPE)?;
    let judge = map.get("judge_other_family").and_then(|v| v.as_bool()).ok_or(SHAPE)?;
    let acknowledged = match map.get("acknowledged") {
        None => false,
        Some(v) => v.as_bool().ok_or(SHAPE)?,
    };
    let mut args = Vec::new();
    for (name, on) in enabled {
        if !(provider_ok(name) || agent_ok(name)) {
            return Err("unknown provider or agent");
        }
        args.push(format!("{}={name}", if on.as_bool().ok_or(SHAPE)? { "enable" } else { "disable" }));
    }
    let mut ranked: Vec<&str> = Vec::new();
    for name in order {
        match name.as_str() {
            Some(n) if provider_ok(n) && !ranked.contains(&n) => ranked.push(n),
            _ => return Err("unknown provider or agent"),
        }
    }
    args.push(format!("order={}", ranked.join(",")));
    args.push(match map.get("agent") {
        Some(serde_json::Value::Null) => "agent=none".to_string(),
        Some(serde_json::Value::String(n)) if agent_ok(n) => format!("agent={n}"),
        _ => return Err("unknown provider or agent"),
    });
    args.push(format!("judge_other_family={judge}"));
    if acknowledged {
        args.push("acknowledged=true".into());
    }
    Ok(args)
}

/// The contained agents whose row in the connections status says `acknowledged == true`: what the helper reads from its stored acknowledgement. Nothing a request says counts, and a status that cannot be had is the helper's fault shown as it is.
async fn acknowledged_contained_agents(state: &AppState) -> Result<Vec<String>, Response> {
    match state.models.ask(HelperOp::ConnectionsStatus, Vec::new()).await {
        Ok(data) => Ok(data["agents"].as_array().map(|rows| rows.iter().filter(|r| r["acknowledged"] == true).filter_map(|r| r["name"].as_str()).filter(|n| crate::models::contained_ok(n)).map(str::to_string).collect()).unwrap_or_default()),
        Err(fault) => Err(chat_fault(fault, StatusCode::BAD_GATEWAY)),
    }
}

async fn models_settings_put(State(state): State<AppState>, body: Bytes) -> Response {
    let args = match models_settings_args(&body) {
        Ok(args) => args,
        Err(error) => return models_bad_request(error.into()),
    };
    // a contained agent is switched on only with its acknowledgement stored (the body's `acknowledged` is Claude Code's and is no substitute): read the status first, once
    if args.iter().filter_map(|a| a.strip_prefix("enable=")).any(crate::models::contained_ok) {
        let acknowledged = match acknowledged_contained_agents(&state).await {
            Ok(names) => names,
            Err(response) => return response,
        };
        if args.iter().filter_map(|a| a.strip_prefix("enable=")).any(|n| crate::models::contained_ok(n) && !acknowledged.iter().any(|a| a == n)) {
            return models_bad_request(CONTAINED_NEEDS_ACK.into());
        }
    }
    match state.models.ask(HelperOp::ModelsSettingsSave, args).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

/// The helper's words for the three role picks, in the fixed order specialist, judge, chat: `<role>.route=`, `<role>.model=` and `<role>.fallback=` for each, nine in all. A role sent as null is Automatic: its route is `none`,
/// and its model `none` and fallback `true` are ignored by the helper. Every field is checked here, and a refusal is fixed text that never repeats the body.
fn picks_args(body: &[u8]) -> Result<Vec<String>, &'static str> {
    use crate::models::{model_id_ok, route_ok, PICK_ROLES};
    const SHAPE: &str = "the body must be JSON with specialist, judge and chat, each null or {route, model, fallback}";
    const ROUTE: &str = "That route is not one this program knows.";
    const MODEL: &str = "A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit.";
    let map = json_object(body).ok_or(SHAPE)?;
    if map.len() != PICK_ROLES.len() || PICK_ROLES.iter().any(|role| !map.contains_key(*role)) {
        return Err(SHAPE);
    }
    let mut args = Vec::with_capacity(3 * PICK_ROLES.len());
    for role in PICK_ROLES {
        match &map[role] {
            serde_json::Value::Null => args.extend([format!("{role}.route=none"), format!("{role}.model=none"), format!("{role}.fallback=true")]),
            serde_json::Value::Object(pick) => {
                if pick.len() != 3 {
                    return Err(SHAPE);
                }
                let (Some(route), Some(model), Some(fallback)) = (pick.get("route").and_then(|v| v.as_str()), pick.get("model").and_then(|v| v.as_str()), pick.get("fallback").and_then(|v| v.as_bool())) else {
                    return Err(SHAPE);
                };
                if !route_ok(route) {
                    return Err(ROUTE);
                }
                if !model_id_ok(model) {
                    return Err(MODEL);
                }
                args.extend([format!("{role}.route={route}"), format!("{role}.model={model}"), format!("{role}.fallback={fallback}")]);
            }
            _ => return Err(SHAPE),
        }
    }
    Ok(args)
}

/// The helper's words for an other API: `id=`, `label=`, `base_url=` and one `model=` for each of 1 to 8 model ids (at most 11). Shapes only; the address rules and the count of connections are Python's.
fn custom_args(id: &str, body: &[u8]) -> Result<Vec<String>, &'static str> {
    use crate::models::{base_url_refusal, label_ok, model_id_ok, CUSTOM_MODELS_MAX};
    const SHAPE: &str = "the body must be JSON with label, base_url and models (a list of model ids)";
    const LABEL: &str = "A label is 1 to 40 characters with no control characters.";
    const MODEL: &str = "A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit.";
    const COUNT: &str = "A connection lists 1 to 8 model ids.";
    if let Some(why) = crate::models::custom_id_refusal(id) {
        return Err(why);
    }
    let map = json_object(body).ok_or(SHAPE)?;
    if map.len() != 3 {
        return Err(SHAPE);
    }
    let (Some(label), Some(base_url), Some(models)) = (map.get("label").and_then(|v| v.as_str()), map.get("base_url").and_then(|v| v.as_str()), map.get("models").and_then(|v| v.as_array())) else {
        return Err(SHAPE);
    };
    if !label_ok(label) {
        return Err(LABEL);
    }
    if let Some(why) = base_url_refusal(base_url) {
        return Err(why);
    }
    if !(1..=CUSTOM_MODELS_MAX).contains(&models.len()) {
        return Err(COUNT);
    }
    let mut args = vec![format!("id={id}"), format!("label={label}"), format!("base_url={base_url}")];
    for model in models {
        match model.as_str() {
            Some(m) if model_id_ok(m) => args.push(format!("model={m}")),
            _ => return Err(MODEL),
        }
    }
    Ok(args)
}

/// The model picker's view: every route with its models and state, the picks, the other APIs. Nothing is cached and no model is called.
async fn models_picker_get(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::ModelsPicker, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_GATEWAY),
    }
}

async fn models_picks_put(State(state): State<AppState>, body: Bytes) -> Response {
    let args = match picks_args(&body) {
        Ok(args) => args,
        Err(error) => return models_bad_request(error.into()),
    };
    match state.models.ask(HelperOp::ModelsPicksSave, args).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

async fn models_custom_put(State(state): State<AppState>, Path(id): Path<String>, body: Bytes) -> Response {
    let args = match custom_args(&id, &body) {
        Ok(args) => args,
        Err(error) => return models_bad_request(error.into()),
    };
    match state.models.ask(HelperOp::ModelsCustomSave, args).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

async fn models_custom_delete(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    if let Some(why) = crate::models::custom_id_refusal(&id) {
        return models_bad_request(why.into());
    }
    match state.models.ask(HelperOp::ModelsCustomDelete, vec![format!("id={id}")]).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

/// Store the key of an other API. Read by hand like `models_key_put`: a JSON extractor's refusal quotes what it could not take, which here is a key. The answer is 204 and holds nothing.
async fn models_custom_key_put(State(state): State<AppState>, Path(id): Path<String>, body: Bytes) -> Response {
    use crate::models::{custom_id_refusal, key_shape_ok};
    if let Some(why) = custom_id_refusal(&id) {
        return models_bad_request(why.into());
    }
    let map = json_object(&body);
    let Some(value) = map.as_ref().and_then(|m| m.get("value")).and_then(|v| v.as_str()) else {
        return models_bad_request("the body must be JSON with the key as the text field value".into());
    };
    if !key_shape_ok(value) {
        return models_bad_request("a key is one word of 1 to 256 ASCII characters".into());
    }
    match state.models.ask(HelperOp::ModelsCustomKeySet, vec![format!("id={id}"), value.to_string()]).await {
        Ok(_) => StatusCode::NO_CONTENT.into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

async fn models_custom_key_delete(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    if let Some(why) = crate::models::custom_id_refusal(&id) {
        return models_bad_request(why.into());
    }
    match state.models.ask(HelperOp::ModelsCustomKeyDelete, vec![format!("id={id}")]).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_REQUEST),
    }
}

async fn models_check_post(State(state): State<AppState>, body: Bytes) -> Response {
    use crate::models::CheckStart;
    let map = json_object(&body);
    let Some(agent) = map.as_ref().and_then(|m| m.get("agent").and_then(|a| a.as_str().map(str::to_string))) else { return models_bad_request("the body must be JSON with the agent".into()) };
    if !crate::models::agent_ok(&agent) {
        return models_bad_request("unknown agent".into());
    }
    let probe = match map.as_ref().and_then(|m| m.get("probe")) {
        None => false,
        Some(v) => match v.as_bool() {
            Some(b) => b,
            None => return models_bad_request("probe must be true or false".into()),
        },
    };
    let contained = crate::models::contained_ok(&agent);
    if probe && !contained {
        return models_bad_request("the sandbox probe is only for Codex and Gemini CLI".into());
    }
    // a contained agent is checked only with its stored acknowledgement; whatever `acknowledged` the body holds is ignored
    if contained {
        match acknowledged_contained_agents(&state).await {
            Ok(names) if names.iter().any(|n| *n == agent) => {}
            Ok(_) => return models_bad_request(CONTAINED_NEEDS_ACK.into()),
            Err(response) => return response,
        }
    }
    let acknowledged = if contained {
        true // the stored acknowledgement was read above
    } else {
        match map.as_ref().and_then(|m| m.get("acknowledged")) {
            None => false,
            Some(v) => match v.as_bool() {
                Some(b) => b,
                None => return models_bad_request("acknowledged must be true or false".into()),
            },
        }
    };
    // a check sends a prompt on the person's own subscription: it needs the vendor-terms warning accepted, unless the agent is already switched on (it was accepted then). Checked here, not only by the page.
    if !acknowledged {
        let on = match state.models.status().await {
            Ok(data) => data["agents"].as_array().is_some_and(|rows| rows.iter().any(|r| r["name"] == agent.as_str() && r["enabled"] == true)),
            Err(fault) => return chat_fault(fault, StatusCode::BAD_GATEWAY),
        };
        if !on {
            return models_bad_request("accept the vendor-terms warning before a check: it sends one prompt on your own subscription (send acknowledged=true)".into());
        }
    }
    match state.models_check.start_with(&agent, probe) {
        Ok(()) => (StatusCode::ACCEPTED, Json(state.models_check.status())).into_response(),
        Err(CheckStart::BadRequest) => models_bad_request("unknown agent".into()),
        Err(CheckStart::Busy(running)) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "a check is running", "agent": running}))).into_response(),
    }
}

async fn models_check_get(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.models_check.status())
}

const REFRESH_BODY_TEXT: &str = "the body must be JSON with routes: \"all\", or a list of 1 to 12 different route names";

/// Ask for the detected model lists of some routes, or of all, to be fetched again. It sends no prompt; the answer is the job's status.
async fn models_refresh_post(State(state): State<AppState>, body: Bytes) -> Response {
    use crate::models::RefreshStart;
    let map = json_object(&body);
    let routes = match map.as_ref().and_then(|m| m.get("routes")) {
        Some(serde_json::Value::String(all)) if all == "all" => None,
        Some(serde_json::Value::Array(list)) => match list.iter().map(|r| r.as_str().map(str::to_string)).collect::<Option<Vec<_>>>() {
            Some(names) => Some(names),
            None => return models_bad_request(REFRESH_BODY_TEXT.into()),
        },
        _ => return models_bad_request(REFRESH_BODY_TEXT.into()),
    };
    match state.models_refresh.start(routes) {
        Ok(()) => (StatusCode::ACCEPTED, Json(state.models_refresh.status())).into_response(),
        Err(RefreshStart::BadRequest) => models_bad_request(REFRESH_BODY_TEXT.into()),
        Err(RefreshStart::Busy(running)) => (StatusCode::CONFLICT, Json(serde_json::json!({"error": "a refresh is running", "routes": running}))).into_response(),
    }
}

async fn models_refresh_get(State(state): State<AppState>) -> Json<serde_json::Value> {
    Json(state.models_refresh.status())
}

/// The answer to a refused or unavailable Connections operation. `bad` is the status for the helper's own refusal (502 for a read, 400 for something the person asked to be done). An operation that
/// `changes` something (a sign-in window, a pending sign-in) whose request was sent and not answered says `may_have_run`; the three reasons that mean nothing was sent do not.
fn connections_fault(fault: crate::models::Fault, bad: StatusCode, changes: bool) -> Response {
    use crate::models::Fault;
    match fault {
        Fault::Refused { error, hint } => (bad, Json(serde_json::json!({"error": error, "hint": hint}))).into_response(),
        Fault::Store { error, hint } => models_store_fault(error, hint),
        Fault::Unavailable(reason) => {
            let may_have_run = changes && !matches!(reason, "queue_full" | "held" | "helper_failed");
            (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the connections could not be reached now", "reason": reason, "may_have_run": may_have_run}))).into_response()
        }
    }
}

/// Each provider and coding agent with its state, the models usable now and the notes. Nothing of a key or a token is in it.
async fn connections_get(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::ConnectionsStatus, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => connections_fault(fault, StatusCode::BAD_GATEWAY, false),
    }
}

/// The brokers and the names of the settings each needs, with whether each is set (never a value).
async fn broker_guide_get(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::BrokerGuide, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => connections_fault(fault, StatusCode::BAD_GATEWAY, false),
    }
}

/// Open a coding agent's own sign-in in its own window. The name is checked here against the fixed list before anything else; one window per agent per 30 s.
async fn agent_login_post(State(state): State<AppState>, Path(name): Path<String>) -> Response {
    if !crate::models::agent_ok(&name) {
        return chat_error(StatusCode::BAD_REQUEST, "unknown agent");
    }
    if !state.models.login_gate().try_start(&name, std::time::Instant::now()) {
        return chat_error(StatusCode::TOO_MANY_REQUESTS, "a sign-in window was opened for this agent less than 30 seconds ago");
    }
    match state.models.ask(HelperOp::AgentLogin, vec![name.clone()]).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => {
            // the helper said no and opened nothing: the window is given back, so the person can try again after doing what it said
            if matches!(fault, crate::models::Fault::Refused { .. }) {
                state.models.login_gate().forget(&name);
            }
            connections_fault(fault, StatusCode::BAD_REQUEST, true)
        }
    }
}

/// Store that the person ticked the warning of a contained agent. The name and the version are checked here against the fixed lists (`models::ACK_VERSIONS`) before the helper is asked: nothing else reaches it.
async fn agent_ack_put(State(state): State<AppState>, Path(name): Path<String>, body: Bytes) -> Response {
    use crate::models::{ack_version_ok, contained_ok};
    if !contained_ok(&name) {
        return chat_error(StatusCode::BAD_REQUEST, "only Codex and Gemini CLI are acknowledged");
    }
    let map = json_object(&body);
    let Some(version) = map.as_ref().filter(|m| m.len() == 1).and_then(|m| m.get("version")).and_then(|v| v.as_str()) else {
        return chat_error(StatusCode::BAD_REQUEST, "the body must be JSON with only the version of the text that was shown");
    };
    if !ack_version_ok(&name, version) {
        return chat_error(StatusCode::BAD_REQUEST, "that is not the version of the text now in this program; reload the page");
    }
    match state.models.ask(HelperOp::AgentAckSet, vec![name.clone(), version.to_string()]).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => connections_fault(fault, StatusCode::BAD_REQUEST, true),
    }
}

/// Withdraw the acknowledgement. The helper does the rest in its order: the acknowledgement first, then the agent switched off, its check forgotten and the picks naming it cleared.
async fn agent_ack_delete(State(state): State<AppState>, Path(name): Path<String>) -> Response {
    if !crate::models::contained_ok(&name) {
        return chat_error(StatusCode::BAD_REQUEST, "only Codex and Gemini CLI are acknowledged");
    }
    match state.models.ask(HelperOp::AgentAckDelete, vec![name]).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => connections_fault(fault, StatusCode::BAD_REQUEST, true),
    }
}

/// What a sign-in address from the helper must start with: OpenRouter's own page, nothing else is opened for the person.
const OPENROUTER_AUTH: &str = "https://openrouter.ai/auth?";

/// The OAuth `state`: 32 random bytes as 64 lowercase hex characters.
pub fn oauth_state_ok(state: &str) -> bool {
    state.len() == 64 && state.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// The OAuth `code`: 1 to 256 of `[A-Za-z0-9._~-]`, so nothing in it is markup, a path or a command.
pub fn oauth_code_ok(code: &str) -> bool {
    (1..=256).contains(&code.len()) && code.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'~' | b'-'))
}

/// Begin the OpenRouter sign-in. The browser comes back to this server as `localhost`, the one name OpenRouter's page documents for a callback; the server listens on 127.0.0.1 only and its Host check accepts both names.
/// Only the address is passed on, and only when it is OpenRouter's.
async fn oauth_start_post(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::OauthStart, vec![format!("http://localhost:{}", state.port)]).await {
        Ok(data) => match data["url"].as_str().filter(|url| url.starts_with(OPENROUTER_AUTH)) {
            Some(url) => Json(serde_json::json!({"url": url})).into_response(),
            None => chat_error(StatusCode::BAD_GATEWAY, "the sign-in address was not OpenRouter's"),
        },
        Err(fault) => connections_fault(fault, StatusCode::BAD_GATEWAY, true),
    }
}

const CALLBACK_CONNECTED: &str = "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Athena</title></head><body><p>OpenRouter is connected. You can close this tab and go back to Athena.</p></body></html>";
const CALLBACK_FAILED: &str = "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Athena</title></head><body><p>OpenRouter was not connected. Close this tab, go back to Athena and press Connect again.</p></body></html>";

/// The page OpenRouter's redirect lands on: fixed HTML, nothing from the request or from the helper in it, no script, nothing to load or frame.
fn callback_page(connected: bool) -> Response {
    let (status, body) = if connected { (StatusCode::OK, CALLBACK_CONNECTED) } else { (StatusCode::BAD_REQUEST, CALLBACK_FAILED) };
    (
        status,
        [
            ("content-type", "text/html; charset=utf-8"),
            ("content-security-policy", "default-src 'none'; frame-ancestors 'none'"),
            ("cache-control", "no-store"),
            ("referrer-policy", "no-referrer"),
        ],
        body,
    )
        .into_response()
}

/// The value of the one `code` parameter of a query; none when it is absent or given twice.
fn callback_code(query: &str) -> Option<&str> {
    let mut found = None;
    for pair in query.split('&') {
        let (key, value) = pair.split_once('=').unwrap_or((pair, ""));
        if key == "code" && found.replace(value).is_some() {
            return None;
        }
    }
    found
}

/// `GET /oauth/openrouter/callback/:state?code=...`, outside `/api/` (a browser coming back from another site has no launch token): `guard` checks the Host. The state and the code are checked for their
/// shape before the helper sees them; the helper checks the state against the one flow it holds and spends it. The request is read by hand, so no refusal of an extractor can quote it. The answer never repeats it.
async fn oauth_callback(State(state): State<AppState>, request: Request) -> Response {
    if request.method() != Method::GET {
        return StatusCode::METHOD_NOT_ALLOWED.into_response(); // a HEAD or a link preview must not spend the code
    }
    let uri = request.uri();
    let sign_in_state = uri.path().strip_prefix("/oauth/openrouter/callback/").filter(|s| oauth_state_ok(s));
    let code = uri.query().and_then(callback_code).filter(|c| oauth_code_ok(c));
    let (Some(sign_in_state), Some(code)) = (sign_in_state, code) else { return callback_page(false) };
    match state.models.ask(HelperOp::OauthFinish, vec![sign_in_state.to_string(), code.to_string()]).await {
        Ok(_) => callback_page(true),
        Err(crate::models::Fault::Unavailable(_)) => {
            let mut page = callback_page(false);
            *page.status_mut() = StatusCode::SERVICE_UNAVAILABLE;
            page
        }
        Err(_) => callback_page(false),
    }
}

async fn api_setup(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::SetupStatus, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => chat_fault(fault, StatusCode::BAD_GATEWAY),
    }
}

/// The answer to a refused or unavailable jobs operation. `bad` is the status for the helper's own refusal: 502 for a read, 400 for a change the caller asked for. A request that was sent and
/// whose answer was lost says `may_have_run`: the switch may be changed, or the job started. For a request that changes something (`changes`) that is so for every reason except the three that mean
/// nothing was sent: the queue was full, every helper was held, or the helper never started. An expired, cancelled or unconfirmed request had been sent. A read never changes anything.
fn jobs_fault(fault: crate::models::Fault, bad: StatusCode, changes: bool) -> Response {
    use crate::models::Fault;
    match fault {
        Fault::Refused { error, hint } => (bad, Json(serde_json::json!({"error": error, "hint": hint}))).into_response(),
        Fault::Store { error, hint } => models_store_fault(error, hint),
        Fault::Unavailable(reason) => {
            let may_have_run = changes && !matches!(reason, "queue_full" | "held" | "helper_failed");
            (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({"error": "the jobs could not be reached now", "reason": reason, "may_have_run": may_have_run}))).into_response()
        }
    }
}

/// The jobs panel's one view: every job's switch, gap, last run and last error, the supervisor, the schedule and the last checks.
async fn jobs_table(State(state): State<AppState>) -> Response {
    match state.models.ask(HelperOp::JobsView, Vec::new()).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => jobs_fault(fault, StatusCode::BAD_GATEWAY, false),
    }
}

/// `table` is not a job: this keeps a change addressed to it a plain refusal (the static route above is the one that serves the view).
async fn jobs_table_put() -> Response {
    chat_error(StatusCode::BAD_REQUEST, "unknown job")
}

async fn jobs_put(State(state): State<AppState>, Path(name): Path<String>, body: Bytes) -> Response {
    if !crate::jobs::job_ok(&name) {
        return chat_error(StatusCode::BAD_REQUEST, "unknown job");
    }
    let args = match crate::jobs::jobs_set_args(&name, &body) {
        Ok(args) => args,
        Err(error) => return chat_error(StatusCode::BAD_REQUEST, error),
    };
    match state.models.ask(HelperOp::JobsSet, args).await {
        Ok(data) => Json(data).into_response(),
        Err(fault) => jobs_fault(fault, StatusCode::BAD_REQUEST, true),
    }
}

async fn jobs_run_post(State(state): State<AppState>, Path(name): Path<String>) -> Response {
    if !crate::jobs::job_ok(&name) {
        return chat_error(StatusCode::BAD_REQUEST, "unknown job");
    }
    match state.models.ask(HelperOp::JobsRun, vec![format!("name={name}")]).await {
        Ok(data) if data["started"] == true => (StatusCode::ACCEPTED, Json(serde_json::json!({"started": true, "pid": data["pid"]}))).into_response(),
        Ok(data) if data["started"] == false && data["refused"].is_string() => (
            StatusCode::CONFLICT,
            Json(serde_json::json!({"error": data["refused"], "lock": data["lock"], "holder_pid": data["holder_pid"], "holder_job": data["holder_job"]})),
        )
            .into_response(),
        Ok(_) => jobs_fault(crate::models::Fault::Unavailable("bad_reply"), StatusCode::BAD_REQUEST, true), // an answer that is neither started nor a refusal: the job may have started
        Err(fault) => jobs_fault(fault, StatusCode::BAD_REQUEST, true),
    }
}

async fn ws_upgrade(State(state): State<AppState>, upgrade: WebSocketUpgrade) -> Response {
    upgrade.on_upgrade(move |socket| client_loop(socket, state))
}

fn unix_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

async fn client_loop(mut socket: WebSocket, state: AppState) {
    let hub = state.hub.clone();
    let id = hub.register_client();
    let mut status = state.status.subscribe();
    let hello = serde_json::json!({"type": "hello", "server_ms": unix_ms()}).to_string();
    let mut first = status_json(&status.borrow_and_update());
    first["type"] = "status".into();
    if socket.send(Message::Text(hello.into())).await.is_err() || socket.send(Message::Text(first.to_string().into())).await.is_err() {
        hub.drop_client(id);
        return;
    }
    let mut tick = interval(FRAME_INTERVAL);
    tick.set_missed_tick_behavior(MissedTickBehavior::Skip);
    // the futures and options this page named on its socket: each change is pushed with the share quotes, and the wants are renewed while the page holds them
    let mut deriv_keys: Vec<crate::deriv_quotes::Key> = Vec::new();
    let mut deriv_sent: std::collections::HashMap<crate::deriv_quotes::Key, u64> = std::collections::HashMap::new();
    let mut renewed = std::time::Instant::now();
    loop {
        tokio::select! {
            _ = tick.tick() => {
                if let Some(frame) = hub.frame(id) {
                    if socket.send(Message::Text(frame.json().into())).await.is_err() { break; }
                }
                if !deriv_keys.is_empty() && state.live_derivs && matches!(*state.status.borrow(), FeedStatus::On) {
                    if renewed.elapsed() >= DERIV_RENEW {
                        state.deriv_quotes.want(&deriv_keys, std::time::Instant::now());
                        renewed = std::time::Instant::now();
                    }
                    let rows = state.deriv_quotes.changed(&deriv_keys, &mut deriv_sent);
                    if !rows.is_empty() {
                        let text = serde_json::json!({"type": "d", "sm": unix_ms(), "d": rows}).to_string();
                        if socket.send(Message::Text(text.into())).await.is_err() { break; }
                    }
                }
            }
            changed = status.changed() => {
                if changed.is_err() { break; }
                let mut v = status_json(&status.borrow_and_update());
                v["type"] = "status".into();
                if socket.send(Message::Text(v.to_string().into())).await.is_err() { break; }
            }
            incoming = socket.recv() => match incoming {
                Some(Ok(Message::Text(text))) => {
                    if let Ok(v) = serde_json::from_str::<serde_json::Value>(text.as_str()) {
                        if v.get("type").and_then(|t| t.as_str()) == Some("watch") {
                            let symbols: Vec<String> = v.get("symbols").and_then(|s| s.as_array())
                                .map(|a| a.iter().filter_map(|s| s.as_str().map(String::from)).take(200).collect()).unwrap_or_default();
                            hub.watch(id, &symbols);
                        } else if v.get("type").and_then(|t| t.as_str()) == Some("derivs") {
                            // a list the server cannot read names nothing: the page keeps polling the quotes route, as before
                            let keys = crate::deriv_quotes::parse_socket_keys(v.get("keys").and_then(|k| k.as_str()).unwrap_or("")).unwrap_or_default();
                            deriv_sent.retain(|k, _| keys.contains(k));
                            state.deriv_quotes.want(&keys, std::time::Instant::now());
                            renewed = std::time::Instant::now();
                            deriv_keys = keys;
                        }
                    }
                }
                Some(Ok(Message::Close(_))) | None | Some(Err(_)) => break,
                Some(Ok(_)) => {}
            }
        }
    }
    hub.drop_client(id);
}

pub fn router(state: AppState) -> Router {
    Router::new()
        .route("/", get(index_page))
        .route("/index.html", get(index_page))
        .route("/ws", get(ws_upgrade))
        .route("/api/status", get(api_status))
        .route("/api/jobs", get(api_jobs))
        .route("/api/bars", get(api_bars))
        .route("/api/data-source", get(api_data_source))
        .route("/api/analysis", get(api_analysis))
        .route("/api/known", get(api_known))
        .route("/api/screen", get(api_screen))
        .route("/api/calendar", get(api_calendar))
        .route("/api/derivs/underlyings", get(api_derivs_underlyings))
        .route("/api/derivs/expiries", get(api_derivs_expiries))
        .route("/api/derivs/chain", get(api_derivs_chain))
        .route("/api/derivs/futures", get(api_derivs_futures))
        .route("/api/derivs/quotes", get(api_derivs_quotes))
        .route("/api/indices", get(api_indices))
        .route("/api/search", get(api_search))
        .route("/api/watchlists", get(watchlists_get).put(watchlists_put))
        .route("/api/screens", get(screens_get).put(screens_put))
        .route("/api/formulas", get(formulas_get).put(formulas_put))
        .route("/api/strategies", get(strategies_get).put(strategies_put))
        .route("/api/pyind", get(pyind_list))
        .route("/api/pyind/enable", axum::routing::put(pyind_enable))
        .route("/api/pyind/disable", axum::routing::put(pyind_disable))
        // the route takes the bars the runner is allowed (4 MB, with room for the file name), not axum's 2 MB default for a JSON body
        .route("/api/pyind/run", axum::routing::post(pyind_run).layer(axum::extract::DefaultBodyLimit::max(crate::pyind::MAX_BODY + 64 * 1024)))
        .route("/api/drawings/:symbol", get(drawings_get).put(drawings_put))
        .route("/api/analyse", axum::routing::post(api_analyse))
        .route("/api/backtest", axum::routing::post(api_backtest).layer(axum::extract::DefaultBodyLimit::max(crate::analyse_worker::MAX_STRATEGY_BYTES + 16 * 1024)))
        .route("/api/work", get(api_work))
        .route("/api/work/resolve", axum::routing::post(api_work_resolve))
        .route("/api/fund-status", get(api_fund_status))
        .route("/api/fund-fetch", get(fund_fetch_status))
        .route("/api/fund-fetch/:symbol", axum::routing::post(fund_fetch_start))
        .route("/api/fund/:symbol", get(api_fund))
        .route("/api/valuation/:symbol", get(api_valuation))
        .route("/api/flow/board", get(api_flow_board))
        .route("/api/portfolio", get(api_portfolio))
        .route("/api/models/status", get(api_models_status))
        .route("/api/models/keys/:provider", axum::routing::put(models_key_put).delete(models_key_delete).layer(axum::extract::DefaultBodyLimit::max(KEY_BODY_MAX)))
        .route("/api/models/settings", axum::routing::put(models_settings_put).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/models/picker", get(models_picker_get))
        .route("/api/models/picks", axum::routing::put(models_picks_put).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/models/custom/:id", axum::routing::put(models_custom_put).delete(models_custom_delete).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/models/custom/:id/key", axum::routing::put(models_custom_key_put).delete(models_custom_key_delete).layer(axum::extract::DefaultBodyLimit::max(KEY_BODY_MAX)))
        .route("/api/models/check", get(models_check_get).post(models_check_post).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/models/refresh", get(models_refresh_get).post(models_refresh_post).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/connections", get(connections_get))
        .route("/api/brokers/guide", get(broker_guide_get))
        .route("/api/models/agents/:name/login", axum::routing::post(agent_login_post).layer(axum::extract::DefaultBodyLimit::max(1024)))
        .route("/api/models/agents/:name/ack", axum::routing::put(agent_ack_put).delete(agent_ack_delete).layer(axum::extract::DefaultBodyLimit::max(crate::models::ACK_BODY_MAX)))
        .route("/api/models/oauth/openrouter", axum::routing::post(oauth_start_post).layer(axum::extract::DefaultBodyLimit::max(1024)))
        .route("/oauth/openrouter/callback/:state", get(oauth_callback))
        .route("/api/setup", get(api_setup))
        .route("/api/jobs/table", get(jobs_table).put(jobs_table_put))
        .route("/api/jobs/:name", axum::routing::put(jobs_put).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/jobs/:name/run", axum::routing::post(jobs_run_post).layer(axum::extract::DefaultBodyLimit::max(1024)))
        .route("/api/chat", axum::routing::post(chat_post).layer(axum::extract::DefaultBodyLimit::max(CHAT_BODY_MAX)))
        .route("/api/chat/job", get(chat_job_status))
        .route("/api/chat/confirm", axum::routing::post(chat_confirm).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/chat/history", get(chat_history_get).delete(chat_history_delete))
        .route("/api/chat/settings", get(chat_settings_get).put(chat_settings_put).layer(axum::extract::DefaultBodyLimit::max(SETTINGS_BODY_MAX)))
        .route("/api/chart/explain", axum::routing::post(api_chart_explain))
        .route("/api/sentiment/:symbol", get(api_sentiment))
        .route("/api/ipo", get(api_ipo))
        .route("/api/forensic", get(forensic_status).post(forensic_start))
        .route("/api/notebook", get(notebook_get).put(notebook_put))
        .route("/api/fund/:symbol/export", get(api_fund_export))
        .route("/api/verdict-job", get(verdict_status))
        .route("/api/verdict/:symbol", axum::routing::post(verdict_start))
        .route("/api/layouts", get(layouts_list))
        .route("/api/layouts/:name", get(layouts_get).put(layouts_put).delete(layouts_delete))
        .fallback_service(ServeDir::new(state.web_dir.clone()))
        .layer(middleware::from_fn_with_state(state.clone(), guard))
        .with_state(state)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fake::run_fake;
    use futures_util::{SinkExt, StreamExt};
    use tokio::net::TcpListener;
    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    use tokio_tungstenite::tungstenite::Message as WsMessage;
    use tokio_util::sync::CancellationToken;

    #[test]
    fn origin_and_host_tables() {
        assert!(origin_ok(Some("http://127.0.0.1:8700"), 8700));
        assert!(origin_ok(Some("http://localhost:8700"), 8700));
        assert!(!origin_ok(Some("http://evil.test"), 8700));
        assert!(!origin_ok(Some("http://127.0.0.1:9999"), 8700));
        assert!(!origin_ok(None, 8700));
    }

    #[test]
    fn a_request_with_no_origin_is_accepted_only_if_it_is_not_from_another_site() {
        assert!(fetch_site_ok(None) && fetch_site_ok(Some("same-origin")) && fetch_site_ok(Some("none")));
        assert!(!fetch_site_ok(Some("cross-site")) && !fetch_site_ok(Some("same-site")));
    }

    #[test]
    fn a_symbol_never_starts_like_a_command_line_flag() {
        for good in ["SBIN", "M&M", "NIFTY 50", "^NSEI", "BAJAJ-AUTO", "3MINDIA"] {
            assert!(symbol_ok(good), "{good}");
        }
        for bad in ["", "-h", "--version", " X", "A;B", "../x"] {
            assert!(!symbol_ok(bad), "{bad}");
        }
        assert!(host_ok(Some("127.0.0.1:8700"), 8700));
        assert!(host_ok(Some("localhost:8700"), 8700));
        assert!(!host_ok(Some("evil.test:8700"), 8700));
        assert!(!host_ok(None, 8700));
    }

    const TEST_TOKEN: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    const TEST_OPEN_KEY: &str = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210";

    const PAGE: &str = "<!doctype html><html><head><title>t</title></head><body>page</body></html>";

    fn with_token(r: reqwest::RequestBuilder) -> reqwest::RequestBuilder {
        r.header(TOKEN_HEADER, TEST_TOKEN)
    }

    fn token_headers() -> HeaderMap {
        HeaderMap::from_iter([(axum::http::HeaderName::from_static(TOKEN_HEADER), axum::http::HeaderValue::from_static(TEST_TOKEN))])
    }

    /// The cookie a browser holds after it opened the launcher's link.
    fn open_cookie(port: u16) -> String {
        format!("athena_open_{port}={TEST_OPEN_KEY}")
    }

    /// A client that shows each redirect instead of following it.
    fn unfollowing() -> reqwest::Client {
        reqwest::Client::builder().redirect(reqwest::redirect::Policy::none()).build().unwrap()
    }

    /// The page as the browser that opened the launcher's link asks for it.
    async fn opened(port: u16, path: &str) -> reqwest::Response {
        reqwest::Client::new().get(format!("http://127.0.0.1:{port}{path}")).header("cookie", open_cookie(port)).send().await.unwrap()
    }

    /// The page's own client: every request carries the token.
    fn client() -> reqwest::Client {
        reqwest::Client::builder().default_headers(token_headers()).build().unwrap()
    }

    async fn start() -> (u16, AppState, CancellationToken) {
        start_with(false).await
    }

    async fn start_with(live_derivs: bool) -> (u16, AppState, CancellationToken) {
        start_in(PathBuf::from("no/such.duckdb"), live_derivs).await
    }

    async fn start_in(warehouse: PathBuf, live_derivs: bool) -> (u16, AppState, CancellationToken) {
        start_custom(warehouse, live_derivs, Arc::new(|_s| Box::pin(async { None }))).await
    }

    /// As `start_in`, with the function that stands in for the Python helper's adjusted history (what it returns, and the provenance it reports, is the test's to choose).
    async fn start_custom(warehouse: PathBuf, live_derivs: bool, adjust: crate::bars::AdjustFetcher) -> (u16, AppState, CancellationToken) {
        start_full(warehouse, live_derivs, adjust, Arc::new(crate::analyse_worker::AnalyseWorker::new(vec!["no-such-program-xyz".into()]))).await
    }

    /// As `start_custom`, with the analysis worker the test chooses (a stand-in child that is slow, for instance).
    async fn start_full(warehouse: PathBuf, live_derivs: bool, adjust: crate::bars::AdjustFetcher, analyse: Arc<crate::analyse_worker::AnalyseWorker>) -> (u16, AppState, CancellationToken) {
        // the portfolio's helper is one that cannot start, unless a test says otherwise (`start_portfolio`)
        let portfolio = crate::portfolio::PortfolioCache::new(Arc::new(|| Box::pin(async { crate::helper::HelperResult::Failed("start_failed") })));
        start_all(warehouse, live_derivs, adjust, analyse, portfolio, no_models()).await
    }

    /// Model settings whose helper cannot start, for the tests that do not ask for them.
    fn no_models() -> Arc<crate::models::ModelsAdmin> {
        crate::models::ModelsAdmin::new(Arc::new(|_op, _args| Box::pin(async { HelperResult::Failed("start_failed") })))
    }

    /// As `start`, with the function that stands in for the portfolio helper (its answer, and how often it is asked, are the test's to see).
    async fn start_portfolio(source: crate::portfolio::PortfolioSource) -> (u16, AppState, CancellationToken) {
        let adjust: crate::bars::AdjustFetcher = Arc::new(|_s| Box::pin(async { None }));
        start_all(PathBuf::from("no/such.duckdb"), false, adjust, Arc::new(crate::analyse_worker::AnalyseWorker::new(vec!["no-such-program-xyz".into()])), crate::portfolio::PortfolioCache::new(source), no_models()).await
    }

    async fn start_all(warehouse: PathBuf, live_derivs: bool, adjust: crate::bars::AdjustFetcher, analyse: Arc<crate::analyse_worker::AnalyseWorker>, portfolio: Arc<crate::portfolio::PortfolioCache>, models: Arc<crate::models::ModelsAdmin>) -> (u16, AppState, CancellationToken) {
        start_parts(warehouse, live_derivs, adjust, analyse, portfolio, models, None, None).await
    }

    #[allow(clippy::too_many_arguments)]
    async fn start_parts(warehouse: PathBuf, live_derivs: bool, adjust: crate::bars::AdjustFetcher, analyse: Arc<crate::analyse_worker::AnalyseWorker>, portfolio: Arc<crate::portfolio::PortfolioCache>, models: Arc<crate::models::ModelsAdmin>, chat: Option<Arc<crate::chat_job::ChatJobs>>, check: Option<Arc<crate::models::ModelsCheck>>) -> (u16, AppState, CancellationToken) {
        start_parts_refresh(warehouse, live_derivs, adjust, analyse, portfolio, models, chat, check, None).await
    }

    #[allow(clippy::too_many_arguments)]
    async fn start_parts_refresh(warehouse: PathBuf, live_derivs: bool, adjust: crate::bars::AdjustFetcher, analyse: Arc<crate::analyse_worker::AnalyseWorker>, portfolio: Arc<crate::portfolio::PortfolioCache>, models: Arc<crate::models::ModelsAdmin>, chat: Option<Arc<crate::chat_job::ChatJobs>>, check: Option<Arc<crate::models::ModelsCheck>>, refresh: Option<Arc<crate::models::ModelsRefresh>>) -> (u16, AppState, CancellationToken) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let (status, _rx) = watch::channel(FeedStatus::On);
        let fetch: crate::bars::Fetcher = Arc::new(|_s, _t| Box::pin(async { None }));
        let bars = Arc::new(Bars { warehouse, intraday: crate::bars::Intraday::new(fetch), adjusted: crate::bars::AdjustedDaily::new(adjust) });
        let layouts = Arc::new(LayoutStore::new(std::env::temp_dir().join(format!("athena-srv-layouts-{port}"))));
        let verdicts = VerdictJobs::new(vec!["no-such-program-xyz".into()]);
        let work = Arc::new(crate::bounded::WorkRegistry::new());
        work.register(analyse.pool_view());
        let fundamentals = Arc::new(FundamentalsJobs::new(vec!["no-such-program-xyz".into()], vec!["no-such-program-xyz".into()], PathBuf::from("no/such.duckdb"), PathBuf::from("no/such-f.duckdb")));
        let web_dir = std::env::temp_dir().join(format!("athena-srv-web-{port}"));
        std::fs::create_dir_all(&web_dir).unwrap();
        std::fs::write(web_dir.join("index.html"), PAGE).unwrap();
        let state = AppState { hub: Hub::new(), status, port, web_dir, bars, layouts, verdicts, analyse, work, fundamentals, flow_board: Arc::new(crate::flow_board::FlowBoard::new(vec!["no-such-program-xyz".into()], PathBuf::from("no/such-derivs.duckdb"))), chart_explain: Arc::new(crate::chart_explain::ChartExplain::new(vec!["no-such-program-xyz".into()])), sentiment: Arc::new(crate::sentiment::SentimentJobs::new(vec!["no-such-program-xyz".into()], PathBuf::from("no/such.duckdb"))), ipo: Arc::new(crate::ipo::IpoJobs::new(vec!["no-such-program-xyz".into()], PathBuf::from("no/such.duckdb"))), forensic: crate::forensic_job::ForensicJobs::new(Arc::new(|_u, _c, _k| tokio::process::Command::new("no-such-program-xyz"))), indices: crate::indices::IndexStore::new(), search: Arc::new(crate::search::SearchCache::new(PathBuf::from("no/such.duckdb"))), fund_fetch: crate::fund_fetch::FundFetch::new(Arc::new(|_m, _s| tokio::process::Command::new("no-such-program-xyz"))), lists: Arc::new(LayoutStore::new(std::env::temp_dir().join(format!("athena-srv-lists-{port}")))), pyind: crate::pyind::PyInd::new("no-such-python", std::path::Path::new("no/such/runner.py"), &std::env::temp_dir().join(format!("athena-srv-ind-{port}"))), derivs: crate::derivs::DerivsStore::new(), deriv_quotes: crate::deriv_quotes::DerivQuotes::new(), live_derivs, portfolio, models, chat: chat.unwrap_or_else(|| crate::chat_job::ChatJobs::new(Arc::new(|| tokio::process::Command::new("no-such-program-xyz")))), models_check: check.unwrap_or_else(|| crate::models::ModelsCheck::new(Arc::new(|_| tokio::process::Command::new("no-such-program-xyz")))), models_refresh: refresh.unwrap_or_else(|| crate::models::ModelsRefresh::new(Arc::new(|| tokio::process::Command::new("no-such-program-xyz")))), token: Arc::new(LaunchToken::fixed(TEST_TOKEN)), open_key: Arc::new(LaunchToken::fixed(TEST_OPEN_KEY)), open_code: Default::default() };
        let stop = CancellationToken::new();
        tokio::spawn(run_fake(state.hub.clone(), stop.clone()));
        let app = router(state.clone());
        tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        (port, state, stop)
    }

    fn ws_request(port: u16, origin: &str) -> tokio_tungstenite::tungstenite::handshake::client::Request {
        let mut r = format!("ws://127.0.0.1:{port}/ws").into_client_request().unwrap();
        r.headers_mut().insert("Origin", origin.parse().unwrap());
        r
    }

    #[tokio::test]
    async fn a_page_with_a_good_origin_watches_a_symbol_and_gets_frames() {
        let (port, state, stop) = start().await;
        let (mut ws, _) = tokio_tungstenite::connect_async(ws_request(port, &format!("http://127.0.0.1:{port}"))).await.unwrap();
        ws.send(WsMessage::Text(r#"{"type":"watch","symbols":["SBIN"]}"#.into())).await.unwrap();
        let mut types = Vec::new();
        let mut got_quote = false;
        let deadline = tokio::time::timeout(Duration::from_secs(5), async {
            while let Some(Ok(WsMessage::Text(t))) = ws.next().await {
                let v: serde_json::Value = serde_json::from_str(t.as_str()).unwrap();
                types.push(v["type"].as_str().unwrap().to_string());
                if v["type"] == "q" && v["q"][0]["s"] == "SBIN" {
                    got_quote = true;
                    break;
                }
            }
        })
        .await;
        assert!(deadline.is_ok() && got_quote, "types seen: {types:?}");
        assert_eq!(&types[..2], ["hello", "status"]);
        assert_eq!(state.hub.client_count(), 1);
        drop(ws);
        for _ in 0..50 {
            if state.hub.client_count() == 0 {
                break;
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        assert_eq!(state.hub.client_count(), 0, "a closed page is dropped from the hub");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_bad_origin_or_a_missing_origin_is_refused_on_the_websocket() {
        let (port, _state, stop) = start().await;
        assert!(tokio_tungstenite::connect_async(ws_request(port, "http://evil.test")).await.is_err());
        let plain = format!("ws://127.0.0.1:{port}/ws").into_client_request().unwrap();
        assert!(tokio_tungstenite::connect_async(plain).await.is_err());
        stop.cancel();
    }

    #[tokio::test]
    async fn layouts_save_list_load_and_delete_over_http() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let base = format!("http://127.0.0.1:{port}/api/layouts");
        let put = client.put(format!("{base}/Mine-1")).header("Origin", &origin).body(r#"{"version":1}"#).send().await.unwrap();
        assert_eq!(put.status(), 204);
        let list: serde_json::Value = client.get(&base).header("Origin", &origin).send().await.unwrap().json().await.unwrap();
        assert!(list["names"].as_array().unwrap().iter().any(|n| n == "Mine-1"));
        let got = client.get(format!("{base}/Mine-1")).header("Origin", &origin).send().await.unwrap();
        assert_eq!(got.text().await.unwrap(), r#"{"version":1}"#);
        assert_eq!(client.put(format!("{base}/x")).header("Origin", &origin).body("[]").send().await.unwrap().status(), 400);
        assert_eq!(client.put(format!("{base}/Mine-1")).header("Origin", "http://evil.test").body("{}").send().await.unwrap().status(), 403);
        assert_eq!(client.delete(format!("{base}/Mine-1")).header("Origin", &origin).send().await.unwrap().status(), 204);
        assert_eq!(client.get(format!("{base}/Mine-1")).header("Origin", &origin).send().await.unwrap().status(), 404);
        stop.cancel();
    }

    // ---- T6: what the page is told about a full queue, a deadline and a held worker; the work status and the way out of a held worker ----
    #[tokio::test]
    async fn a_full_queue_a_passed_deadline_and_a_held_worker_each_have_their_own_answer_with_the_job_id() {
        use crate::analyse_worker::AnalyseError;
        use axum::body::to_bytes;
        let body = |r: Response| async move { (r.status(), serde_json::from_slice::<serde_json::Value>(&to_bytes(r.into_body(), 1 << 20).await.unwrap()).unwrap()) };
        let (status, v) = body(analyse_error_response(AnalyseError::Busy)).await;
        assert_eq!((status, v["reason"].as_str()), (StatusCode::SERVICE_UNAVAILABLE, Some("queue_full")), "{v}");
        let (status, v) = body(analyse_error_response(AnalyseError::TimedOut(7))).await;
        assert_eq!((status, v["reason"].as_str(), v["job"].as_u64()), (StatusCode::GATEWAY_TIMEOUT, Some("deadline"), Some(7)), "{v}");
        let (status, v) = body(analyse_error_response(AnalyseError::Held)).await;
        assert_eq!((status, v["reason"].as_str()), (StatusCode::SERVICE_UNAVAILABLE, Some("cancel_unconfirmed")), "{v}");
        assert_eq!(analyse_error_response(AnalyseError::BadQuery).status(), StatusCode::BAD_REQUEST, "the earlier answers are unchanged");
        assert_eq!(analyse_error_response(AnalyseError::Unavailable).status(), StatusCode::BAD_GATEWAY);
    }

    #[tokio::test]
    async fn the_work_route_lists_each_pool_with_its_recent_jobs_and_their_queue_wait_and_running_time() {
        let (port, _state, stop) = start().await;
        let origin = format!("http://127.0.0.1:{port}");
        let r = client().post(format!("http://127.0.0.1:{port}/api/analyse")).header("Origin", &origin).json(&serde_json::json!({"query": "TCS"})).send().await.unwrap();
        assert_eq!(r.status(), 502, "the stand-in worker cannot start");
        let work = get_json(port, "/api/work").await;
        let pool = work["pools"].as_array().unwrap().iter().find(|p| p["pool"] == "analyse").cloned().expect("the analyse pool is listed");
        assert_eq!(pool["workers"], 1);
        assert!(pool["capacity"].as_u64().unwrap() >= 1);
        let job = &pool["recent"][0];
        assert_eq!((job["state"].as_str(), job["reason"].as_str()), (Some("failed"), Some("start_failed")), "{pool}");
        assert!(job["queue_wait_ms"].is_u64() && job["run_ms"].is_u64() && job["deadline_ms"].is_u64(), "{job}");
        stop.cancel();
    }

    #[tokio::test]
    async fn resolving_a_job_that_holds_no_worker_is_refused_and_a_bad_request_or_origin_is_too() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/work/resolve");
        let post = |body: serde_json::Value, origin: String| { let (c, u) = (client.clone(), url.clone()); async move { c.post(u).header("Origin", origin).json(&body).send().await.unwrap().status() } };
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "confirmed_gone", "operator": "tester", "reason": "checked by hand"}), origin.clone()).await, 409);
        assert_eq!(post(serde_json::json!({"pool": "nope", "job": 1, "action": "retry", "operator": "tester", "reason": "checked by hand"}), origin.clone()).await, 404);
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "forget"}), origin.clone()).await, 400);
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "retry", "operator": "tester", "reason": "checked by hand"}), "http://evil.test".into()).await, 403);
        stop.cancel();
    }

    async fn get_json(port: u16, path_and_query: &str) -> serde_json::Value {
        let origin = format!("http://127.0.0.1:{port}");
        let r = client().get(format!("http://127.0.0.1:{port}{path_and_query}")).header("Origin", origin).send().await.unwrap();
        assert_eq!(r.status(), 200, "{path_and_query}");
        r.json().await.unwrap()
    }

    #[tokio::test]
    async fn a_daily_answer_from_the_real_file_says_so_and_dates_its_own_data() {
        let dir = crate::snapshot::testkit::temp_dir("srv-main");
        let main = dir.join("w.duckdb");
        crate::snapshot::testkit::make_main_for(&main, "SBIN", "2026-11-13", 100.0);
        crate::snapshot::testkit::publish(&main, 0); // a snapshot exists and is not used while the real file opens
        let (port, _state, stop) = start_in(main.clone(), false).await;
        let body = get_json(port, "/api/bars?symbol=SBIN&tf=1D&adj=0").await;
        assert_eq!(body["bars"].as_array().unwrap().len(), 1);
        let p = &body["provenance"];
        assert_eq!((p["source"].as_str(), p["generation_basis"].as_str(), p["fallback_reason"].is_null()), (Some("main"), Some("observed"), true));
        assert!(p["generation_id"].as_str().unwrap().starts_with("main:"));
        assert_eq!(p["data_as_of"], "2026-11-13"); // the date of the last bar it returned
        stop.cancel();
        std::fs::remove_dir_all(&dir).ok();
    }

    #[tokio::test]
    async fn a_daily_answer_from_a_snapshot_names_the_generation_the_reason_and_both_dates() {
        let dir = crate::snapshot::testkit::temp_dir("srv-snap");
        let main = dir.join("w.duckdb");
        crate::snapshot::testkit::make_main_for(&main, "ZSNAPSRV", "2026-11-13", 100.0); // a symbol of this test's own: the registry is process-wide, so what is asserted below is what THIS request registered
        let gen = crate::snapshot::testkit::publish(&main, 4);
        crate::snapshot::testkit::ruin_main(&main);
        let (port, _state, stop) = start_in(main.clone(), false).await;
        let body = get_json(port, "/api/bars?symbol=ZSNAPSRV&tf=1D&adj=0").await;
        assert_eq!(body["bars"].as_array().unwrap().len(), 1, "the validated generation answered");
        let p = &body["provenance"];
        assert_eq!((p["source"].as_str(), p["generation_id"].as_str(), p["fallback_reason"].as_str(), p["validated"].as_bool()), (Some("snapshot"), Some(gen.as_str()), Some("main_unreadable"), Some(true)));
        assert_eq!(p["snapshot_created_at"], "2026-11-15T10:15:04Z");
        assert_eq!(p["data_as_of"], "2026-11-13"); // what the bars stop at, not when the copy was taken
        assert_eq!(p["snapshot_data_as_of"]["daily_bars"], "2026-11-13");
        // what /api/data-source then says about this request's reader and subject (`adj=0` registers `bars:<SYMBOL>:raw`): the same generation, source and reason the response carried
        let s = get_json(port, "/api/data-source").await;
        let entry = &s["readers"]["bars:ZSNAPSRV:raw"];
        assert!(entry.is_object(), "this request registered no entry of its own: {s}");
        assert_eq!((entry["source"].as_str(), entry["generation_id"].as_str(), entry["fallback_reason"].as_str(), entry["validated"].as_bool()), (Some("snapshot"), Some(gen.as_str()), Some("main_unreadable"), Some(true)), "{s}");
        assert_eq!(entry["data_as_of"], "2026-11-13");
        assert_eq!(entry["snapshot_data_as_of"]["daily_bars"], "2026-11-13");
        assert!(s["recent_generations"].as_array().unwrap().iter().any(|g| g == gen.as_str()), "{s}");
        stop.cancel();
        std::fs::remove_dir_all(&dir).ok();
    }

    #[tokio::test]
    async fn a_daily_answer_with_no_usable_data_says_why_instead_of_naming_a_source() {
        let dir = crate::snapshot::testkit::temp_dir("srv-fail");
        let main = dir.join("w.duckdb");
        crate::snapshot::testkit::make_main_for(&main, "SBIN", "2026-11-13", 100.0);
        crate::snapshot::testkit::ruin_main(&main); // no snapshot was ever published
        let (port, _state, stop) = start_in(main.clone(), false).await;
        let body = get_json(port, "/api/bars?symbol=SBIN&tf=1D&adj=0").await;
        assert_eq!(body["note"], "warehouse busy"); // the existing wording is unchanged
        assert!(body["bars"].as_array().unwrap().is_empty());
        let f = &body["provenance"]["failure"];
        assert_eq!((f["main_reason"].as_str(), f["snapshot_reason"].as_str()), (Some("main_unreadable"), Some("absent")));
        stop.cancel();
        std::fs::remove_dir_all(&dir).ok();
    }

    #[tokio::test]
    async fn the_data_source_endpoint_reports_each_readers_last_answer_and_whether_they_differ() {
        let dir = crate::snapshot::testkit::temp_dir("srv-sources");
        let main = dir.join("w.duckdb");
        crate::snapshot::testkit::make_main_for(&main, "ZSRCMAIN", "2026-11-13", 100.0); // a symbol of this test's own: the registry is process-wide
        let (port, _state, stop) = start_in(main.clone(), false).await;
        let body = get_json(port, "/api/bars?symbol=ZSRCMAIN&tf=1D&adj=0").await;
        let s = get_json(port, "/api/data-source").await;
        let entry = &s["readers"]["bars:ZSRCMAIN:raw"]; // `adj=0` registers `bars:<SYMBOL>:raw`
        assert!(entry.is_object(), "this request registered no entry of its own: {s}");
        assert_eq!((entry["source"].as_str(), entry["generation_basis"].as_str(), entry["fallback_reason"].is_null()), (Some("main"), Some("observed"), true), "{s}");
        assert_eq!(entry["generation_id"], body["provenance"]["generation_id"], "the registry holds the generation this answer was served with: {s}");
        assert!(entry["generation_id"].as_str().unwrap().starts_with("main:"), "{s}");
        assert_eq!(entry["data_as_of"], "2026-11-13");
        assert!(s["mixed_generations"].is_boolean() && s["window_seconds"].is_u64() && s["recent_generations"].is_array());
        // a request from another site is refused like every other API request
        let refused = client().get(format!("http://127.0.0.1:{port}/api/data-source")).header("Origin", "http://evil.test").send().await.unwrap();
        assert_eq!(refused.status(), 403);
        stop.cancel();
        std::fs::remove_dir_all(&dir).ok();
    }

    // ---- T5-R3: what is registered is what was served, at the serving boundary (the registry is process-wide, so each test uses symbols of its own) ----
    /// The provenance the Python helper reports for the history it computed: a snapshot generation `gen`, taken while a writer held the file.
    fn helper_provenance(gen: &str) -> serde_json::Value {
        serde_json::json!({"source": "snapshot", "source_path": format!("w.snap.{gen}.duckdb"), "generation_id": gen, "generation_basis": "manifest", "snapshot_created_at": "2026-11-15T10:15:00Z",
            "data_as_of": {"daily_bars": "2026-11-13", "index_bars": null}, "fallback_reason": "locked_by_writer", "validated": true, "snapshot_status": null})
    }

    /// A stand-in for the helper: `gens` maps a symbol to the generation its history comes from; the counter counts the helper's runs.
    fn helper_with(gens: &'static [(&'static str, &'static str)], runs: Arc<std::sync::atomic::AtomicUsize>) -> crate::bars::AdjustFetcher {
        Arc::new(move |symbol: String| {
            let runs = runs.clone();
            Box::pin(async move {
                runs.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                let gen = gens.iter().find(|(s, _)| *s == symbol).map(|(_, g)| *g)?;
                let bar = crate::bars::Bar { t: 1_794_528_000, o: 100.0, h: 101.0, l: 99.0, c: 100.5, v: 10.0 }; // 2026-11-13
                Some(crate::bars::Adjusted { bars: vec![bar], flags: vec![], joined: vec![], provenance: Some(helper_provenance(gen)) })
            })
        })
    }

    #[tokio::test]
    async fn the_default_adjusted_answer_is_registered_with_the_provenance_it_was_served_with() {
        let runs = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let (port, _state, stop) = start_custom(PathBuf::from("no/such.duckdb"), false, helper_with(&[("ZADJA", "20261115T101500Z-a1b2c3")], runs)).await;
        let body = get_json(port, "/api/bars?symbol=ZADJA&tf=1D").await; // the default path: adjusted, not `adj=0`
        assert_eq!(body["provenance"]["generation_id"], "20261115T101500Z-a1b2c3");
        let s = get_json(port, "/api/data-source").await;
        let entry = &s["readers"]["bars:ZADJA:adjusted"];
        assert_eq!((entry["source"].as_str(), entry["generation_id"].as_str(), entry["fallback_reason"].as_str()), (Some("snapshot"), Some("20261115T101500Z-a1b2c3"), Some("locked_by_writer")), "{s}");
        assert_eq!(entry["data_as_of"], "2026-11-13"); // the date of the last bar it served; the manifest's per-dataset dates are kept beside it
        assert_eq!(entry["snapshot_data_as_of"]["daily_bars"], "2026-11-13");
        assert!(s["recent_generations"].as_array().unwrap().iter().any(|g| g == "20261115T101500Z-a1b2c3"));
        stop.cancel();
    }

    #[tokio::test]
    async fn a_cache_hit_renews_the_served_provenance_and_says_it_was_cached() {
        let runs = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let (port, _state, stop) = start_custom(PathBuf::from("no/such.duckdb"), false, helper_with(&[("ZCACHE", "20261115T101500Z-a1b2c3")], runs.clone())).await;
        let first = get_json(port, "/api/bars?symbol=ZCACHE&tf=1D").await;
        let at_first = get_json(port, "/api/data-source").await["readers"]["bars:ZCACHE:adjusted"]["at"].as_u64().unwrap();
        assert_eq!(first["provenance"]["cache"]["hit"], false);
        tokio::time::sleep(Duration::from_millis(1100)).await;
        let second = get_json(port, "/api/bars?symbol=ZCACHE&tf=1D").await;
        assert_eq!(runs.load(std::sync::atomic::Ordering::SeqCst), 1, "the second answer came from the cache");
        assert_eq!(second["provenance"]["cache"]["hit"], true);
        assert_eq!(second["provenance"]["generation_id"], "20261115T101500Z-a1b2c3", "the cached answer keeps the generation it was computed from");
        let entry = get_json(port, "/api/data-source").await["readers"]["bars:ZCACHE:adjusted"].clone();
        assert!(entry["at"].as_u64().unwrap() > at_first, "serving it again renews the entry, so a cache that keeps serving is never described as an old answer");
        assert_eq!(entry["recent"], true);
        stop.cancel();
    }

    #[tokio::test]
    async fn two_symbols_served_different_generations_through_one_reader_are_both_kept_and_flagged_mixed() {
        let runs = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let gens: &'static [(&str, &str)] = &[("ZMIXA", "20261115T101500Z-aaaaaa"), ("ZMIXB", "20261115T102000Z-bbbbbb")];
        let (port, _state, stop) = start_custom(PathBuf::from("no/such.duckdb"), false, helper_with(gens, runs)).await;
        get_json(port, "/api/bars?symbol=ZMIXA&tf=1D").await;
        get_json(port, "/api/bars?symbol=ZMIXB&tf=1D").await;
        let s = get_json(port, "/api/data-source").await;
        assert_eq!(s["readers"]["bars:ZMIXA:adjusted"]["generation_id"], "20261115T101500Z-aaaaaa", "{s}");
        assert_eq!(s["readers"]["bars:ZMIXB:adjusted"]["generation_id"], "20261115T102000Z-bbbbbb", "{s}");
        let recent = s["recent_generations"].as_array().unwrap();
        assert!(recent.iter().any(|g| g == "20261115T101500Z-aaaaaa") && recent.iter().any(|g| g == "20261115T102000Z-bbbbbb"));
        assert_eq!(s["mixed_generations"], true);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_data_source_endpoint_carries_the_last_publication_status_even_when_the_real_file_answers() {
        let dir = crate::snapshot::testkit::temp_dir("srv-publication");
        let main = dir.join("w.duckdb");
        crate::snapshot::testkit::make_main_for(&main, "ZPUBL", "2026-11-13", 100.0);
        crate::snapshot::testkit::atomic_write(&crate::snapshot::status_path(&main), &serde_json::json!({"schema": "athena.snapshot-status/1", "last_attempt": {"outcome": "failed", "stage": "validate", "error": "x", "current_unusable": "hash_mismatch"}, "last_success": null, "current_generation": null}).to_string());
        let (port, _state, stop) = start_in(main.clone(), false).await;
        let s = get_json(port, "/api/data-source").await;
        assert_eq!(s["snapshot_publication"]["last_attempt"]["outcome"], "failed", "{s}");
        assert_eq!(s["snapshot_publication"]["last_attempt"]["stage"], "validate");
        stop.cancel();
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn a_daily_answers_date_is_the_last_bar_and_a_snapshots_manifest_dates_are_kept_apart() {
        let p = serde_json::json!({"source": "snapshot", "data_as_of": {"daily_bars": "2026-11-12"}, "snapshot_created_at": "2026-11-15T10:15:00Z"});
        let got = bars_provenance(Some(p), Some(1_794_528_000)); // 2026-11-13 00:00 UTC (20,770 days after the epoch)
        assert_eq!(got["data_as_of"], "2026-11-13");
        assert_eq!(got["snapshot_data_as_of"]["daily_bars"], "2026-11-12");
        assert_eq!(got["snapshot_created_at"], "2026-11-15T10:15:00Z");
        assert!(bars_provenance(None, Some(0)).is_null(), "a helper that did not report provenance is reported as none, not invented");
        assert_eq!(bars_provenance(Some(serde_json::json!({"source": "main", "data_as_of": null})), None)["data_as_of"], serde_json::Value::Null);
    }

    #[tokio::test]
    async fn watchlists_are_one_document_saved_and_loaded_over_http() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/watchlists");
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().status(), 204);
        assert_eq!(client.put(&url).header("Origin", &origin).body(r#"{"version":1,"lists":[]}"#).send().await.unwrap().status(), 204);
        let got = client.get(&url).header("Origin", &origin).send().await.unwrap();
        assert_eq!(got.text().await.unwrap(), r#"{"version":1,"lists":[]}"#);
        assert_eq!(client.put(&url).header("Origin", &origin).body("[]").send().await.unwrap().status(), 400);
        let big = format!(r#"{{"x":"{}"}}"#, "a".repeat(250 * 1024));
        assert_eq!(client.put(&url).header("Origin", &origin).body(big).send().await.unwrap().status(), 413);
        assert_eq!(client.put(&url).header("Origin", "http://evil.test").body("{}").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn saved_screens_are_one_document_saved_and_loaded_over_http_apart_from_the_watchlists() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/screens");
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().status(), 204);
        let body = r#"{"version":1,"screens":[{"name":"Value","query":"pe < 15"}]}"#;
        assert_eq!(client.put(&url).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().text().await.unwrap(), body);
        assert_eq!(client.get(format!("http://127.0.0.1:{port}/api/watchlists")).header("Origin", &origin).send().await.unwrap().status(), 204); // not the same document
        assert_eq!(client.put(&url).header("Origin", &origin).body("[]").send().await.unwrap().status(), 400);
        let big = format!(r#"{{"x":"{}"}}"#, "a".repeat(250 * 1024));
        assert_eq!(client.put(&url).header("Origin", &origin).body(big).send().await.unwrap().status(), 413);
        assert_eq!(client.put(&url).header("Origin", "http://evil.test").body("{}").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn saved_formulas_are_one_document_apart_from_the_screens_and_the_watchlists() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/formulas");
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().status(), 204);
        let body = r#"{"version":1,"formulas":[{"name":"Spread","text":"sma(20) - sma(50)","pane":"own"}]}"#;
        assert_eq!(client.put(&url).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().text().await.unwrap(), body);
        assert_eq!(client.get(format!("http://127.0.0.1:{port}/api/screens")).header("Origin", &origin).send().await.unwrap().status(), 204);
        assert_eq!(client.put(&url).header("Origin", &origin).body("[]").send().await.unwrap().status(), 400);
        assert_eq!(client.put(&url).header("Origin", "http://evil.test").body("{}").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn saved_strategies_are_one_document_apart_from_the_formulas() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/strategies");
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().status(), 204);
        let body = r#"{"version":1,"strategies":[{"name":"Mine","form":{"entry":"close > sma(50)"}}]}"#;
        assert_eq!(client.put(&url).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().text().await.unwrap(), body);
        assert_eq!(client.get(format!("http://127.0.0.1:{port}/api/formulas")).header("Origin", &origin).send().await.unwrap().status(), 204);
        assert_eq!(client.put(&url).header("Origin", "http://evil.test").body("{}").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_indicator_routes_refuse_a_foreign_page_a_file_not_switched_on_and_a_bad_name() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let base = format!("http://127.0.0.1:{port}/api/pyind");
        let sha = "a".repeat(64);
        let enable = serde_json::json!({"file": "x.py", "sha256": sha}).to_string();
        // a page from anywhere else can neither switch a file on nor run one
        assert_eq!(client.put(format!("{base}/enable")).header("Origin", "http://evil.test").header("content-type", "application/json").body(enable.clone()).send().await.unwrap().status(), 403);
        assert_eq!(client.post(format!("{base}/run")).header("Origin", "http://evil.test").header("content-type", "application/json").body(r#"{"file":"x.py","bars":[]}"#).send().await.unwrap().status(), 403);
        // a name that is not a file name, and a hash that is not a hash
        let bad = serde_json::json!({"file": "../x.py", "sha256": sha}).to_string();
        assert_eq!(client.put(format!("{base}/enable")).header("Origin", &origin).header("content-type", "application/json").body(bad).send().await.unwrap().status(), 400);
        assert_eq!(client.put(format!("{base}/enable")).header("Origin", &origin).header("content-type", "application/json").body(r#"{"file":"x.py","sha256":"short"}"#).send().await.unwrap().status(), 400);
        // a file that was never switched on does not run
        assert_eq!(client.post(format!("{base}/run")).header("Origin", &origin).header("content-type", "application/json").body(r#"{"file":"x.py","bars":[]}"#).send().await.unwrap().status(), 403);
        assert_eq!(client.post(format!("{base}/run")).header("Origin", &origin).header("content-type", "application/json").body(r#"{"file":"a/b.py","bars":[]}"#).send().await.unwrap().status(), 400);
        stop.cancel();
    }

    #[test]
    fn a_symbol_becomes_a_safe_file_name() {
        assert_eq!(drawing_name("SBIN").as_deref(), Some("dr-SBIN"));
        assert_eq!(drawing_name("sbin").as_deref(), Some("dr-SBIN"));
        assert_eq!(drawing_name("M&M").as_deref(), Some("dr-M_26M"));
        assert_eq!(drawing_name("NIFTY 50").as_deref(), Some("dr-NIFTY 50"));
        assert_eq!(drawing_name("BAJAJ-AUTO").as_deref(), Some("dr-BAJAJ-AUTO"));
        assert_eq!(drawing_name("A_B").as_deref(), Some("dr-A_5fB")); // an underscore is encoded, so no symbol can collide with an encoded one
        assert_ne!(drawing_name("A_26B"), drawing_name("A&B"));
        assert_eq!(drawing_name("../x"), None);
        assert_eq!(drawing_name("A/B"), None);
        assert_eq!(drawing_name(""), None);
        assert_eq!(drawing_name(&"A".repeat(25)), None);
        assert_eq!(drawing_name(&"&".repeat(24)), None); // 3 + 72 characters
        for name in ["M&M", "NIFTY 50", "A_B", "BAJAJ-AUTO"] {
            assert!(crate::layouts::name_ok(&drawing_name(name).unwrap()), "{name}");
        }
    }

    #[tokio::test]
    async fn drawings_are_one_document_per_symbol_saved_and_loaded_over_http() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = |s: &str| format!("http://127.0.0.1:{port}/api/drawings/{s}");
        assert_eq!(client.get(url("SBIN")).header("Origin", &origin).send().await.unwrap().status(), 204);
        let body = r#"{"version":1,"symbol":"SBIN","drawings":[]}"#;
        assert_eq!(client.put(url("SBIN")).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.get(url("SBIN")).header("Origin", &origin).send().await.unwrap().text().await.unwrap(), body);
        assert_eq!(client.get(url("TCS")).header("Origin", &origin).send().await.unwrap().status(), 204); // another symbol has its own
        assert_eq!(client.put(url("M%26M")).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.get(url("M%26M")).header("Origin", &origin).send().await.unwrap().status(), 200);
        assert_eq!(client.put(url("NIFTY%2050")).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.put(url("A%2FB")).header("Origin", &origin).body(body).send().await.unwrap().status(), 400);
        assert_eq!(client.put(url("SBIN")).header("Origin", &origin).body("[]").send().await.unwrap().status(), 400);
        let big = format!(r#"{{"x":"{}"}}"#, "a".repeat(250 * 1024));
        assert_eq!(client.put(url("SBIN")).header("Origin", &origin).body(big).send().await.unwrap().status(), 413);
        assert_eq!(client.put(url("SBIN")).header("Origin", "http://evil.test").body(body).send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_notebook_is_one_document_saved_and_loaded_over_http() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/notebook");
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().status(), 204); // none written yet is not an error
        let body = r#"{"version":1,"notes":[{"id":"n1","symbol":"TCS","text":"a note","tag":"","created":1,"updated":1}]}"#;
        assert_eq!(client.put(&url).header("Origin", &origin).body(body).send().await.unwrap().status(), 204);
        assert_eq!(client.get(&url).header("Origin", &origin).send().await.unwrap().text().await.unwrap(), body);
        assert_eq!(client.put(&url).header("Origin", &origin).body("[]").send().await.unwrap().status(), 400);
        let big = format!(r#"{{"x":"{}"}}"#, "a".repeat(250 * 1024));
        assert_eq!(client.put(&url).header("Origin", &origin).body(big).send().await.unwrap().status(), 413);
        assert_eq!(client.put(&url).header("Origin", "http://evil.test").body(body).send().await.unwrap().status(), 403);
        assert_eq!(client.get(&url).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_company_fetch_is_started_by_post_and_reports_its_state() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let base = format!("http://127.0.0.1:{port}/api/fund-fetch");
        let idle: serde_json::Value = client.get(&base).send().await.unwrap().json().await.unwrap();
        assert_eq!(idle["state"], "idle");
        assert_eq!(client.post(format!("{base}/rv%20nl")).header("Origin", &origin).send().await.unwrap().status(), 400);
        assert_eq!(client.post(format!("{base}/RVNL")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.post(format!("{base}/RVNL")).header("Origin", &origin).send().await.unwrap().status(), 202);
        let mut last = serde_json::Value::Null;
        for _ in 0..100 {
            last = client.get(&base).send().await.unwrap().json().await.unwrap();
            if last["state"] != "running" {
                break;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        assert_eq!(last["state"], "failed"); // the test server's program does not exist
        assert_eq!(last["symbol"], "RVNL");
        stop.cancel();
    }

    #[tokio::test]
    async fn search_refuses_an_over_long_query_and_says_so_when_there_is_no_warehouse() {
        let (port, _state, stop) = start().await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/search");
        assert_eq!(client.get(format!("{base}?q={}", "a".repeat(80))).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}?q=tata")).send().await.unwrap().status(), 503); // the test has no warehouse
        stop.cancel();
    }

    #[tokio::test]
    async fn indices_are_unavailable_until_a_snapshot_exists_and_then_served() {
        let (port, state, stop) = start().await;
        let client = client();
        let url = format!("http://127.0.0.1:{port}/api/indices");
        assert_eq!(client.get(&url).send().await.unwrap().status(), 503);
        state.indices.set(crate::indices::Snapshot { as_of: "16-Oct-2026 15:30".into(), rows: vec![] });
        let v: serde_json::Value = client.get(&url).send().await.unwrap().json().await.unwrap();
        assert_eq!(v["as_of"], "16-Oct-2026 15:30");
        stop.cancel();
    }

    #[tokio::test]
    async fn analysis_and_verdict_routes_validate_and_report() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let base = format!("http://127.0.0.1:{port}/api");
        assert_eq!(client.get(format!("{base}/analysis?symbol=a;b")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/analysis?symbol=SBIN")).send().await.unwrap().status(), 503); // no warehouse in this test
        let idle: serde_json::Value = client.get(format!("{base}/verdict-job")).send().await.unwrap().json().await.unwrap();
        assert_eq!(idle["state"], "idle");
        assert_eq!(client.post(format!("{base}/verdict/a;b")).header("Origin", &origin).send().await.unwrap().status(), 400);
        assert_eq!(client.post(format!("{base}/verdict/SBIN")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.post(format!("{base}/verdict/SBIN")).header("Origin", &origin).send().await.unwrap().status(), 202);
        stop.cancel();
    }

    #[tokio::test]
    async fn raw_bars_are_asked_for_with_adj_zero_and_say_so() {
        let (port, _state, stop) = start().await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/bars?symbol=SBIN&tf=1D");
        let raw: serde_json::Value = client.get(format!("{base}&adj=0")).send().await.unwrap().json().await.unwrap();
        assert_eq!(raw["source"], "warehouse, raw"); // no warehouse in this test, so no bars, but the raw path was taken
        let adjusted: serde_json::Value = client.get(&base).send().await.unwrap().json().await.unwrap();
        assert_eq!(adjusted["source"], "warehouse");
        stop.cancel();
    }

    #[tokio::test]
    async fn the_calendar_route_refuses_bad_dates_and_reports_a_missing_warehouse() {
        let (port, _state, stop) = start().await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/calendar");
        assert_eq!(client.get(format!("{base}?from=2026-13-01&to=2026-12-01")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}?from=2026-10-20&to=2026-10-19")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}?from=2026-01-01&to=2028-01-01")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}?from=2026-10-19&to=2026-10-31")).send().await.unwrap().status(), 503); // no warehouse in this test
        assert_eq!(client.get(&base).send().await.unwrap().status(), 503); // the default range is valid
        stop.cancel();
    }

    #[tokio::test]
    async fn the_derivatives_routes_wait_for_the_list_then_answer_and_refuse_bad_input() {
        let (port, state, stop) = start().await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/derivs");
        assert_eq!(client.get(format!("{base}/underlyings")).send().await.unwrap().status(), 503); // still loading
        let rows = serde_json::json!([
            {"token": "1", "symbol": "NIFTY27NOV35FUT", "name": "NIFTY", "expiry": "27NOV2035", "strike": "-1.000000", "lotsize": "65", "instrumenttype": "FUTIDX", "exch_seg": "NFO", "tick_size": "5.000000"},
            {"token": "2", "symbol": "NIFTY27NOV3523000CE", "name": "NIFTY", "expiry": "27NOV2035", "strike": "2300000.000000", "lotsize": "65", "instrumenttype": "OPTIDX", "exch_seg": "NFO", "tick_size": "5.000000"},
            {"token": "3", "symbol": "NIFTY27NOV3523000PE", "name": "NIFTY", "expiry": "27NOV2035", "strike": "2300000.000000", "lotsize": "65", "instrumenttype": "OPTIDX", "exch_seg": "NFO", "tick_size": "5.000000"}
        ]);
        state.derivs.set_ready(crate::derivs::Derivs::from_rows(&rows, chrono::NaiveDate::from_ymd_opt(2026, 10, 19).unwrap()));
        let get = |path: String| {
            let client = client.clone();
            async move { client.get(path).send().await.unwrap() }
        };
        let u = get(format!("{base}/underlyings?segment=nfo")).await;
        assert_eq!(u.status(), 200);
        let body: serde_json::Value = u.json().await.unwrap();
        assert_eq!(body["underlyings"][0]["underlying"], "NIFTY");
        assert_eq!(get(format!("{base}/underlyings?segment=XXX")).await.status(), 400);
        assert_eq!(get(format!("{base}/expiries?underlying=nifty")).await.status(), 200);
        assert_eq!(get(format!("{base}/expiries")).await.status(), 400);
        assert_eq!(get(format!("{base}/expiries?underlying=a;b")).await.status(), 400);
        assert_eq!(get(format!("{base}/expiries?underlying=NOPE")).await.status(), 404);
        let chain: serde_json::Value = get(format!("{base}/chain?underlying=NIFTY&expiry=2035-11-27")).await.json().await.unwrap();
        assert_eq!(chain["strikes"][0]["strike"], 23000.0);
        assert_eq!(chain["strikes"][0]["call"]["token"], "2");
        assert_eq!(chain["future"]["token"], "1");
        assert_eq!(get(format!("{base}/chain?underlying=NIFTY&expiry=27NOV2035")).await.status(), 400);
        assert_eq!(get(format!("{base}/chain?underlying=NIFTY&expiry=2035-11-28")).await.status(), 404);
        assert_eq!(get(format!("{base}/chain?underlying=NIFTY")).await.status(), 400);
        assert_eq!(get(format!("{base}/futures?underlying=NIFTY")).await.status(), 200);
        assert_eq!(get(format!("{base}/futures?underlying=NOPE")).await.status(), 404);
        assert_eq!(client.get(format!("{base}/underlyings")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_derivative_quotes_route_says_when_there_is_no_stream_and_otherwise_marks_contracts_wanted_and_answers_what_the_stream_said() {
        // no broker stream (the fake feed): live false, nothing marked wanted
        let (port, state, stop) = start().await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/derivs/quotes");
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:777")).send().await.unwrap().json().await.unwrap();
        assert_eq!(body["live"], false);
        assert!(state.deriv_quotes.wanted(std::time::Instant::now()).is_empty());
        assert_eq!(client.get(format!("{base}?tokens=NSE:3045")).send().await.unwrap().status(), 400);
        stop.cancel();

        // a stream is there: the contract is wanted, absent until the stream speaks, then answered
        let (port, state, stop) = start_with(true).await;
        let base = format!("http://127.0.0.1:{port}/api/derivs/quotes");
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:777,MCX:5")).send().await.unwrap().json().await.unwrap();
        assert_eq!(body["live"], true);
        assert_eq!(body["quotes"], serde_json::json!([]));
        assert_eq!(state.deriv_quotes.wanted(std::time::Instant::now()).len(), 2);
        let tick = crate::angel::decode::decode(&crate::angel::decode::test_packet_on(2, "777", 1_760_000_000_000, 12_345, 9_000, &[(1, 650, 12_340), (0, 130, 12_350)], 1_250_000, -3.5)).unwrap();
        state.deriv_quotes.update(2, crate::deriv_quotes::DerivQuote::from_tick("NFO", 2, &tick));
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:777")).send().await.unwrap().json().await.unwrap();
        let q = &body["quotes"][0];
        assert_eq!((q["seg"].as_str(), q["token"].as_str(), q["last"].as_f64(), q["oi"].as_i64(), q["oip"].as_f64()), (Some("NFO"), Some("777"), Some(123.45), Some(1_250_000), Some(-3.5)));
        assert_eq!((q["bid"].as_f64(), q["ask"].as_f64()), (Some(123.4), Some(123.5)));
        assert_eq!(client.get(format!("{base}?tokens=NFO:x")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(&base).send().await.unwrap().status(), 200); // no tokens: just the status
        assert_eq!(client.get(format!("{base}?tokens=NFO:1")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_derivative_quotes_route_carries_the_receipt_book_and_trade_times_and_the_servers_clock_and_does_not_make_a_repeat_newer() {
        let (port, state, stop) = start_with(true).await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/derivs/quotes");
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:778")).send().await.unwrap().json().await.unwrap();
        assert!(body["now"].as_i64().unwrap() > 1_700_000_000_000, "the server's own clock, so the page can measure ages in it: {body}");
        let packet = |ms: i64, last: i64| crate::angel::decode::decode(&crate::angel::decode::test_packet_on(2, "778", ms, last, 9_000, &[(1, 650, 12_340), (0, 130, 12_350)], 1_000, 0.0)).unwrap();
        state.deriv_quotes.update_at(1_760_000_000_500, 2, crate::deriv_quotes::DerivQuote::from_tick("NFO", 2, &packet(1_760_000_000_000, 12_345)));
        state.deriv_quotes.update_at(1_760_000_090_000, 2, crate::deriv_quotes::DerivQuote::from_tick("NFO", 2, &packet(1_760_000_000_000, 12_345))); // the same packet again, a minute and a half later
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:778")).send().await.unwrap().json().await.unwrap();
        let q = &body["quotes"][0];
        assert_eq!((q["t"].as_i64(), q["r"].as_i64(), q["bs"].as_i64(), q["ooo"].as_i64()), (Some(1_760_000_000_000), Some(1_760_000_000_500), Some(1_760_000_000_500), Some(0)));
        assert!(q["dly"].is_null());
        stop.cancel();
    }

    #[tokio::test]
    async fn the_derivative_quotes_route_sends_the_packet_time_and_the_last_trade_time_apart_and_the_reason_a_time_was_refused() {
        use crate::angel::decode::{decode, test_packet_on, with_sequence, with_trade_time};
        use crate::deriv_quotes::DerivQuote;
        let (port, state, stop) = start_with(true).await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api/derivs/quotes");
        let _ = client.get(format!("{base}?tokens=NFO:779")).send().await.unwrap(); // marks the contract wanted
        let packet = |ms: i64, trade_raw: i64, seq: i64, last: i64| {
            let p = with_sequence(with_trade_time(test_packet_on(2, "779", ms, last, 9_000, &[(1, 650, 12_340), (0, 130, 12_350)], 1_000, 0.0), trade_raw), seq);
            DerivQuote::from_tick("NFO", 2, &decode(&p).unwrap())
        };
        // the packet is stamped a minute after the last trade; the stream sent the trade time in seconds
        state.deriv_quotes.update_at(1_760_000_061_000, 2, packet(1_760_000_060_000, 1_760_000_000, 1, 12_345));
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:779")).send().await.unwrap().json().await.unwrap();
        let q = &body["quotes"][0];
        assert_eq!((q["t"].as_i64(), q["lt"].as_i64(), q["r"].as_i64()), (Some(1_760_000_060_000), Some(1_760_000_000_000), Some(1_760_000_061_000)), "{q}");
        assert!(q.get("tf").is_none());
        // a malformed last-traded field: no trade time, and the refusal is on the wire
        state.deriv_quotes.update_at(1_760_000_091_000, 2, packet(1_760_000_090_000, 5, 2, 12_350));
        let body: serde_json::Value = client.get(format!("{base}?tokens=NFO:779")).send().await.unwrap().json().await.unwrap();
        let q = &body["quotes"][0];
        assert!(q["lt"].is_null(), "{q}");
        assert_eq!(q["tf"], serde_json::json!([{"f": "lt", "v": 5, "why": "implausible"}]));
        stop.cancel();
    }

    #[tokio::test]
    async fn the_derivative_quotes_route_without_the_token_answers_what_is_held_and_marks_nothing() {
        let (port, state, stop) = start_with(true).await;
        let url = format!("http://127.0.0.1:{port}/api/derivs/quotes?tokens=NFO:780,MCX:5");
        let tick = crate::angel::decode::decode(&crate::angel::decode::test_packet_on(2, "780", 1_760_000_000_000, 12_345, 9_000, &[(1, 650, 12_340), (0, 130, 12_350)], 1_000, 0.0)).unwrap();
        let held = (2u8, "780".to_string());
        // some page asked for this one nearly `WANTED_FOR` ago, and the stream answered
        let asked = std::time::Instant::now();
        state.deriv_quotes.want(std::slice::from_ref(&held), asked);
        state.deriv_quotes.update(2, crate::deriv_quotes::DerivQuote::from_tick("NFO", 2, &tick));
        let plain = reqwest::Client::new();
        for request in [plain.get(&url), plain.get(&url).header(TOKEN_HEADER, "wrong"), plain.head(&url)] {
            tokio::time::sleep(Duration::from_millis(30)).await;
            assert_eq!(request.send().await.unwrap().status(), 200);
        }
        // judged just past the first ask's end: a contract added or renewed since would still be there
        assert_eq!(state.deriv_quotes.wanted(asked), std::collections::HashSet::from([held]), "nothing is added for a caller without the token");
        let body: serde_json::Value = plain.get(&url).send().await.unwrap().json().await.unwrap();
        assert_eq!((body["live"].as_bool(), body["quotes"].as_array().map(Vec::len), body["quotes"][0]["token"].as_str()), (Some(true), Some(1), Some("780")), "what is held is still answered: {body}");
        let renewed = asked + crate::deriv_quotes::WANTED_FOR + Duration::from_millis(10);
        assert!(state.deriv_quotes.wanted(renewed).is_empty(), "nor renewed");
        with_token(plain.get(&url)).send().await.unwrap();
        assert_eq!(state.deriv_quotes.wanted(std::time::Instant::now()).len(), 2);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_page_is_refused_to_a_fetch_or_an_embed_that_is_not_the_pages_own() {
        let (port, state, stop) = start().await;
        for path in ["/", "/index.html"] {
            let ask = |mode: Option<&'static str>, site: Option<&'static str>| {
                let mut r = reqwest::Client::new().get(format!("http://127.0.0.1:{port}{path}")).header("cookie", open_cookie(port));
                for (name, value) in [("sec-fetch-mode", mode), ("sec-fetch-site", site)] {
                    if let Some(v) = value {
                        r = r.header(name, v);
                    }
                }
                r.send()
            };
            for (mode, site) in [(Some("no-cors"), Some("cross-site")), (Some("cors"), Some("same-site")), (Some("no-cors"), None), (Some("websocket"), Some("cross-site"))] {
                let r = ask(mode, site).await.unwrap();
                assert_eq!(r.status(), 403, "{path} {mode:?} {site:?}");
                assert!(!r.text().await.unwrap().contains(state.token.as_str()), "{path} {mode:?} {site:?}");
            }
            for (mode, site) in [(None, None), (Some("navigate"), Some("cross-site")), (Some("navigate"), Some("none")), (Some("cors"), Some("same-origin")), (Some("no-cors"), Some("none")), (None, Some("cross-site"))] {
                assert_eq!(ask(mode, site).await.unwrap().status(), 200, "{path} {mode:?} {site:?}");
            }
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn the_page_has_a_strict_content_security_policy_and_keeps_to_its_own_origin() {
        let (port, _state, stop) = start().await;
        for path in ["/", "/index.html"] {
            let r = opened(port, path).await;
            let header = |n: &str| r.headers().get(n).and_then(|v| v.to_str().ok()).map(str::to_string);
            assert_eq!(header("cross-origin-resource-policy").as_deref(), Some("same-origin"), "{path}");
            assert_eq!(header("cross-origin-opener-policy").as_deref(), Some("same-origin"), "{path}");
            let policy = header("content-security-policy").unwrap();
            let directives: Vec<&str> = policy.split("; ").collect();
            let connect = format!("connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port} http: https:");
            assert!(!policy.contains("unsafe-inline"), "{path}: {policy}");
            for wanted in ["default-src 'self'", "script-src 'self'", connect.as_str(), "object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'"] {
                assert!(directives.contains(&wanted), "{path}: {wanted} is missing from {policy}");
            }
            assert!(!policy.contains("unsafe-eval") && !policy.contains("script-src 'self' "), "{path}: {policy}");
        }
        // every other reply still cannot be framed
        let r = reqwest::get(format!("http://127.0.0.1:{port}/api/status")).await.unwrap();
        assert_eq!(r.headers()["content-security-policy"], "frame-ancestors 'none'");
        stop.cancel();
    }

    #[test]
    fn the_calendar_defaults_to_the_india_date_and_thirty_days_and_keeps_what_was_asked_for() {
        let today = chrono::NaiveDate::from_ymd_opt(2026, 10, 19).unwrap();
        assert_eq!(calendar_range(today, None, None), ("2026-10-19".to_string(), "2026-11-18".to_string()));
        assert_eq!(calendar_range(today, Some("2026-01-01".into()), None), ("2026-01-01".to_string(), "2026-11-18".to_string()));
        assert_eq!(calendar_range(today, None, Some("2026-10-25".into())), ("2026-10-19".to_string(), "2026-10-25".to_string()));
    }

    // ---- the indicator route's request-size limit ----
    //
    // These replace one test that sent 5 MB over a real socket to a route that answers 413 and closes before the body is read: the client's write could meet the connection's reset, and the test then failed by chance
    // (a Windows "connection aborted", seen in about a third of the runs of one session). A connection error is not an answer to a size limit, so no test here counts one as success. The exact sizes are decided in
    // process, by sending a request straight through the router (no socket); a real connection is used only for the case that does not race, a body the server reads to the end.

    /// The route's own limit: `DefaultBodyLimit::max(MAX_BODY + 64 KiB)` (see `router`).
    const BODY_LIMIT: usize = crate::pyind::MAX_BODY + 64 * 1024;

    /// A request body of exactly `len` bytes that the route can parse: the file name and no bars, padded in a field the route ignores.
    fn run_body(len: usize) -> Vec<u8> {
        let (head, tail) = (r#"{"file":"x.py","bars":[],"pad":""#, r#""}"#);
        assert!(len >= head.len() + tail.len());
        let mut body = Vec::with_capacity(len);
        body.extend_from_slice(head.as_bytes());
        body.resize(len - tail.len(), b'a');
        body.extend_from_slice(tail.as_bytes());
        assert_eq!(body.len(), len);
        body
    }

    /// A request whose bars serialise to exactly `bars_len` bytes (`[1,1,1]` is 2n+1 bytes; an even length has one two-digit element).
    fn bars_body(bars_len: usize) -> Vec<u8> {
        let (ones, last) = if bars_len % 2 == 1 { ((bars_len - 1) / 2, "1") } else { ((bars_len - 2) / 2, "11") };
        let mut elements = "1,".repeat(ones - 1);
        elements.push_str(last);
        let body = format!(r#"{{"file":"x.py","bars":[{elements}]}}"#).into_bytes();
        assert_eq!(serde_json::to_vec(&serde_json::from_slice::<serde_json::Value>(&body).unwrap()["bars"]).unwrap().len(), bars_len);
        body
    }

    /// One request through the router itself: the same layers and the same limit as the server, with no socket in between.
    async fn through_the_router(state: &AppState, body: axum::body::Body) -> (StatusCode, Vec<u8>) {
        use tower::ServiceExt;
        let port = state.port;
        let request = axum::http::Request::builder()
            .method("POST")
            .uri("/api/pyind/run")
            .header("host", format!("127.0.0.1:{port}"))
            .header("origin", format!("http://127.0.0.1:{port}"))
            .header(TOKEN_HEADER, TEST_TOKEN)
            .header("content-type", "application/json")
            .body(body)
            .unwrap();
        let response = router(state.clone()).oneshot(request).await.unwrap();
        let status = response.status();
        (status, axum::body::to_bytes(response.into_body(), 1 << 20).await.unwrap().to_vec())
    }

    /// What the handler says when it is reached and the indicator is not switched on: 403 and a JSON error. Nothing was executed.
    fn reached_the_handler(status: StatusCode, body: &[u8], why: &str) {
        let shown = String::from_utf8_lossy(&body[..body.len().min(200)]).into_owned();
        assert_eq!(status, StatusCode::FORBIDDEN, "{why}: the handler answers 403 when the indicator is not switched on; got: {shown}");
        let json = serde_json::from_slice::<serde_json::Value>(body).ok();
        assert_eq!(json.is_some(), true, "{why}: the reply is not the handler's JSON: {shown}");
        let json = json.unwrap();
        assert_eq!(json["error"].as_str().is_some_and(|e| e.contains("not switched on")), true, "{why}: {json}");
    }

    /// What the framework says when the body is past the limit: 413 and its own plain text, which is not the handler's JSON (the handler never ran).
    fn refused_before_the_handler(status: StatusCode, body: &[u8], why: &str) {
        assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE, "{why}");
        assert_eq!(serde_json::from_slice::<serde_json::Value>(body).is_err(), true, "{why}: a JSON reply would be the handler's: {}", String::from_utf8_lossy(&body[..body.len().min(200)]));
    }

    #[tokio::test]
    async fn the_indicator_run_route_passes_exactly_what_is_inside_its_limit_and_refuses_the_next_byte_before_the_handler() {
        let (_port, state, stop) = start().await;
        for (len, why) in [(3 * 1024 * 1024, "3 MB"), (BODY_LIMIT - 1, "one byte under the limit"), (BODY_LIMIT, "exactly the limit")] {
            let (status, body) = through_the_router(&state, axum::body::Body::from(run_body(len))).await;
            reached_the_handler(status, &body, why);
        }
        for (len, why) in [(BODY_LIMIT + 1, "one byte over the limit"), (5 * 1024 * 1024, "5 MB")] {
            let (status, body) = through_the_router(&state, axum::body::Body::from(run_body(len))).await;
            refused_before_the_handler(status, &body, why);
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn a_body_with_no_declared_length_is_stopped_at_the_same_limit_while_it_is_read() {
        let (_port, state, stop) = start().await;
        let streamed = |len: usize| {
            let body = run_body(len);
            let chunks: Vec<Result<axum::body::Bytes, std::io::Error>> = body.chunks(64 * 1024).map(|c| Ok(axum::body::Bytes::copy_from_slice(c))).collect();
            axum::body::Body::from_stream(futures_util::stream::iter(chunks))
        };
        let (status, body) = through_the_router(&state, streamed(BODY_LIMIT)).await;
        reached_the_handler(status, &body, "streamed, exactly the limit");
        let (status, body) = through_the_router(&state, streamed(BODY_LIMIT + 1)).await;
        refused_before_the_handler(status, &body, "streamed, one byte over the limit");
        stop.cancel();
    }

    #[tokio::test]
    async fn the_handlers_own_four_megabyte_limit_on_the_bars_is_a_separate_check_inside_the_framework_limit() {
        let (_port, state, stop) = start().await;
        let max = crate::pyind::MAX_BODY;
        let (status, body) = through_the_router(&state, axum::body::Body::from(bars_body(max))).await;
        reached_the_handler(status, &body, "bars of exactly 4 MB");
        let (status, body) = through_the_router(&state, axum::body::Body::from(bars_body(max + 1))).await;
        let shown = String::from_utf8_lossy(&body[..body.len().min(200)]).into_owned();
        let json = serde_json::from_slice::<serde_json::Value>(&body).ok();
        assert_eq!((status, json.as_ref().and_then(|j| j["error"].as_str()).is_some_and(|e| e.contains("at most 4 MB"))), (StatusCode::BAD_REQUEST, true), "bars one byte past 4 MB are the handler's refusal (400, in JSON), not the framework's (413): {shown}");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_three_megabyte_indicator_request_reaches_the_handler_over_a_real_connection() {
        let (port, _state, stop) = start().await;
        let reply = client().post(format!("http://127.0.0.1:{port}/api/pyind/run")).header("Origin", format!("http://127.0.0.1:{port}")).header("content-type", "application/json").body(run_body(3 * 1024 * 1024)).send().await.expect("a body the server reads to the end is answered");
        let status = reply.status();
        let body = reply.bytes().await.unwrap();
        reached_the_handler(status, &body, "3 MB over a socket");
        stop.cancel();
    }

    #[tokio::test]
    async fn fundamentals_routes_validate_and_report() {
        let (port, _state, stop) = start().await;
        let client = client();
        let base = format!("http://127.0.0.1:{port}/api");
        assert_eq!(client.get(format!("{base}/fund/a;b")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/fund/TCS?basis=both")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/fund/TCS/export?basis=both")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/fund/TCS")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(format!("{base}/fund/TCS")).send().await.unwrap().status(), 502); // the stand-in program does not exist
        assert_eq!(client.get(format!("{base}/fund-status")).send().await.unwrap().status(), 404); // no store in this test
        assert_eq!(client.get(format!("{base}/valuation/a;b")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/valuation/TCS?basis=both")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/valuation/TCS")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(format!("{base}/valuation/TCS")).send().await.unwrap().status(), 502); // no valuation module is configured in this test
        assert_eq!(client.get(format!("{base}/flow/board")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(format!("{base}/flow/board")).send().await.unwrap().status(), 502); // the stand-in program for the board does not exist
        let post = |origin: Option<&str>, body: &str| {
            let mut r = client.post(format!("{base}/chart/explain")).body(body.to_string());
            if let Some(o) = origin {
                r = r.header("Origin", o);
            }
            r.send()
        };
        assert_eq!(client.get(format!("{base}/sentiment/TCS")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(format!("{base}/sentiment/a;b")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/sentiment/TCS?tone=2")).send().await.unwrap().status(), 400);
        assert_eq!(client.get(format!("{base}/sentiment/TCS")).send().await.unwrap().status(), 502); // the stand-in program for the page does not exist
        assert_eq!(client.get(format!("{base}/ipo")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(format!("{base}/ipo")).send().await.unwrap().status(), 502);
        // the Analyse button: the address is checked before anything runs, a hostile page is refused, and a job whose program does not exist ends as a fixed failure
        let analyse = |origin: Option<&str>, body: &str| {
            let mut r = client.post(format!("{base}/forensic")).header("content-type", "application/json").body(body.to_string());
            if let Some(o) = origin {
                r = r.header("Origin", o);
            }
            r.send()
        };
        let good = r#"{"url": "https://www.sebi.gov.in/sebi_data/attachdocs/oct-2026/1_draft.pdf", "company": "Deon Energy Limited"}"#;
        assert_eq!(client.get(format!("{base}/forensic")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(format!("{base}/forensic")).send().await.unwrap().json::<serde_json::Value>().await.unwrap()["state"], "idle");
        assert_eq!(analyse(Some("http://evil.test"), good).await.unwrap().status(), 403);
        assert_eq!(analyse(None, r#"{"url": "https://evil.test/a.pdf", "company": "Deon"}"#).await.unwrap().status(), 400);
        assert_eq!(analyse(None, r#"{"url": "https://www.sebi.gov.in/a.pdf", "company": "a;b"}"#).await.unwrap().status(), 400);
        assert_eq!(analyse(None, "{}").await.unwrap().status(), 422); // a body without the fields is not a request
        assert_eq!(analyse(None, good).await.unwrap().status(), 202);
        let mut last = serde_json::Value::Null;
        for _ in 0..100 {
            last = client.get(format!("{base}/forensic")).send().await.unwrap().json().await.unwrap();
            if last["state"] != "running" {
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        assert_eq!((last["state"].as_str(), last["error"].as_str()), (Some("failed"), Some("the analysis could not be started")));
        assert_eq!(post(Some("http://evil.test"), "{}").await.unwrap().status(), 403);
        assert_eq!(post(None, "[1]").await.unwrap().status(), 400);
        assert_eq!(post(None, "{}").await.unwrap().status(), 502); // the stand-in program for the explainer does not exist
        stop.cancel();
    }

    #[tokio::test]
    async fn the_status_api_checks_origin_and_host() {
        let (port, _state, stop) = start().await;
        let client = client();
        let url = format!("http://127.0.0.1:{port}/api/status");
        let ok = client.get(&url).send().await.unwrap();
        assert_eq!(ok.status(), 200);
        let body: serde_json::Value = ok.json().await.unwrap();
        assert_eq!(body["feed"], "on");
        assert_eq!(client.get(&url).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client.get(&url).header("Host", "evil.test").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    // ---- T6 review: who and why for an override, the new refusals, and the operation kind in the work status ----
    #[tokio::test]
    async fn an_override_without_an_operator_or_a_reason_is_refused_before_anything_else_is_looked_at() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/work/resolve");
        let post = |body: serde_json::Value| { let (c, u, o) = (client.clone(), url.clone(), origin.clone()); async move { c.post(u).header("Origin", o).json(&body).send().await.unwrap().status() } };
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "retry"})).await, 400, "no operator, no reason");
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "retry", "operator": "asha"})).await, 400, "no reason");
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "retry", "operator": "  ", "reason": "x"})).await, 400, "a blank operator");
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "retry", "operator": "asha", "reason": "x".repeat(241)})).await, 400, "a reason past its size");
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 1, "action": "retry", "operator": "asha", "reason": "looked"})).await, 409, "with both, the request is looked at (and no job holds a worker)");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_failure_with_an_unconfirmed_worker_and_a_closed_service_have_their_own_answers() {
        use crate::analyse_worker::AnalyseError;
        use axum::body::to_bytes;
        let body = |r: Response| async move { (r.status(), serde_json::from_slice::<serde_json::Value>(&to_bytes(r.into_body(), 1 << 20).await.unwrap()).unwrap()) };
        let (status, v) = body(analyse_error_response(AnalyseError::Unconfirmed(9))).await;
        assert_eq!((status, v["reason"].as_str(), v["job"].as_u64()), (StatusCode::BAD_GATEWAY, Some("unconfirmed"), Some(9)), "{v}");
        let (status, v) = body(analyse_error_response(AnalyseError::Closed)).await;
        assert_eq!((status, v["reason"].as_str()), (StatusCode::SERVICE_UNAVAILABLE, Some("shutting_down")), "{v}");
        let (status, _) = body(fund_error(FundError::Overloaded)).await;
        assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
        let (status, _) = body(fund_error(FundError::TimedOut)).await;
        assert_eq!(status, StatusCode::GATEWAY_TIMEOUT);
    }

    #[tokio::test]
    async fn all_failing_backtest_symbols_are_a_422_that_names_every_one() {
        use crate::analyse_worker::AnalyseError;
        use axum::body::to_bytes;
        let body = |r: Response| async move { (r.status(), serde_json::from_slice::<serde_json::Value>(&to_bytes(r.into_body(), 1 << 20).await.unwrap()).unwrap()) };
        let rows: Vec<(String, String)> = (0..10).map(|n| (format!("S{n}"), format!("reason {n}"))).collect();
        let (status, v) = body(analyse_error_response(AnalyseError::BacktestFailed(rows))).await;
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
        let listed: Vec<(&str, &str)> = v["symbols"].as_array().unwrap().iter().map(|r| (r["symbol"].as_str().unwrap(), r["error"].as_str().unwrap())).collect();
        assert_eq!(listed.len(), 10);
        assert_eq!(listed[9], ("S9", "reason 9"));
        assert!(v["error"].as_str().unwrap().contains("symbols"));
    }

    #[tokio::test]
    async fn the_work_status_says_what_kind_of_work_each_job_was_and_totals_each_kind() {
        let (port, _state, stop) = start().await;
        let origin = format!("http://127.0.0.1:{port}");
        let client = client();
        let _ = client.post(format!("http://127.0.0.1:{port}/api/analyse")).header("Origin", &origin).json(&serde_json::json!({"query": "SECRET-QUERY-77"})).send().await.unwrap();
        let _ = client.post(format!("http://127.0.0.1:{port}/api/backtest")).header("Origin", &origin).json(&serde_json::json!({"symbol": "SBIN"})).send().await.unwrap();
        let work = get_json(port, "/api/work").await;
        let pool = work["pools"].as_array().unwrap().iter().find(|p| p["pool"] == "analyse").cloned().expect("listed");
        let kinds: Vec<&str> = pool["recent"].as_array().unwrap().iter().filter_map(|j| j["kind"].as_str()).collect();
        assert_eq!(kinds, vec!["backtest", "view"], "newest first, each with its kind: {pool}");
        assert_eq!((pool["kinds"]["view"]["submitted"].as_u64(), pool["kinds"]["backtest"]["submitted"].as_u64()), (Some(1), Some(1)), "{pool}");
        assert_eq!(work.to_string().contains("SECRET-QUERY-77"), false, "what a person typed is not in the status");
        stop.cancel();
    }

    // ---- T6 review 2: what a client that goes away does to its request (a real HTTP connection and a stand-in worker child) ----
    fn slow_analyse() -> Option<Arc<crate::analyse_worker::AnalyseWorker>> {
        let python = ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists())?;
        let code = r#"
import json, sys, time, os
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    time.sleep(1.5)
    print(json.dumps({"id": r["id"], "ok": True, "result": {"pid": os.getpid()}}), flush=True)
"#;
        Some(Arc::new(crate::analyse_worker::AnalyseWorker::new(vec![python.into(), "-c".into(), code.into()])))
    }

    async fn analyse_pool(port: u16) -> serde_json::Value {
        let work = get_json(port, "/api/work").await;
        work["pools"].as_array().unwrap().iter().find(|p| p["pool"] == "analyse").cloned().expect("the analyse pool is listed")
    }

    #[tokio::test]
    async fn a_client_that_disconnects_from_a_running_analysis_lets_it_finish_and_the_worker_keeps_its_child() {
        let Some(analyse) = slow_analyse() else { return };
        analyse.warm().await;
        let (port, _state, stop) = start_full(PathBuf::from("no/such.duckdb"), false, Arc::new(|_s| Box::pin(async { None })), analyse).await;
        let origin = format!("http://127.0.0.1:{port}");
        let impatient = reqwest::Client::builder().default_headers(token_headers()).timeout(Duration::from_millis(500)).build().unwrap();
        let gone = impatient.post(format!("http://127.0.0.1:{port}/api/analyse")).header("Origin", &origin).json(&serde_json::json!({"query": "TCS"})).send().await;
        assert_eq!(gone.is_err(), true, "the client gave up before the 1.5 s answer");
        tokio::time::sleep(Duration::from_millis(2_500)).await; // the analysis is read-only: it finishes, and its result is discarded
        let pool = analyse_pool(port).await;
        let job = &pool["recent"][0];
        assert_eq!((job["state"].as_str(), job["abandoned"].as_bool(), job["child"].as_u64()), (Some("done"), Some(true), Some(1)), "the job ran to the end and is marked abandoned: {pool}");
        assert_eq!(pool["totals"]["cancelled"], 0, "{pool}");
        // the same child serves the next request: it was not restarted
        let r = client().post(format!("http://127.0.0.1:{port}/api/analyse")).header("Origin", &origin).json(&serde_json::json!({"query": "INFY"})).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(analyse_pool(port).await["recent"][0]["child"], 1, "no new child was started");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_client_that_disconnects_while_its_analysis_is_queued_cancels_the_queued_job_and_the_running_one_is_untouched() {
        let Some(analyse) = slow_analyse() else { return };
        analyse.warm().await;
        let (port, _state, stop) = start_full(PathBuf::from("no/such.duckdb"), false, Arc::new(|_s| Box::pin(async { None })), analyse).await;
        let origin = format!("http://127.0.0.1:{port}");
        let first = tokio::spawn({ let (o, p) = (origin.clone(), port); async move { client().post(format!("http://127.0.0.1:{p}/api/analyse")).header("Origin", o).json(&serde_json::json!({"query": "AAA"})).send().await.unwrap().status() } });
        tokio::time::sleep(Duration::from_millis(300)).await; // it is running; the next one waits
        let impatient = reqwest::Client::builder().default_headers(token_headers()).timeout(Duration::from_millis(500)).build().unwrap();
        let gone = impatient.post(format!("http://127.0.0.1:{port}/api/analyse")).header("Origin", &origin).json(&serde_json::json!({"query": "BBB"})).send().await;
        assert_eq!(gone.is_err(), true);
        assert_eq!(first.await.unwrap(), 200, "the running analysis finished normally");
        let pool = analyse_pool(port).await;
        let states: Vec<(&str, &str)> = pool["recent"].as_array().unwrap().iter().map(|j| (j["state"].as_str().unwrap_or(""), j["reason"].as_str().unwrap_or(""))).collect();
        assert_eq!(states, vec![("cancelled", "cancelled_while_queued"), ("done", "ok"), ("done", "ok")], "the queued request was cancelled when its client went; the warm-up and the first request were done: {pool}");
        stop.cancel();
    }

    #[tokio::test]
    async fn acknowledging_recovery_when_nothing_is_blocked_is_refused_and_a_bad_action_is_still_a_bad_request() {
        let (port, _state, stop) = start().await;
        let client = client();
        let origin = format!("http://127.0.0.1:{port}");
        let url = format!("http://127.0.0.1:{port}/api/work/resolve");
        let post = |body: serde_json::Value| { let (c, u, o) = (client.clone(), url.clone(), origin.clone()); async move { c.post(u).header("Origin", o).json(&body).send().await.unwrap().status() } };
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 0, "action": "acknowledge_recovery", "operator": "asha", "reason": "looked"})).await, 409, "the action is known, and nothing is blocked");
        let reply = client.post(url.clone()).header("Origin", origin.clone()).json(&serde_json::json!({"pool": "analyse", "job": 0, "action": "retry_journal", "operator": "asha", "reason": "looked"})).send().await.unwrap();
        assert_eq!(reply.status(), 409, "retry_journal is a known action, and no write has failed");
        let body: serde_json::Value = reply.json().await.unwrap();
        assert_eq!(body["reason"], "not_blocked", "it is refused as nothing being blocked (a retry of a held worker would say it holds none): {body}");
        assert_eq!(post(serde_json::json!({"pool": "analyse", "job": 0, "action": "forget", "operator": "asha", "reason": "looked"})).await, 400);
        stop.cancel();
    }

    // ---- the jobs routes: the view, a switch or a gap, run now. Names and bodies are checked here against fixed lists; the helper does the work ----
    fn good_jobs(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::JobsView => r#"{"ok":true,"data":{"supervisor":[{"name":"prices"}]}}"#,
            HelperOp::JobsSet => r#"{"ok":true,"data":{"job":{"name":"prices","enabled":false}}}"#,
            _ => r#"{"ok":true,"data":{"started":true,"job":"prices","pid":77}}"#,
        })
    }

    #[tokio::test]
    async fn jobs_routes_need_the_launch_token() {
        let (port, _state, stop, asked) = start_models(good_jobs).await;
        let plain = reqwest::Client::new();
        let base = format!("http://127.0.0.1:{port}");
        assert_eq!(plain.get(format!("{base}/api/jobs/table")).send().await.unwrap().status(), 403);
        assert_eq!(plain.put(format!("{base}/api/jobs/prices")).json(&serde_json::json!({"enabled": false})).send().await.unwrap().status(), 403);
        assert_eq!(plain.post(format!("{base}/api/jobs/prices/run")).send().await.unwrap().status(), 403);
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_bad_job_name_or_body_never_reaches_the_helper() {
        let (port, _state, stop, asked) = start_models(good_jobs).await;
        for name in ["nope", "PRICES", "prices%2Frun", "..%2Fx", "prices%20", "x".repeat(300).as_str()] {
            let r = page_request(port, Method::PUT, &format!("/api/jobs/{name}")).json(&serde_json::json!({"enabled": false})).send().await.unwrap();
            assert_eq!(r.status(), 400, "PUT {name}");
            assert_eq!(page_request(port, Method::POST, &format!("/api/jobs/{name}/run")).send().await.unwrap().status(), 400, "POST {name}");
        }
        for body in ["{}", r#"{"enabled":"no"}"#, r#"{"every_hours":0.1}"#, r#"{"every_hours":1e9}"#, r#"{"enabled":true,"x":1}"#, "not json", "[]"] {
            let r = page_request(port, Method::PUT, "/api/jobs/prices").header("content-type", "application/json").body(body.to_string()).send().await.unwrap();
            assert_eq!(r.status(), 400, "{body}");
            assert!(r.json::<serde_json::Value>().await.unwrap()["error"].is_string());
        }
        assert_eq!(page_request(port, Method::PUT, "/api/jobs/prices").json(&serde_json::json!({"pad": "x".repeat(9000)})).send().await.unwrap().status(), 413);
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn put_job_sends_name_value_words_and_answers_with_the_row() {
        let (port, _state, stop, asked) = start_models(good_jobs).await;
        let r = page_request(port, Method::PUT, "/api/jobs/prices").json(&serde_json::json!({"enabled": false, "every_hours": 24})).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"job": {"name": "prices", "enabled": false}}));
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::JobsSet, vec!["name=prices".to_string(), "enabled=false".into(), "every_hours=24".into()])]);
        stop.cancel();
        // the helper's own refusal is a 400, a fault of the store a 500, a lost answer a 503 that says the switch may have changed
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"/x/jobs.json is not a jobs file","hint":"fix it"}"#)).await;
        let r = page_request(port, Method::PUT, "/api/jobs/prices").json(&serde_json::json!({"enabled": false})).send().await.unwrap();
        assert_eq!((r.status().as_u16(), r.json::<serde_json::Value>().await.unwrap()), (400, serde_json::json!({"error": "/x/jobs.json is not a jobs file", "hint": "fix it"})));
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"the jobs file could not be changed","hint":"check .athena","fault":"store"}"#)).await;
        assert_eq!(page_request(port, Method::PUT, "/api/jobs/prices").json(&serde_json::json!({"enabled": false})).send().await.unwrap().status(), 500);
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Failed("no_answer")).await;
        let r = page_request(port, Method::PUT, "/api/jobs/prices").json(&serde_json::json!({"enabled": false})).send().await.unwrap();
        assert_eq!(r.status(), 503);
        let body = r.json::<serde_json::Value>().await.unwrap();
        assert_eq!((body["reason"].clone(), body["may_have_run"].clone()), (serde_json::json!("may_have_run"), serde_json::json!(true)));
        stop.cancel();
    }

    #[tokio::test]
    async fn run_now_is_202_started_409_with_the_holder_and_503_may_have_run() {
        let (port, _state, stop, asked) = start_models(good_jobs).await;
        let r = page_request(port, Method::POST, "/api/jobs/prices/run").send().await.unwrap();
        assert_eq!(r.status(), 202);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"started": true, "pid": 77}));
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::JobsRun, vec!["name=prices".to_string()])]);
        stop.cancel();
        let refused = r#"{"ok":true,"data":{"started":false,"refused":"nse is held by pid 5 (derivs)","lock":"nse","holder_pid":5,"holder_job":"derivs"}}"#;
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":true,"data":{"started":false,"refused":"nse is held by pid 5 (derivs)","lock":"nse","holder_pid":5,"holder_job":"derivs"}}"#)).await;
        let r = page_request(port, Method::POST, "/api/jobs/prices/run").send().await.unwrap();
        assert_eq!(r.status(), 409, "{refused}");
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "nse is held by pid 5 (derivs)", "lock": "nse", "holder_pid": 5, "holder_job": "derivs"}));
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Failed("no_answer")).await;
        let r = page_request(port, Method::POST, "/api/jobs/prices/run").send().await.unwrap();
        assert_eq!(r.status(), 503);
        let body = r.json::<serde_json::Value>().await.unwrap();
        assert_eq!((body["reason"].clone(), body["may_have_run"].clone()), (serde_json::json!("may_have_run"), serde_json::json!(true)), "the job may have started");
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Failed("start_failed")).await;
        let r = page_request(port, Method::POST, "/api/jobs/prices/run").send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["may_have_run"], false, "a helper that never started cannot have started the job");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_request_that_was_sent_and_lost_says_it_may_have_run_whatever_the_reason() {
        // expired (the deadline passed) and unconfirmed (its helper could not be ended): the change may have been made or the job started
        let cases: [(fn(HelperOp) -> HelperResult, &str); 3] = [(|_op| HelperResult::Expired { job: 1 }, "deadline"), (|_op| HelperResult::Unconfirmed { job: 1 }, "cancel_unconfirmed"), (|_op| HelperResult::Cancelled { job: 1 }, "shutting_down")];
        for (reply, reason) in cases {
            let (port, _state, stop, _asked) = start_models(reply).await;
            for (method, path) in [(Method::PUT, "/api/jobs/prices"), (Method::POST, "/api/jobs/prices/run")] {
                let request = page_request(port, method.clone(), path);
                let r = if method == Method::PUT { request.json(&serde_json::json!({"enabled": false})).send().await.unwrap() } else { request.send().await.unwrap() };
                assert_eq!(r.status(), 503, "{method} {reason}");
                let body = r.json::<serde_json::Value>().await.unwrap();
                assert_eq!((body["reason"].clone(), body["may_have_run"].clone()), (serde_json::json!(reason), serde_json::json!(true)), "{method} {reason}");
            }
            stop.cancel();
        }
        // refused at admission: nothing was sent
        let (port, _state, stop, _asked) = start_models(|_op| HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 1 })).await;
        for (method, path) in [(Method::PUT, "/api/jobs/prices"), (Method::POST, "/api/jobs/prices/run")] {
            let request = page_request(port, method.clone(), path);
            let r = if method == Method::PUT { request.json(&serde_json::json!({"enabled": false})).send().await.unwrap() } else { request.send().await.unwrap() };
            let body = r.json::<serde_json::Value>().await.unwrap();
            assert_eq!((body["reason"].clone(), body["may_have_run"].clone()), (serde_json::json!("queue_full"), serde_json::json!(false)), "{method}");
        }
        // a read changes nothing
        let (port, _state, stop2, _asked) = start_models(|_op| HelperResult::Expired { job: 1 }).await;
        let r = page_request(port, Method::GET, "/api/jobs/table").send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["may_have_run"], false);
        stop.cancel();
        stop2.cancel();
    }

    #[tokio::test]
    async fn an_answer_that_is_neither_started_nor_a_refusal_is_not_a_conflict() {
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":true,"data":{"started":false}}"#)).await;
        let r = page_request(port, Method::POST, "/api/jobs/prices/run").send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["reason"], "bad_reply");
        stop.cancel();
    }

    #[tokio::test]
    async fn the_jobs_table_is_not_taken_for_a_job_named_table() {
        let (port, _state, stop, asked) = start_models(good_jobs).await;
        let r = page_request(port, Method::GET, "/api/jobs/table").send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"supervisor": [{"name": "prices"}]}));
        let put = page_request(port, Method::PUT, "/api/jobs/table").json(&serde_json::json!({"enabled": false})).send().await.unwrap();
        assert_eq!(put.status(), 400);
        assert_eq!(put.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "unknown job"}));
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::JobsView, vec![])], "only the view reached the helper");
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"no such tool","hint":"x"}"#)).await;
        assert_eq!(page_request(port, Method::GET, "/api/jobs/table").send().await.unwrap().status(), 502);
        stop.cancel();
    }

    // ---- which routes need the launch token ----
    /// Every `/api/` route of the router, with a concrete path for it and whether reading it is public. A new route must be added here on purpose.
    const ROUTES: &[(&str, &str, bool)] = &[
        ("/api/status", "/api/status", true),
        ("/api/derivs/underlyings", "/api/derivs/underlyings", true),
        ("/api/derivs/expiries", "/api/derivs/expiries", true),
        ("/api/derivs/chain", "/api/derivs/chain", true),
        ("/api/derivs/futures", "/api/derivs/futures", true),
        ("/api/derivs/quotes", "/api/derivs/quotes", true),
        ("/api/fund/:symbol/export", "/api/fund/SBIN/export", true),
        ("/api/jobs", "/api/jobs", false),
        ("/api/bars", "/api/bars", false),
        ("/api/data-source", "/api/data-source", false),
        ("/api/analysis", "/api/analysis", false),
        ("/api/known", "/api/known", false),
        ("/api/screen", "/api/screen", false),
        ("/api/calendar", "/api/calendar", false),
        ("/api/indices", "/api/indices", false),
        ("/api/search", "/api/search", false),
        ("/api/watchlists", "/api/watchlists", false),
        ("/api/screens", "/api/screens", false),
        ("/api/formulas", "/api/formulas", false),
        ("/api/strategies", "/api/strategies", false),
        ("/api/pyind", "/api/pyind", false),
        ("/api/pyind/enable", "/api/pyind/enable", false),
        ("/api/pyind/disable", "/api/pyind/disable", false),
        ("/api/pyind/run", "/api/pyind/run", false),
        ("/api/drawings/:symbol", "/api/drawings/SBIN", false),
        ("/api/analyse", "/api/analyse", false),
        ("/api/backtest", "/api/backtest", false),
        ("/api/work", "/api/work", false),
        ("/api/work/resolve", "/api/work/resolve", false),
        ("/api/fund-status", "/api/fund-status", false),
        ("/api/fund-fetch", "/api/fund-fetch", false),
        ("/api/fund-fetch/:symbol", "/api/fund-fetch/SBIN", false),
        ("/api/fund/:symbol", "/api/fund/SBIN", false),
        ("/api/valuation/:symbol", "/api/valuation/SBIN", false),
        ("/api/flow/board", "/api/flow/board", false),
        ("/api/portfolio", "/api/portfolio", false),
        ("/api/models/status", "/api/models/status", false),
        ("/api/models/keys/:provider", "/api/models/keys/openai", false),
        ("/api/models/settings", "/api/models/settings", false),
        ("/api/models/picker", "/api/models/picker", false),
        ("/api/models/picks", "/api/models/picks", false),
        ("/api/models/custom/:id", "/api/models/custom/ollama", false),
        ("/api/models/custom/:id/key", "/api/models/custom/ollama/key", false),
        ("/api/models/check", "/api/models/check", false),
        ("/api/models/refresh", "/api/models/refresh", false),
        ("/api/connections", "/api/connections", false),
        ("/api/brokers/guide", "/api/brokers/guide", false),
        ("/api/models/agents/:name/login", "/api/models/agents/codex/login", false),
        ("/api/models/agents/:name/ack", "/api/models/agents/codex/ack", false),
        ("/api/models/oauth/openrouter", "/api/models/oauth/openrouter", false),
        ("/api/setup", "/api/setup", false),
        ("/api/jobs/table", "/api/jobs/table", false),
        ("/api/jobs/:name", "/api/jobs/prices", false),
        ("/api/jobs/:name/run", "/api/jobs/prices/run", false),
        ("/api/chat", "/api/chat", false),
        ("/api/chat/job", "/api/chat/job", false),
        ("/api/chat/confirm", "/api/chat/confirm", false),
        ("/api/chat/history", "/api/chat/history", false),
        ("/api/chat/settings", "/api/chat/settings", false),
        ("/api/chart/explain", "/api/chart/explain", false),
        ("/api/sentiment/:symbol", "/api/sentiment/SBIN", false),
        ("/api/ipo", "/api/ipo", false),
        ("/api/forensic", "/api/forensic", false),
        ("/api/notebook", "/api/notebook", false),
        ("/api/verdict-job", "/api/verdict-job", false),
        ("/api/verdict/:symbol", "/api/verdict/SBIN", false),
        ("/api/layouts", "/api/layouts", false),
        ("/api/layouts/:name", "/api/layouts/Mine", false),
    ];

    #[test]
    fn access_table_has_three_public_reads_and_everything_else_private() {
        for path in ["/api/status", "/api/derivs/chain", "/api/fund/SBIN/export"] {
            assert_eq!(access(&Method::GET, path), Access::Public, "GET {path}");
            assert_eq!(access(&Method::HEAD, path), Access::Public, "HEAD {path}");
            for method in [Method::POST, Method::PUT, Method::DELETE, Method::PATCH, Method::OPTIONS] {
                assert_eq!(access(&method, path), Access::Private, "{method} {path}");
            }
        }
        for path in ["/api/statusx", "/api/status/", "/api/derivs", "/api/derivsx/chain", "/api/fund/SBIN", "/api/fund/export", "/api/fund//export", "/api/fund/SBIN/export/x", "/api/fund/A/B/export",
            "/api/portfolio", "/api/jobs", "/api/layouts", "/api/models/status", "/api/models/keys/openai"] {
            assert_eq!(access(&Method::GET, path), Access::Private, "GET {path}");
        }
        assert_eq!(access(&Method::POST, "/api/backtest"), Access::Private);
        assert_eq!(access(&Method::PUT, "/api/watchlists"), Access::Private);
        for path in ["/", "/index.html", "/assets/x.js", "/ws"] {
            assert_eq!(access(&Method::GET, path), Access::Public, "outside /api/: {path}");
        }
    }

    #[test]
    fn every_route_in_the_router_is_classified() {
        let code = include_str!("server.rs").split("mod tests {").next().unwrap();
        let found: Vec<&str> = code.split(".route(\"").skip(1).map(|r| r.split('"').next().unwrap()).collect();
        assert_eq!(code.matches(".route(").count(), found.len(), "a route whose path is not a literal on its line cannot be checked");
        assert_eq!(code.matches(".nest(").count() + code.matches(".nest_service(").count() + code.matches(".merge(").count(), 0, "routes added some other way cannot be checked");
        let api: std::collections::BTreeSet<&str> = found.iter().copied().filter(|p| p.starts_with("/api")).collect();
        let listed: std::collections::BTreeSet<&str> = ROUTES.iter().map(|r| r.0).collect();
        assert_eq!(api, listed, "classify each new route in ROUTES");
        for (pattern, concrete, public) in ROUTES {
            assert_eq!(access(&Method::GET, concrete) == Access::Public, *public, "{pattern}");
        }
    }

    #[tokio::test]
    async fn every_private_route_refuses_every_method_without_the_token() {
        let (source, calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::ZERO);
        let (port, state, stop) = start_portfolio(source).await;
        let plain = reqwest::Client::new();
        for (_, path, public) in ROUTES.iter().chain([("", "/api/nope", false), ("", "/api/models/keys/openai", false)].iter()) {
            for method in [Method::GET, Method::POST, Method::PUT, Method::DELETE] {
                if *public && method == Method::GET {
                    continue;
                }
                let r = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("content-type", "application/json").body("{}").send().await.unwrap();
                assert_eq!(r.status(), 403, "{method} {path}");
                let body = r.text().await.unwrap();
                assert!(!body.contains(state.token.as_str()), "{method} {path}");
                let v: serde_json::Value = serde_json::from_str(&body).unwrap();
                assert_eq!(v, serde_json::json!({"error": "launch token missing or wrong", "code": "token", "hint": "reload the page"}), "{method} {path}");
            }
        }
        assert_eq!(calls.load(Ordering::SeqCst), 0, "a refused request never reaches the broker");
        stop.cancel();
    }

    #[tokio::test]
    async fn private_routes_refuse_a_request_without_the_token_and_serve_one_with_it() {
        let (source, _calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::ZERO);
        let (port, _state, stop) = start_portfolio(source).await;
        let plain = reqwest::Client::new();
        for (method, path) in [(Method::GET, "/api/portfolio"), (Method::GET, "/api/jobs"), (Method::PUT, "/api/watchlists"), (Method::GET, "/api/layouts")] {
            let ask = || plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("Origin", format!("http://127.0.0.1:{port}")).body(r#"{"version":1,"lists":[]}"#);
            let none = ask().send().await.unwrap();
            assert_eq!(none.status(), 403, "{path}");
            assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token", "{path}");
            let wrong = "f".repeat(64);
            assert_eq!(ask().header(TOKEN_HEADER, wrong).send().await.unwrap().status(), 403, "{path}");
            assert_ne!(with_token(ask()).send().await.unwrap().status(), 403, "{path}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_is_refused_without_the_token() {
        let (source, calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::ZERO);
        let (port, _state, stop) = start_portfolio(source).await;
        let r = reqwest::get(format!("http://127.0.0.1:{port}/api/portfolio")).await.unwrap();
        assert_eq!(r.status(), 403);
        assert_eq!(calls.load(Ordering::SeqCst), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn public_reads_need_no_token() {
        let (port, _state, stop) = start().await;
        let plain = reqwest::Client::new();
        assert_eq!(plain.get(format!("http://127.0.0.1:{port}/api/status")).send().await.unwrap().status(), 200);
        assert_eq!(plain.head(format!("http://127.0.0.1:{port}/api/status")).send().await.unwrap().status(), 200);
        for path in ["/api/derivs/underlyings", "/api/fund/SBIN/export"] {
            assert_ne!(plain.get(format!("http://127.0.0.1:{port}{path}")).send().await.unwrap().status(), 403, "{path}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn a_foreign_origin_is_refused_even_with_the_token() {
        let (port, _state, stop) = start().await;
        let url = format!("http://127.0.0.1:{port}/api/backtest");
        let post = || with_token(reqwest::Client::new().post(&url)).json(&serde_json::json!({"symbol": "SBIN"}));
        let r = post().header("Origin", "http://evil.test").send().await.unwrap();
        assert_eq!(r.status(), 403);
        assert_eq!(r.text().await.unwrap(), "", "the Origin refusal, not the token's");
        assert_eq!(post().header("Sec-Fetch-Site", "cross-site").send().await.unwrap().status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_saved_strategy_is_looked_up_in_the_lists_folder_the_terminal_runs_with() {
        let (port, state, stop) = start().await;
        let url = format!("http://127.0.0.1:{port}/api/backtest");
        let origin = format!("http://127.0.0.1:{port}");
        let ask = |name: &str| with_token(reqwest::Client::new().post(&url)).header("Origin", &origin).json(&serde_json::json!({"symbols": ["SBIN"], "saved": name})).send();
        let said = |r: reqwest::Response| async move { (r.status(), r.json::<serde_json::Value>().await.unwrap_or_default()["error"].as_str().unwrap_or("").to_string()) };
        let (status, error) = said(ask("Mine").await.unwrap()).await;
        assert_eq!(status, 400, "{error}");
        assert!(error.contains("no saved strategy"), "this terminal's folder has none, whatever any other folder holds: {error}");
        state.lists.put(STRATEGIES, br#"{"version":1,"strategies":[{"name":"Typed","form":{"entry":"close > 1"}},{"name":"Mine","form":{},"tree":{"name":"Mine"}}]}"#).unwrap();
        let (status, error) = said(ask("typed").await.unwrap()).await;
        assert_eq!(status, 400);
        assert!(error.contains("no strategy tree"), "{error}");
        let (status, error) = said(ask("mine").await.unwrap()).await;
        assert_ne!(status, 400, "a saved strategy of this folder reaches the worker (which here cannot start): {error}");
        stop.cancel();
    }

    #[tokio::test]
    async fn the_backtest_route_still_needs_the_launch_token() {
        let (port, _state, stop) = start().await;
        let url = format!("http://127.0.0.1:{port}/api/backtest");
        let origin = format!("http://127.0.0.1:{port}");
        let dated = serde_json::json!({"symbols": ["SBIN", "TCS"], "from": "2019-01-01", "to": "2023-12-31"});
        // no token (or a wrong one): 403 before the body is looked at, so a bad body and a good one are refused alike
        for body in [dated.clone(), serde_json::json!({"symbols": ["a;b"], "from": "nonsense"})] {
            let plain = reqwest::Client::new().post(&url).header("Origin", &origin).json(&body).send().await.unwrap();
            assert_eq!(plain.status(), 403);
            assert_eq!(plain.json::<serde_json::Value>().await.unwrap()["code"], "token");
            let wrong = reqwest::Client::new().post(&url).header("Origin", &origin).header(TOKEN_HEADER, "f".repeat(64)).json(&body).send().await.unwrap();
            assert_eq!(wrong.status(), 403);
        }
        // with the token a refused body is 400 with its reason, before the worker is asked; a good one reaches the worker (here one that cannot start: 502)
        let ask = |body: serde_json::Value| with_token(reqwest::Client::new().post(&url)).header("Origin", &origin).json(&body).send();
        let bad = ask(serde_json::json!({"symbols": ["SBIN"], "from": "2024-02-01", "to": "2024-01-01"})).await.unwrap();
        assert_eq!(bad.status(), 400);
        assert_eq!(bad.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "the start date is after the end date"}));
        assert_eq!(ask(serde_json::json!({"symbols": ["a;b"]})).await.unwrap().status(), 400);
        for wrong in [serde_json::json!({"symbols": "SBIN"}), serde_json::json!({"symbol": "SBIN", "from": 20240101}), serde_json::json!([1])] {
            let r = ask(wrong.clone()).await.unwrap();
            assert_eq!(r.status(), 400, "{wrong}");
            assert!(r.json::<serde_json::Value>().await.unwrap()["error"].as_str().unwrap().contains("JSON"), "{wrong}"); // a reason in the usual shape, not a plain-text rejection
        }
        let huge = serde_json::json!({"symbol": "SBIN", "strategy": {"name": "x".repeat(200_000)}});
        assert_eq!(ask(huge).await.unwrap().status(), 413, "the route's own body limit, not the framework's 2 MB");
        assert_eq!(ask(dated).await.unwrap().status(), 502);
        stop.cancel();
    }

    // ---- the page carries the launch token, and only a request that names this server gets it ----
    #[test]
    fn inject_token_puts_one_meta_tag_before_the_head_end() {
        let token = LaunchToken::fixed("abc");
        let meta = r#"<meta name="athena-token" content="abc">"#;
        assert_eq!(inject_token("<head><t></head><body></head>", &token), Some(format!("<head><t>{meta}</head><body></head>")));
        assert_eq!(inject_token("<HEAD>\u{20b9}</HEAD>", &token), Some(format!("<HEAD>\u{20b9}{meta}</HEAD>")));
        assert_eq!(inject_token("<body>no head</body>", &token), None);
    }

    #[tokio::test]
    async fn the_page_carries_the_launch_token_and_is_not_cached() {
        let (port, state, stop) = start().await;
        for path in ["/", "/index.html"] {
            let r = opened(port, path).await;
            assert_eq!(r.status(), 200, "{path}");
            let header = |n: &str| r.headers().get(n).and_then(|v| v.to_str().ok()).map(str::to_string);
            assert_eq!(header("cache-control").as_deref(), Some("no-store"), "{path}");
            assert_eq!(header("referrer-policy").as_deref(), Some("no-referrer"), "{path}");
            assert!(header("content-type").unwrap().starts_with("text/html"), "{path}");
            let body = r.text().await.unwrap();
            let meta = format!(r#"<meta name="athena-token" content="{}"></head>"#, state.token.as_str());
            assert_eq!(body.matches(&meta).count(), 1, "{path}: {body}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn a_page_that_cannot_carry_the_token_says_why() {
        let (port, state, stop) = start().await;
        std::fs::write(state.web_dir.join("index.html"), "<body>old</body>").unwrap();
        let r = opened(port, "/").await;
        assert_eq!(r.status(), 500);
        assert_eq!(r.text().await.unwrap(), "the page has no head element; rebuild it with npm --prefix terminal/web run build");
        std::fs::remove_file(state.web_dir.join("index.html")).unwrap();
        assert_eq!(opened(port, "/").await.status(), 404);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_page_is_refused_to_a_foreign_host_and_never_carries_the_token() {
        let (port, state, stop) = start().await;
        for path in ["/".to_string(), "/index.html".to_string(), format!("/?k={TEST_OPEN_KEY}")] {
            let r = unfollowing().get(format!("http://127.0.0.1:{port}{path}")).header("cookie", open_cookie(port)).header("Host", format!("evil.test:{port}")).send().await.unwrap();
            assert_eq!(r.status(), 403, "{path}");
            assert!(r.headers().get("set-cookie").is_none(), "{path}");
            assert!(!r.text().await.unwrap().contains(state.token.as_str()), "{path}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn a_foreign_host_is_refused_on_every_path() {
        let (port, state, stop) = start().await;
        std::fs::create_dir_all(state.web_dir.join("assets")).unwrap();
        std::fs::write(state.web_dir.join("assets/x.js"), "1").unwrap();
        for path in ["/", "/assets/x.js", "/api/status", "/ws"] {
            let url = format!("http://127.0.0.1:{port}{path}");
            let r = with_token(reqwest::Client::new().get(&url)).header("Host", format!("evil.test:{port}")).send().await.unwrap();
            assert_eq!(r.status(), 403, "{path}");
        }
        assert_eq!(reqwest::get(format!("http://127.0.0.1:{port}/assets/x.js")).await.unwrap().status(), 200, "a good Host still gets static files");
        let mut ws = ws_request(port, &format!("http://127.0.0.1:{port}"));
        ws.headers_mut().insert("Host", format!("evil.test:{port}").parse().unwrap());
        assert!(tokio_tungstenite::connect_async(ws).await.is_err());
        stop.cancel();
    }

    // ---- the page is given only to whoever opened it from the launcher's link ----

    #[tokio::test]
    async fn without_the_open_cookie_the_page_says_how_to_reopen_and_carries_no_token() {
        let (port, state, stop) = start().await;
        let other_port = port.wrapping_add(1);
        for path in ["/", "/index.html"] {
            for cookie in [
                None,
                Some(format!("athena_open_{port}={}", "0".repeat(64))),
                Some(format!("athena_open_{port}=")),
                Some(format!("athena_open_{other_port}={TEST_OPEN_KEY}")),
                Some(format!("athena_open={TEST_OPEN_KEY}")),
                Some(format!("athena_open_{port}={TEST_TOKEN}")),
            ] {
                let mut r = client().get(format!("http://127.0.0.1:{port}{path}"));
                if let Some(c) = &cookie {
                    r = r.header("cookie", c);
                }
                let r = r.send().await.unwrap();
                assert_eq!(r.status(), 403, "{path} {cookie:?}");
                assert!(r.headers().get("set-cookie").is_none(), "{path} {cookie:?}");
                assert_eq!(r.headers()["cache-control"], "no-store", "{path} {cookie:?}");
                let body = r.text().await.unwrap();
                assert!(body.contains("the launcher's link") && body.contains("scripts\\terminal.ps1"), "{path} {cookie:?}: {body}");
                assert!(!body.contains(state.token.as_str()) && !body.contains(state.open_key.as_str()), "{path} {cookie:?}: {body}");
            }
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn the_launchers_link_answers_303_with_a_strict_cookie() {
        let (port, state, stop) = start().await;
        for path in ["/", "/index.html"] {
            let r = unfollowing().get(format!("http://127.0.0.1:{port}{path}?k={TEST_OPEN_KEY}")).send().await.unwrap();
            assert_eq!(r.status(), 303, "{path}");
            assert_eq!(r.headers()["location"], "/", "{path}");
            assert_eq!(r.headers()["set-cookie"].to_str().unwrap(), format!("athena_open_{port}={TEST_OPEN_KEY}; HttpOnly; SameSite=Strict; Path=/"), "{path}");
            assert_eq!(r.headers()["cache-control"], "no-store", "{path}");
            assert_eq!(r.headers()["referrer-policy"], "no-referrer", "{path}");
            assert!(!r.text().await.unwrap().contains(state.token.as_str()), "{path}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn a_wrong_open_key_is_refused_and_sets_no_cookie() {
        let (port, state, stop) = start().await;
        let wrong = ["0".repeat(64), String::new(), TEST_OPEN_KEY.to_uppercase(), format!("{TEST_OPEN_KEY}0"), TEST_OPEN_KEY[..63].to_string(), TEST_TOKEN.to_string()];
        for path in ["/", "/index.html"] {
            for k in &wrong {
                // judged by the link alone: a cookie from before does not carry a wrong link through
                for cookie in [String::new(), open_cookie(port)] {
                    let r = unfollowing().get(format!("http://127.0.0.1:{port}{path}?k={k}")).header("cookie", &cookie).send().await.unwrap();
                    assert_eq!(r.status(), 403, "{path} {k:?}");
                    assert!(r.headers().get("set-cookie").is_none(), "{path} {k:?}");
                    let body = r.text().await.unwrap();
                    assert!(body.contains("the launcher's link") && !body.contains(state.token.as_str()), "{path} {k:?}");
                }
            }
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn the_keyed_link_is_refused_to_a_fetch_or_an_embed_from_elsewhere() {
        let (port, _state, stop) = start().await;
        let r = unfollowing().get(format!("http://127.0.0.1:{port}/?k={TEST_OPEN_KEY}")).header("sec-fetch-mode", "no-cors").header("sec-fetch-site", "cross-site").send().await.unwrap();
        assert_eq!(r.status(), 403);
        assert!(r.headers().get("set-cookie").is_none());
        stop.cancel();
    }

    #[tokio::test]
    async fn the_open_cookie_is_found_among_other_cookies_and_gives_the_page_with_the_token() {
        let (port, state, stop) = start().await;
        let cookies = format!("a=1; athena_open_{port}=stale; {}; b=2", open_cookie(port)); // another server on this address may have set one of the same name
        let r = reqwest::Client::new().get(format!("http://127.0.0.1:{port}/")).header("cookie", cookies).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert!(r.text().await.unwrap().contains(state.token.as_str()));
        stop.cancel();
    }

    // ---- the link the server opens itself carries a single-use code, not the key: the opener's command line can be read ----

    /// The value of `k` in a launch link.
    fn k_of(link: &str) -> String {
        link.split_once("/?k=").expect("a launch link").1.to_string()
    }

    #[tokio::test]
    async fn the_openers_code_gives_the_cookie_once_and_is_refused_after() {
        let (port, state, stop) = start().await;
        let link = state.open_code.issue(port).unwrap();
        assert!(!link.contains(state.open_key.as_str()), "the opener is not given the open key");
        let r = unfollowing().get(&link).send().await.unwrap();
        assert_eq!(r.status(), 303);
        assert_eq!(r.headers()["location"], "/");
        assert_eq!(r.headers()["set-cookie"].to_str().unwrap(), format!("athena_open_{port}={TEST_OPEN_KEY}; HttpOnly; SameSite=Strict; Path=/"), "the cookie carries the key, not the code");
        for path in [format!("/?k={}", k_of(&link)), format!("/index.html?k={}", k_of(&link))] {
            let again = unfollowing().get(format!("http://127.0.0.1:{port}{path}")).send().await.unwrap();
            assert_eq!(again.status(), 403, "{path}");
            assert!(again.headers().get("set-cookie").is_none(), "{path}");
            assert!(again.text().await.unwrap().contains("the launcher's link"), "{path}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn nothing_but_opening_the_openers_link_uses_its_code_up() {
        let (port, state, stop) = start().await;
        let link = state.open_code.issue(port).unwrap();
        let code = k_of(&link);
        for k in [String::new(), "0".repeat(64), code[..63].to_string()] {
            assert_eq!(unfollowing().get(format!("http://127.0.0.1:{port}/?k={k}")).send().await.unwrap().status(), 403, "{k:?}");
        }
        // the key's own link, a HEAD (a link preview), a fetch from another site, a foreign host, and the code as a cookie
        assert_eq!(unfollowing().get(format!("http://127.0.0.1:{port}/?k={TEST_OPEN_KEY}")).send().await.unwrap().status(), 303);
        let head = unfollowing().head(&link).send().await.unwrap();
        assert!(head.status() == 403 && head.headers().get("set-cookie").is_none());
        assert_eq!(unfollowing().get(&link).header("sec-fetch-mode", "no-cors").header("sec-fetch-site", "cross-site").send().await.unwrap().status(), 403);
        assert_eq!(unfollowing().get(&link).header("Host", format!("evil.test:{port}")).send().await.unwrap().status(), 403);
        assert_eq!(unfollowing().get(format!("http://127.0.0.1:{port}/")).header("cookie", format!("athena_open_{port}={code}")).send().await.unwrap().status(), 403, "the code is not the cookie");
        assert_eq!(unfollowing().get(&link).send().await.unwrap().status(), 303, "the code was still there");
        stop.cancel();
    }

    #[tokio::test]
    async fn the_keys_own_link_keeps_working_before_and_after_the_code_is_spent() {
        let (port, state, stop) = start().await;
        let by_key = format!("http://127.0.0.1:{port}/?k={TEST_OPEN_KEY}");
        let link = state.open_code.issue(port).unwrap();
        for _ in 0..3 {
            assert_eq!(unfollowing().get(&by_key).send().await.unwrap().status(), 303);
        }
        assert_eq!(unfollowing().get(&link).send().await.unwrap().status(), 303);
        for _ in 0..3 {
            assert_eq!(unfollowing().get(&by_key).send().await.unwrap().status(), 303);
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn the_open_key_does_not_stand_in_for_the_launch_token() {
        let (port, _state, stop) = start().await;
        let r = reqwest::Client::new().get(format!("http://127.0.0.1:{port}/api/layouts")).header(TOKEN_HEADER, TEST_OPEN_KEY).header("cookie", open_cookie(port)).send().await.unwrap();
        assert_eq!(r.status(), 403);
        stop.cancel();
    }

    #[tokio::test]
    async fn no_api_reply_contains_the_token() {
        let (port, state, stop) = start().await;
        for path in ["/api/status", "/api/work"] {
            let r = with_token(reqwest::Client::new().get(format!("http://127.0.0.1:{port}{path}"))).send().await.unwrap();
            assert_eq!(r.status(), 200, "{path}");
            assert!(!format!("{:?}", r.headers()).contains(state.token.as_str()), "{path}");
            assert!(!r.text().await.unwrap().contains(state.token.as_str()), "{path}");
        }
        stop.cancel();
    }

    // ---- the portfolio column: GET /api/portfolio through the warm helper, kept 30 s ----
    use crate::helper::HelperResult;
    use std::sync::atomic::{AtomicUsize, Ordering};

    const GOOD: &str = r#"{"ok":true,"data":{"funds":{"cash":1000.5},"holdings":[{"symbol":"TCS","qty":3}]},"as_of":"2026-12-19"}"#;

    /// A stand-in for the helper that counts how often it is asked and answers with `reply` after `delay`.
    fn counting(reply: HelperResult, delay: Duration) -> (crate::portfolio::PortfolioSource, Arc<AtomicUsize>) {
        let calls = Arc::new(AtomicUsize::new(0));
        let seen = calls.clone();
        let source: crate::portfolio::PortfolioSource = Arc::new(move || {
            seen.fetch_add(1, Ordering::SeqCst);
            let reply = reply.clone();
            Box::pin(async move {
                tokio::time::sleep(delay).await;
                reply
            })
        });
        (source, calls)
    }

    async fn get_portfolio(port: u16) -> reqwest::Response {
        client().get(format!("http://127.0.0.1:{port}/api/portfolio")).header("Origin", format!("http://127.0.0.1:{port}")).send().await.unwrap()
    }

    #[tokio::test]
    async fn portfolio_route_is_refused_for_a_foreign_origin() {
        let (source, calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::ZERO);
        let (port, _state, stop) = start_portfolio(source).await;
        let r = client().get(format!("http://127.0.0.1:{port}/api/portfolio")).header("Origin", "http://evil.example").send().await.unwrap();
        assert_eq!(r.status(), 403);
        assert_eq!(calls.load(Ordering::SeqCst), 0, "a refused request never reaches the broker");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_serves_the_helper_data_with_fetched_at() {
        let (source, calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::ZERO);
        let (port, _state, stop) = start_portfolio(source).await;
        let r = get_portfolio(port).await;
        assert_eq!(r.status(), 200);
        let body: serde_json::Value = r.json().await.unwrap();
        assert_eq!(body["funds"]["cash"], 1000.5);
        assert_eq!(body["holdings"][0]["symbol"], "TCS");
        let at = body["fetched_at"].as_str().expect("fetched_at is text");
        assert!(at.ends_with('Z') && chrono::DateTime::parse_from_rfc3339(at).is_ok(), "RFC 3339 UTC: {at}");
        assert!(body.get("ok").is_none() && body.get("data").is_none(), "the envelope's data, not the envelope: {body}");
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_caches_for_thirty_seconds() {
        let (source, calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::ZERO);
        let (port, state, stop) = start_portfolio(source).await;
        let first: serde_json::Value = get_portfolio(port).await.json().await.unwrap();
        let second: serde_json::Value = get_portfolio(port).await.json().await.unwrap();
        assert_eq!(calls.load(Ordering::SeqCst), 1, "the second request is served from the kept answer");
        assert_eq!(first, second);
        state.portfolio.advance_clock(Duration::from_secs(29));
        get_portfolio(port).await;
        assert_eq!(calls.load(Ordering::SeqCst), 1, "29 s is still inside the 30 s");
        state.portfolio.advance_clock(Duration::from_secs(2));
        get_portfolio(port).await;
        assert_eq!(calls.load(Ordering::SeqCst), 2, "31 s on, the helper is asked again");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_reports_a_failed_envelope_as_502_and_keeps_it_for_thirty_seconds() {
        let (source, calls) = counting(HelperResult::Output(br#"{"ok":false,"error":"no broker session","hint":"athena broker login"}"#.to_vec()), Duration::ZERO);
        let (port, state, stop) = start_portfolio(source).await;
        let r = get_portfolio(port).await;
        assert_eq!(r.status(), 502);
        let body: serde_json::Value = r.json().await.unwrap();
        assert_eq!((body["error"].as_str(), body["hint"].as_str()), (Some("no broker session"), Some("athena broker login")), "{body}");
        assert_eq!(get_portfolio(port).await.status(), 502);
        assert_eq!(calls.load(Ordering::SeqCst), 1, "a broker that answers with a failure is asked once, not once per request");
        state.portfolio.advance_clock(Duration::from_secs(29));
        assert_eq!(get_portfolio(port).await.status(), 502);
        assert_eq!(calls.load(Ordering::SeqCst), 1, "29 s on, still the kept 502");
        state.portfolio.advance_clock(Duration::from_secs(2));
        assert_eq!(get_portfolio(port).await.status(), 502);
        assert_eq!(calls.load(Ordering::SeqCst), 2, "31 s on, the helper is asked again");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_keeps_a_helper_failure_and_a_missed_deadline_for_thirty_seconds_too() {
        for (reply, reason) in [
            (HelperResult::Expired { job: 3 }, "deadline"),
            (HelperResult::Failed("start_failed"), "helper_failed"),
            (HelperResult::Output(b"not json".to_vec()), "bad_reply"),
            (HelperResult::Unconfirmed { job: 4 }, "cancel_unconfirmed"),
        ] {
            let kept = reason != "cancel_unconfirmed"; // the work was cancelled and not confirmed gone: nothing is known about the broker, so the next request asks again
            let (source, calls) = counting(reply, Duration::ZERO);
            let (port, state, stop) = start_portfolio(source).await;
            for _ in 0..3 {
                let r = get_portfolio(port).await;
                assert_eq!(r.status(), 503, "{reason}");
                let body: serde_json::Value = r.json().await.unwrap();
                assert_eq!(body["reason"], reason, "{body}");
            }
            assert_eq!(calls.load(Ordering::SeqCst), if kept { 1 } else { 3 }, "{reason}");
            if kept {
                state.portfolio.advance_clock(Duration::from_secs(31));
                get_portfolio(port).await;
                assert_eq!(calls.load(Ordering::SeqCst), 2, "{reason}: asked again after 30 s");
            }
            stop.cancel();
        }
    }

    #[tokio::test]
    async fn portfolio_route_reports_a_busy_helper_as_503_json() {
        let (source, calls) = counting(HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 8 }), Duration::ZERO);
        let (port, _state, stop) = start_portfolio(source).await;
        let r = get_portfolio(port).await;
        assert_eq!(r.status(), 503);
        let body: serde_json::Value = r.json().await.unwrap();
        assert_eq!((body["error"].as_str(), body["reason"].as_str()), (Some("the portfolio could not be read now"), Some("queue_full")), "{body}");
        assert_eq!(get_portfolio(port).await.status(), 503);
        assert_eq!(calls.load(Ordering::SeqCst), 2, "a refusal before the helper is never kept: nothing was asked of the broker");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_reports_an_expired_helper_as_503_with_its_reason() {
        let (source, _calls) = counting(HelperResult::Expired { job: 3 }, Duration::ZERO);
        let (port, _state, stop) = start_portfolio(source).await;
        let r = get_portfolio(port).await;
        assert_eq!(r.status(), 503);
        let body: serde_json::Value = r.json().await.unwrap();
        assert_eq!(body["reason"], "deadline", "{body}");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_never_runs_the_command_itself_when_the_helper_cannot_start() {
        // the real helper type, with a command that cannot start: for the other pages that leaves the command to be run directly, for the portfolio it is a 503
        let helpers = Arc::new(crate::helper::Helpers::new(vec!["no-such-program-xyz".into()], 1));
        let (port, _state, stop) = start_portfolio(crate::portfolio::PortfolioCache::source_from(helpers)).await;
        let r = get_portfolio(port).await;
        assert_eq!(r.status(), 503);
        let body: serde_json::Value = r.json().await.unwrap();
        assert_eq!((body["error"].as_str(), body["reason"].as_str()), (Some("the portfolio could not be read now"), Some("helper_failed")), "{body}");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_gives_parallel_requests_one_helper_call() {
        let (source, calls) = counting(HelperResult::Output(GOOD.as_bytes().to_vec()), Duration::from_millis(400));
        let (port, _state, stop) = start_portfolio(source).await;
        let mut all = Vec::new();
        for _ in 0..24 {
            all.push(tokio::spawn(get_portfolio(port)));
        }
        for r in all {
            assert_eq!(r.await.unwrap().status(), 200);
        }
        assert_eq!(calls.load(Ordering::SeqCst), 1, "two broker logins at once can end each other's session");
        stop.cancel();
    }

    #[tokio::test]
    async fn portfolio_route_gives_parallel_requests_one_failed_call_too() {
        let (source, calls) = counting(HelperResult::Expired { job: 1 }, Duration::from_millis(400));
        let (port, _state, stop) = start_portfolio(source).await;
        let mut all = Vec::new();
        for _ in 0..12 {
            all.push(tokio::spawn(get_portfolio(port)));
        }
        for r in all {
            assert_eq!(r.await.unwrap().status(), 503);
        }
        assert_eq!(calls.load(Ordering::SeqCst), 1, "the waiting requests share the one answer, a refusal as well");
        stop.cancel();
    }

    // ---- model settings: status, store a key, delete a key. A key goes to the helper and never comes back ----
    use crate::helper::HelperOp;

    const KEY: &str = "sk-test-1234567890abcdef";

    type Asked = Arc<std::sync::Mutex<Vec<(HelperOp, Vec<String>)>>>;

    /// A server whose settings helper records what it is asked and answers each operation with `reply`.
    async fn start_models(reply: fn(HelperOp) -> HelperResult) -> (u16, AppState, CancellationToken, Asked) {
        let asked: Asked = Arc::default();
        let seen = asked.clone();
        let models = crate::models::ModelsAdmin::new(Arc::new(move |op, args| {
            seen.lock().unwrap().push((op, args));
            Box::pin(async move { reply(op) })
        }));
        let adjust: crate::bars::AdjustFetcher = Arc::new(|_s| Box::pin(async { None }));
        let portfolio = crate::portfolio::PortfolioCache::new(Arc::new(|| Box::pin(async { HelperResult::Failed("start_failed") })));
        let analyse = Arc::new(crate::analyse_worker::AnalyseWorker::new(vec!["no-such-program-xyz".into()]));
        let (port, state, stop) = start_all(PathBuf::from("no/such.duckdb"), false, adjust, analyse, portfolio, models).await;
        (port, state, stop, asked)
    }

    fn envelope(body: &str) -> HelperResult {
        HelperResult::Output(body.as_bytes().to_vec())
    }

    fn good_models(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::ModelsStatus => r#"{"ok":true,"data":{"order":["openai"]},"as_of":"2026-12-21"}"#,
            HelperOp::ModelsKeySet => r#"{"ok":true,"data":{"provider":"openai","key":"set"}}"#,
            _ => r#"{"ok":true,"data":{"provider":"openai","key":"not set","still_set_in_environment":true}}"#,
        })
    }

    fn page_request(port: u16, method: Method, path: &str) -> reqwest::RequestBuilder {
        client().request(method, format!("http://127.0.0.1:{port}{path}")).header("Origin", format!("http://127.0.0.1:{port}"))
    }

    #[tokio::test]
    async fn models_status_route_serves_the_helper_data_and_needs_the_token() {
        let (port, _state, stop, asked) = start_models(good_models).await;
        let plain = reqwest::get(format!("http://127.0.0.1:{port}/api/models/status")).await.unwrap();
        assert_eq!(plain.status(), 403);
        assert_eq!(asked.lock().unwrap().len(), 0);
        let r = page_request(port, Method::GET, "/api/models/status").send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"order": ["openai"]}));
        page_request(port, Method::GET, "/api/models/status").send().await.unwrap();
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ModelsStatus, vec![]); 2], "nothing is kept: each request asks");
        stop.cancel();

        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"no such tool","hint":"list them"}"#)).await;
        let r = page_request(port, Method::GET, "/api/models/status").send().await.unwrap();
        assert_eq!(r.status(), 502);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "no such tool", "hint": "list them"}));
        stop.cancel();
    }

    #[tokio::test]
    async fn a_key_reaches_the_helper_and_never_comes_back() {
        let (port, _state, stop, asked) = start_models(good_models).await;
        let r = page_request(port, Method::PUT, "/api/models/keys/openai").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
        assert_eq!(r.status(), 204);
        assert!(!format!("{:?}", r.headers()).contains(KEY));
        assert_eq!(r.text().await.unwrap(), "");
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ModelsKeySet, vec!["openai".to_string(), KEY.to_string()])]);
        for path in ["/api/models/status", "/api/work"] {
            let r = page_request(port, Method::GET, path).send().await.unwrap();
            assert_eq!(r.status(), 200, "{path}");
            assert!(!r.text().await.unwrap().contains(KEY), "{path}");
        }
        stop.cancel();

        // the helper's own refusal is passed on; an unusable reply is not
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"the value holds white space","hint":"one word"}"#)).await;
        let r = page_request(port, Method::PUT, "/api/models/keys/openai").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "the value holds white space"}));
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| envelope("Traceback sk-test-1234567890abcdef")).await;
        let r = page_request(port, Method::PUT, "/api/models/keys/openai").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "model settings could not be read now", "reason": "bad_reply"}));
        stop.cancel();
    }

    #[tokio::test]
    async fn a_bad_provider_or_a_badly_shaped_key_is_refused_before_the_helper() {
        let (port, _state, stop, asked) = start_models(good_models).await;
        let long = "a".repeat(300);
        for (provider, body) in [
            ("azure", serde_json::json!({"value": KEY}).to_string()),
            ("openai", serde_json::json!({"value": "sk-bad 1234567890"}).to_string()),
            ("openai", serde_json::json!({"value": long}).to_string()),
            ("openai", serde_json::json!({"value": "sk-bad-\u{20b9}-1234567890"}).to_string()),
            ("openai", serde_json::json!({"value": ""}).to_string()),
            ("openai", serde_json::json!({"value": 1234567890}).to_string()),
            ("openai", serde_json::json!(KEY).to_string()),
            ("openai", "not json sk-bad".to_string()),
        ] {
            let r = page_request(port, Method::PUT, &format!("/api/models/keys/{provider}")).header("content-type", "application/json").body(body.clone()).send().await.unwrap();
            assert_eq!(r.status(), 400, "{provider} {body}");
            let text = r.text().await.unwrap();
            assert!(!text.contains("sk-") && !text.contains("aaaa") && !text.contains("1234567890"), "{text}");
            assert!(serde_json::from_str::<serde_json::Value>(&text).unwrap()["error"].is_string(), "{text}");
        }
        let r = page_request(port, Method::DELETE, "/api/models/keys/azure").send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_key_body_over_four_kilobytes_is_refused() {
        let (port, _state, stop, asked) = start_models(good_models).await;
        let body = serde_json::json!({"value": KEY, "pad": "x".repeat(4096)});
        let r = page_request(port, Method::PUT, "/api/models/keys/openai").json(&body).send().await.unwrap();
        assert_eq!(r.status(), 413);
        assert!(!r.text().await.unwrap().contains(KEY));
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn delete_key_route_answers_with_the_state() {
        let (port, _state, stop, asked) = start_models(good_models).await;
        let r = page_request(port, Method::DELETE, "/api/models/keys/openai").send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"provider": "openai", "key": "not set", "still_set_in_environment": true}));
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ModelsKeyDelete, vec!["openai".to_string()])]);
        stop.cancel();
    }

    #[tokio::test]
    async fn models_routes_report_a_busy_helper_as_503() {
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 8 })).await;
        for (method, path) in [(Method::GET, "/api/models/status"), (Method::PUT, "/api/models/keys/openai"), (Method::DELETE, "/api/models/keys/openai")] {
            let r = page_request(port, method.clone(), path).json(&serde_json::json!({"value": KEY})).send().await.unwrap();
            assert_eq!(r.status(), 503, "{method} {path}");
            assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "model settings could not be read now", "reason": "queue_full"}), "{method} {path}");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn a_key_store_fault_is_the_servers_error_and_not_the_callers() {
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"keys.json cannot be read as a JSON object","hint":"fix or delete the key store","fault":"store"}"#)).await;
        let put = page_request(port, Method::PUT, "/api/models/keys/openai").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
        let delete = page_request(port, Method::DELETE, "/api/models/keys/openai").send().await.unwrap();
        for r in [put, delete] {
            assert_eq!(r.status(), 500);
            assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "keys.json cannot be read as a JSON object", "hint": "fix or delete the key store"}));
        }
        stop.cancel();

        // the same words without the mark are the caller's to put right
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"expected a provider","hint":""}"#)).await;
        assert_eq!(page_request(port, Method::DELETE, "/api/models/keys/openai").send().await.unwrap().status(), 400);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_key_change_that_may_have_happened_is_reported_and_not_called_a_failure_of_the_command() {
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Failed("no_answer")).await;
        for (method, body) in [(Method::PUT, Some(serde_json::json!({"value": KEY}))), (Method::DELETE, None)] {
            let request = page_request(port, method, "/api/models/keys/openai");
            let r = match &body {
                Some(b) => request.json(b),
                None => request,
            }
            .send()
            .await
            .unwrap();
            assert_eq!(r.status(), 503);
            assert_eq!(r.json::<serde_json::Value>().await.unwrap()["reason"], "may_have_run");
        }
        let r = page_request(port, Method::GET, "/api/models/status").send().await.unwrap();
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["reason"], "helper_failed", "reading again does no harm");
        stop.cancel();
    }

    #[tokio::test]
    async fn models_routes_refuse_a_foreign_origin_even_with_the_token() {
        let (port, _state, stop, asked) = start_models(good_models).await;
        for (method, path) in [(Method::GET, "/api/models/status"), (Method::PUT, "/api/models/keys/openai"), (Method::DELETE, "/api/models/keys/openai")] {
            let r = client().request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("Origin", "http://evil.test").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
            assert_eq!(r.status(), 403, "{method} {path}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    // ---- the model picker: the view, the picks, other OpenAI-compatible APIs and their keys ----

    fn picker_ops(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::ModelsPicker => r#"{"ok":true,"data":{"roles":["specialist","judge","chat"],"routes":[],"picks":{"specialist":null,"judge":null,"chat":null},"problem":null}}"#,
            HelperOp::ModelsPicksSave => r#"{"ok":true,"data":{"picks":{"specialist":null,"judge":null,"chat":null}}}"#,
            HelperOp::ModelsCustomSave => r#"{"ok":true,"data":{"id":"ollama","label":"Ollama","base_url":"http://127.0.0.1:11434/v1","models":["llama3.1:8b"],"key":"not set"}}"#,
            HelperOp::ModelsCustomDelete => r#"{"ok":true,"data":{"id":"ollama","deleted":true,"picks_cleared":["judge"]}}"#,
            HelperOp::ModelsCustomKeySet => r#"{"ok":true,"data":{"id":"ollama","key":"set"}}"#,
            _ => r#"{"ok":true,"data":{"id":"ollama","key":"not set"}}"#,
        })
    }

    const PICKER_ROUTES: [(&str, &str); 6] = [
        ("GET", "/api/models/picker"),
        ("PUT", "/api/models/picks"),
        ("PUT", "/api/models/custom/ollama"),
        ("DELETE", "/api/models/custom/ollama"),
        ("PUT", "/api/models/custom/ollama/key"),
        ("DELETE", "/api/models/custom/ollama/key"),
    ];

    const PICKS_NONE: &str = r#"{"specialist":null,"judge":null,"chat":null}"#;

    #[tokio::test]
    async fn picker_routes_need_token_and_same_origin() {
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let plain = reqwest::Client::new();
        for (method, path) in PICKER_ROUTES {
            let method = Method::from_bytes(method.as_bytes()).unwrap();
            let url = format!("http://127.0.0.1:{port}{path}");
            let body = serde_json::json!({"value": KEY}).to_string();
            let none = plain.request(method.clone(), &url).header("content-type", "application/json").body(body.clone()).send().await.unwrap();
            assert_eq!(none.status(), 403, "no token: {method} {path}");
            assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token", "{method} {path}");
            let wrong = plain.request(method.clone(), &url).header(TOKEN_HEADER, "f".repeat(64)).body(body.clone()).send().await.unwrap();
            assert_eq!(wrong.status(), 403, "wrong token: {method} {path}");
            let cross = client().request(method.clone(), &url).header("Sec-Fetch-Site", "cross-site").body(body.clone()).send().await.unwrap();
            assert_eq!(cross.status(), 403, "cross-site: {method} {path}");
            let foreign = client().request(method.clone(), &url).header("Origin", "http://evil.test").body(body.clone()).send().await.unwrap();
            assert_eq!(foreign.status(), 403, "foreign origin: {method} {path}");
            assert!(!foreign.text().await.unwrap().contains(KEY), "{method} {path}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "a refused request never reaches the helper");
        stop.cancel();
    }

    #[tokio::test]
    async fn picker_route_table() {
        // the new paths are in ROUTES, private for every method
        for (pattern, concrete) in [("/api/models/picker", "/api/models/picker"), ("/api/models/picks", "/api/models/picks"), ("/api/models/custom/:id", "/api/models/custom/ollama"), ("/api/models/custom/:id/key", "/api/models/custom/ollama/key")] {
            assert!(ROUTES.iter().any(|r| r.0 == pattern && r.1 == concrete && !r.2), "{pattern}");
            for method in [Method::GET, Method::HEAD, Method::POST, Method::PUT, Method::DELETE] {
                assert_eq!(access(&method, concrete), Access::Private, "{method} {concrete}");
            }
        }
        // and each is served by the right method only, with the right answer
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let r = page_request(port, Method::GET, "/api/models/picker").send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["roles"], serde_json::json!(["specialist", "judge", "chat"]));
        let r = page_request(port, Method::PUT, "/api/models/custom/ollama").json(&serde_json::json!({"label": "Ollama", "base_url": "http://127.0.0.1:11434/v1", "models": ["llama3.1:8b"]})).send().await.unwrap();
        assert_eq!((r.status().as_u16(), r.json::<serde_json::Value>().await.unwrap()["key"].clone()), (200, serde_json::json!("not set")));
        let r = page_request(port, Method::DELETE, "/api/models/custom/ollama").send().await.unwrap();
        assert_eq!((r.status().as_u16(), r.json::<serde_json::Value>().await.unwrap()["picks_cleared"].clone()), (200, serde_json::json!(["judge"])));
        let r = page_request(port, Method::DELETE, "/api/models/custom/ollama/key").send().await.unwrap();
        assert_eq!((r.status().as_u16(), r.json::<serde_json::Value>().await.unwrap()["key"].clone()), (200, serde_json::json!("not set")));
        assert_eq!(page_request(port, Method::POST, "/api/models/picks").send().await.unwrap().status(), 405);
        assert_eq!(page_request(port, Method::GET, "/api/models/custom/ollama").send().await.unwrap().status(), 405);
        let ops: Vec<HelperOp> = asked.lock().unwrap().iter().map(|a| a.0).collect();
        assert_eq!(ops, [HelperOp::ModelsPicker, HelperOp::ModelsCustomSave, HelperOp::ModelsCustomDelete, HelperOp::ModelsCustomKeyDelete]);
        stop.cancel();
    }

    #[tokio::test]
    async fn picks_put_refuses_bad_bodies_before_the_helper() {
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let p = |route: &str, model: &str| serde_json::json!({"route": route, "model": model, "fallback": true});
        let long_model = "a".repeat(101);
        let bad: Vec<(String, String)> = vec![
            ("not json".into(), "not json".into()),
            ("an array".into(), "[]".into()),
            ("a string".into(), r#""specialist""#.into()),
            ("empty".into(), "{}".into()),
            ("a role missing".into(), r#"{"specialist":null,"judge":null}"#.into()),
            ("an unknown role".into(), r#"{"specialist":null,"judge":null,"chat":null,"boss":null}"#.into()),
            ("a role as text".into(), r#"{"specialist":"openai","judge":null,"chat":null}"#.into()),
            ("an unknown route".into(), serde_json::json!({"specialist": p("azure", "m"), "judge": null, "chat": null}).to_string()),
            ("route none".into(), serde_json::json!({"specialist": p("none", "m"), "judge": null, "chat": null}).to_string()),
            ("a bad custom id".into(), serde_json::json!({"specialist": null, "judge": p("custom:A", "m"), "chat": null}).to_string()),
            ("a custom id that is a provider".into(), serde_json::json!({"specialist": null, "judge": p("custom:openai", "m"), "chat": null}).to_string()),
            ("a bad model".into(), serde_json::json!({"specialist": null, "judge": null, "chat": p("openai", "-x")}).to_string()),
            ("a model with a space".into(), serde_json::json!({"specialist": null, "judge": null, "chat": p("openai", "a b")}).to_string()),
            ("a long model".into(), serde_json::json!({"specialist": null, "judge": null, "chat": p("openai", &long_model)}).to_string()),
            ("a model that is a number".into(), r#"{"specialist":{"route":"openai","model":5,"fallback":true},"judge":null,"chat":null}"#.into()),
            ("a fallback as text".into(), r#"{"specialist":{"route":"openai","model":"m","fallback":"true"},"judge":null,"chat":null}"#.into()),
            ("a fallback missing".into(), r#"{"specialist":{"route":"openai","model":"m"},"judge":null,"chat":null}"#.into()),
            ("a model missing".into(), r#"{"specialist":{"route":"openai","fallback":true},"judge":null,"chat":null}"#.into()),
            ("a pick with an extra field".into(), r#"{"specialist":{"route":"openai","model":"m","fallback":true,"x":1},"judge":null,"chat":null}"#.into()),
        ];
        for (what, body) in bad {
            let r = page_request(port, Method::PUT, "/api/models/picks").header("content-type", "application/json").body(body).send().await.unwrap();
            assert_eq!(r.status(), 400, "{what}");
            let text = r.text().await.unwrap();
            assert!(serde_json::from_str::<serde_json::Value>(&text).unwrap()["error"].is_string(), "{what}: {text}");
            assert!(!text.contains(&long_model), "{what}: the refusal repeats the value");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "the helper was not asked");
        // and a good body is
        let r = page_request(port, Method::PUT, "/api/models/picks").header("content-type", "application/json").body(PICKS_NONE).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(asked.lock().unwrap().len(), 1);
        stop.cancel();
    }

    #[tokio::test]
    async fn picks_put_passes_words_in_fixed_order() {
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        // the keys are sent in the opposite order, and one role is automatic
        let body = r#"{"chat":{"route":"custom:ollama","model":"llama3.1:8b","fallback":false},"judge":null,"specialist":{"route":"claude-code","model":"sonnet","fallback":true}}"#;
        let r = page_request(port, Method::PUT, "/api/models/picks").header("content-type", "application/json").body(body).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"picks": {"specialist": null, "judge": null, "chat": null}}));
        let sent = asked.lock().unwrap().clone();
        assert_eq!(sent.len(), 1);
        assert_eq!(sent[0].0, HelperOp::ModelsPicksSave);
        let words: Vec<&str> = sent[0].1.iter().map(String::as_str).collect();
        assert_eq!(
            words,
            ["specialist.route=claude-code", "specialist.model=sonnet", "specialist.fallback=true", "judge.route=none", "judge.model=none", "judge.fallback=true", "chat.route=custom:ollama", "chat.model=llama3.1:8b", "chat.fallback=false"]
        );
        assert_eq!(words.len(), 9);
        assert!(words.len() <= crate::helper::MAX_ARGS_IN_HELPER);
        stop.cancel();
    }

    #[tokio::test]
    async fn picks_put_passes_the_helpers_refusal_a_store_fault_and_a_busy_helper_on() {
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"Codex is not connected: not supported","hint":"pick another"}"#)).await;
        let r = page_request(port, Method::PUT, "/api/models/picks").header("content-type", "application/json").body(PICKS_NONE).send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "Codex is not connected: not supported", "hint": "pick another"}));
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"models.json cannot be written","hint":"check the folder","fault":"store"}"#)).await;
        assert_eq!(page_request(port, Method::PUT, "/api/models/picks").header("content-type", "application/json").body(PICKS_NONE).send().await.unwrap().status(), 500);
        assert_eq!(page_request(port, Method::GET, "/api/models/picker").send().await.unwrap().status(), 500);
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 8 })).await;
        for (method, path) in PICKER_ROUTES {
            let method = Method::from_bytes(method.as_bytes()).unwrap();
            let r = page_request(port, method.clone(), path).header("content-type", "application/json").body(PICKS_NONE).send().await.unwrap();
            assert!(r.status() == 503 || r.status() == 400, "{method} {path}: {}", r.status());
        }
        assert_eq!(page_request(port, Method::GET, "/api/models/picker").send().await.unwrap().status(), 503);
        stop.cancel();
    }

    #[tokio::test]
    async fn custom_put_passes_words_and_refuses_bad_bodies_before_the_helper() {
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let good = serde_json::json!({"label": "Ollama on this PC", "base_url": "http://127.0.0.1:11434/v1", "models": ["llama3.1:8b", "qwen2.5:7b"]});
        let r = page_request(port, Method::PUT, "/api/models/custom/ollama").json(&good).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(
            *asked.lock().unwrap(),
            vec![(HelperOp::ModelsCustomSave, ["id=ollama", "label=Ollama on this PC", "base_url=http://127.0.0.1:11434/v1", "model=llama3.1:8b", "model=qwen2.5:7b"].map(String::from).to_vec())]
        );
        asked.lock().unwrap().clear();
        let nine = vec!["m"; 9];
        let eight = vec!["m"; 8];
        let ok_url = "https://api.example.com/v1";
        let cases: Vec<(&str, &str, serde_json::Value)> = vec![
            ("openai", "a provider's name", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["m"]})),
            ("claude-code", "an agent's name", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["m"]})),
            ("Ollama", "an upper-case id", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["m"]})),
            ("a_b", "an underscore id", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["m"]})),
            ("aaaaaaaaaaaaaaaaaaaaaaaaa", "a 25 character id", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["m"]})),
            ("x", "an empty label", serde_json::json!({"label": "", "base_url": ok_url, "models": ["m"]})),
            ("x", "a long label", serde_json::json!({"label": "l".repeat(41), "base_url": ok_url, "models": ["m"]})),
            ("x", "a label with a newline", serde_json::json!({"label": "a\nb", "base_url": ok_url, "models": ["m"]})),
            ("x", "a label that is a number", serde_json::json!({"label": 5, "base_url": ok_url, "models": ["m"]})),
            ("x", "a url with credentials", serde_json::json!({"label": "L", "base_url": "https://user:SECRETWORD@h.test/v1", "models": ["m"]})),
            ("x", "a url with a query", serde_json::json!({"label": "L", "base_url": "https://h.test/v1?k=SECRETWORD", "models": ["m"]})),
            ("x", "a url over 200 characters", serde_json::json!({"label": "L", "base_url": format!("https://{}", "a".repeat(193)), "models": ["m"]})),
            ("x", "an http url that is not this computer", serde_json::json!({"label": "L", "base_url": "http://example.com/v1", "models": ["m"]})),
            ("x", "a missing url", serde_json::json!({"label": "L", "models": ["m"]})),
            ("x", "no models", serde_json::json!({"label": "L", "base_url": ok_url, "models": []})),
            ("x", "nine models", serde_json::json!({"label": "L", "base_url": ok_url, "models": nine})),
            ("x", "a model that is a number", serde_json::json!({"label": "L", "base_url": ok_url, "models": [5]})),
            ("x", "a bad model id", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["ok", "-bad"]})),
            ("x", "models as text", serde_json::json!({"label": "L", "base_url": ok_url, "models": "m"})),
            ("x", "an extra field", serde_json::json!({"label": "L", "base_url": ok_url, "models": ["m"], "key": "SECRETWORD"})),
            ("x", "an array body", serde_json::json!([])),
        ];
        for (id, what, body) in cases {
            let r = page_request(port, Method::PUT, &format!("/api/models/custom/{id}")).json(&body).send().await.unwrap();
            assert_eq!(r.status(), 400, "{what}");
            let text = r.text().await.unwrap();
            assert!(serde_json::from_str::<serde_json::Value>(&text).unwrap()["error"].is_string(), "{what}: {text}");
            assert!(!text.contains("SECRETWORD"), "{what}: {text}");
        }
        // eight models are fine
        let r = page_request(port, Method::PUT, "/api/models/custom/x").json(&serde_json::json!({"label": "L", "base_url": ok_url, "models": eight})).send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(asked.lock().unwrap().len(), 1, "only the good body reached the helper");
        assert_eq!(asked.lock().unwrap()[0].1.len(), 11);
        // a bad id never reaches the helper on a delete or a key route either
        for (method, path) in [(Method::DELETE, "/api/models/custom/openai"), (Method::DELETE, "/api/models/custom/A"), (Method::DELETE, "/api/models/custom/openai/key"), (Method::PUT, "/api/models/custom/codex/key")] {
            let r = page_request(port, method.clone(), path).json(&serde_json::json!({"value": KEY})).send().await.unwrap();
            assert_eq!(r.status(), 400, "{method} {path}");
        }
        assert_eq!(asked.lock().unwrap().len(), 1);
        stop.cancel();
    }

    /// A well-formed id that is a provider's or an agent's name is answered with the clash text of section 6, on all four routes that take an id, and the helper is not asked. A malformed id keeps the shape text.
    #[tokio::test]
    async fn a_built_in_name_gets_the_clash_text_on_every_custom_route_and_a_bad_shape_keeps_the_shape_text() {
        const CLASH: &str = "That name belongs to a built-in provider or coding agent.";
        const SHAPE: &str = "A name is 1 to 24 lowercase letters, digits and -, starting with a letter.";
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let body = serde_json::json!({"label": "L", "base_url": "https://api.example.com/v1", "models": ["m"]});
        let key = serde_json::json!({"value": KEY});
        for name in ["openai", "nvidia", "openrouter", "claude-code", "codex", "gemini-cli"] {
            for (method, suffix, payload) in [(Method::PUT, "", &body), (Method::DELETE, "", &body), (Method::PUT, "/key", &key), (Method::DELETE, "/key", &key)] {
                let path = format!("/api/models/custom/{name}{suffix}");
                let r = page_request(port, method.clone(), &path).json(payload).send().await.unwrap();
                assert_eq!(r.status(), 400, "{method} {path}");
                assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": CLASH}), "{method} {path}");
            }
        }
        for bad in ["A", "Openai", "a_b", "1x", "aaaaaaaaaaaaaaaaaaaaaaaaa"] {
            for (method, suffix, payload) in [(Method::PUT, "", &body), (Method::DELETE, "", &body), (Method::PUT, "/key", &key), (Method::DELETE, "/key", &key)] {
                let path = format!("/api/models/custom/{bad}{suffix}");
                let r = page_request(port, method.clone(), &path).json(payload).send().await.unwrap();
                assert_eq!(r.status(), 400, "{method} {path}");
                assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": SHAPE}), "{method} {path}");
            }
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "the helper was not asked");
        stop.cancel();
    }

    #[tokio::test]
    async fn custom_put_body_over_limit_is_413() {
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let body = serde_json::json!({"label": "L", "base_url": "https://h.test/v1", "models": ["m"], "pad": "x".repeat(8192)});
        let r = page_request(port, Method::PUT, "/api/models/custom/ollama").json(&body).send().await.unwrap();
        assert_eq!(r.status(), 413);
        let r = page_request(port, Method::PUT, "/api/models/picks").header("content-type", "application/json").body(format!(r#"{{"specialist":null,"judge":null,"chat":null,"pad":"{}"}}"#, "x".repeat(8192))).send().await.unwrap();
        assert_eq!(r.status(), 413);
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn custom_key_put_is_204_and_never_echoed() {
        let (port, _state, stop, asked) = start_models(picker_ops).await;
        let r = page_request(port, Method::PUT, "/api/models/custom/ollama/key").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
        assert_eq!(r.status(), 204);
        assert!(!format!("{:?}", r.headers()).contains(KEY));
        assert_eq!(r.text().await.unwrap(), "");
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ModelsCustomKeySet, vec!["id=ollama".to_string(), KEY.to_string()])]);
        // the pool's own record holds the operation's name only; the work status and the picker view never hold the key
        for path in ["/api/models/picker", "/api/work"] {
            let r = page_request(port, Method::GET, path).send().await.unwrap();
            assert_eq!(r.status(), 200, "{path}");
            assert!(!r.text().await.unwrap().contains(KEY), "{path}");
        }
        // a body that is not a key is refused with fixed text before the helper, and the text never repeats it
        asked.lock().unwrap().clear();
        let long = "a".repeat(300);
        for body in [serde_json::json!({"value": "sk-bad 1234567890"}).to_string(), serde_json::json!({"value": long}).to_string(), serde_json::json!({"value": ""}).to_string(), serde_json::json!({"value": 1234567890}).to_string(), serde_json::json!({}).to_string(), serde_json::json!(KEY).to_string(), "not json sk-bad".to_string()] {
            let r = page_request(port, Method::PUT, "/api/models/custom/ollama/key").header("content-type", "application/json").body(body.clone()).send().await.unwrap();
            assert_eq!(r.status(), 400, "{body}");
            let text = r.text().await.unwrap();
            assert!(!text.contains("sk-") && !text.contains("aaaa") && !text.contains("1234567890"), "{text}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0);
        // 4 KiB is the limit of a key body
        let r = page_request(port, Method::PUT, "/api/models/custom/ollama/key").json(&serde_json::json!({"value": KEY, "pad": "x".repeat(4096)})).send().await.unwrap();
        assert_eq!(r.status(), 413);
        assert!(!r.text().await.unwrap().contains(KEY));
        stop.cancel();

        // the helper's refusal, a fault and an unusable reply never carry the key either
        fn refused(_: HelperOp) -> HelperResult {
            envelope(r#"{"ok":false,"error":"That connection does not exist.","hint":"add it first"}"#)
        }
        fn faulted(_: HelperOp) -> HelperResult {
            envelope(r#"{"ok":false,"error":"keys.json cannot be written","hint":"check the folder","fault":"store"}"#)
        }
        fn garbled(_: HelperOp) -> HelperResult {
            envelope("Traceback sk-test-1234567890abcdef")
        }
        for (reply, expected) in [(refused as fn(HelperOp) -> HelperResult, 400), (faulted, 500), (garbled, 503)] {
            let (port, _state, stop, _asked) = start_models(reply).await;
            let r = page_request(port, Method::PUT, "/api/models/custom/ollama/key").json(&serde_json::json!({"value": KEY})).send().await.unwrap();
            assert_eq!(r.status().as_u16(), expected);
            assert!(!r.text().await.unwrap().contains(KEY));
            stop.cancel();
        }
    }

    // ---- Connections: the status, the broker guide and a coding agent's sign-in ----

    fn connection_ops(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::ConnectionsStatus => r#"{"ok":true,"data":{"providers":[{"name":"openrouter","state":"needs_key"}],"agents":[],"others":[],"notes":[],"warning":"w","chat_model":null,"settings_problem":null}}"#,
            HelperOp::BrokerGuide => r#"{"ok":true,"data":{"configured":null,"mode":"paper","brokers":[],"steps":["1. x"]}}"#,
            _ => r#"{"ok":true,"data":{"agent":"claude-code","started":true,"next":"Finish signing in in the window that opened, then press Check."}}"#,
        })
    }

    const CONNECTION_ROUTES: [(Method, &str); 3] = [
        (Method::GET, "/api/connections"),
        (Method::GET, "/api/brokers/guide"),
        (Method::POST, "/api/models/agents/claude-code/login"),
    ];

    #[tokio::test]
    async fn connection_routes_need_the_launch_token() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        let plain = reqwest::Client::new();
        for (method, path) in CONNECTION_ROUTES {
            let none = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).send().await.unwrap();
            assert_eq!(none.status(), 403, "{method} {path}");
            assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token", "{method} {path}");
            let wrong = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header(TOKEN_HEADER, "f".repeat(64)).send().await.unwrap();
            assert_eq!(wrong.status(), 403, "{method} {path}");
            let foreign = client().request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("Origin", "http://evil.test").send().await.unwrap();
            assert_eq!(foreign.status(), 403, "{method} {path}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "the helper was not asked");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_sign_in_for_an_unknown_agent_never_reaches_the_helper() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        for name in ["claude", "--help", "a;b", "Claude-Code", "claude-code%20", "claude-code%2F..", "x".repeat(300).as_str()] {
            let r = page_request(port, Method::POST, &format!("/api/models/agents/{name}/login")).send().await.unwrap();
            assert_eq!(r.status(), 400, "{name}");
            let text = r.text().await.unwrap();
            assert!(serde_json::from_str::<serde_json::Value>(&text).unwrap()["error"].is_string(), "{text}");
            assert!(!text.contains("xxxx"), "the name is not echoed: {text}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "refused before the helper");
        // a name the helper has not been asked about leaves the window of the real agent alone
        let r = page_request(port, Method::POST, "/api/models/agents/claude-code/login").send().await.unwrap();
        assert_eq!(r.status(), 200);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_second_sign_in_within_thirty_seconds_is_429() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        let first = page_request(port, Method::POST, "/api/models/agents/claude-code/login").send().await.unwrap();
        assert_eq!(first.status(), 200);
        assert_eq!(first.json::<serde_json::Value>().await.unwrap()["started"], true);
        let second = page_request(port, Method::POST, "/api/models/agents/claude-code/login").send().await.unwrap();
        assert_eq!(second.status(), 429);
        assert_eq!(second.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "a sign-in window was opened for this agent less than 30 seconds ago"}));
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::AgentLogin, vec!["claude-code".to_string()])], "the helper was asked once");
        // another agent has its own window (the helper decides whether it can sign in)
        let other = page_request(port, Method::POST, "/api/models/agents/codex/login").send().await.unwrap();
        assert_eq!(other.status(), 200);
        assert_eq!(asked.lock().unwrap().len(), 2);
        stop.cancel();
    }

    #[tokio::test]
    async fn a_sign_in_the_helper_refused_is_a_400_with_its_words_and_may_be_tried_again() {
        let (port, _state, stop, asked) = start_models(|_| envelope(r#"{"ok":false,"error":"claude was not found","hint":"Install Claude Code"}"#)).await;
        for _ in 0..2 {
            let r = page_request(port, Method::POST, "/api/models/agents/claude-code/login").send().await.unwrap();
            assert_eq!(r.status(), 400);
            assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "claude was not found", "hint": "Install Claude Code"}));
        }
        assert_eq!(asked.lock().unwrap().len(), 2, "nothing was opened, so the window was given back");
        stop.cancel();
        // a request that was sent and not answered may have opened the window: it stays held, and the answer says so
        let (port, _state, stop, asked) = start_models(|_| HelperResult::Expired { job: 1 }).await;
        let r = page_request(port, Method::POST, "/api/models/agents/claude-code/login").send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["may_have_run"], true);
        assert_eq!(page_request(port, Method::POST, "/api/models/agents/claude-code/login").send().await.unwrap().status(), 429);
        assert_eq!(asked.lock().unwrap().len(), 1);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_connections_route_returns_the_helper_data() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        let r = page_request(port, Method::GET, "/api/connections").send().await.unwrap();
        assert_eq!(r.status(), 200);
        let v = r.json::<serde_json::Value>().await.unwrap();
        assert_eq!((v["providers"][0]["state"].as_str(), v["warning"].as_str(), v["chat_model"].is_null()), (Some("needs_key"), Some("w"), true));
        let r = page_request(port, Method::GET, "/api/brokers/guide").send().await.unwrap();
        assert_eq!(r.status(), 200);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"configured": null, "mode": "paper", "brokers": [], "steps": ["1. x"]}));
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ConnectionsStatus, vec![]), (HelperOp::BrokerGuide, vec![])]);
        stop.cancel();

        // a busy helper is a 503 that names why; the helper's own refusal is a 502 with its words
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 8 })).await;
        for path in ["/api/connections", "/api/brokers/guide"] {
            let r = page_request(port, Method::GET, path).send().await.unwrap();
            assert_eq!(r.status(), 503, "{path}");
            assert_eq!(r.json::<serde_json::Value>().await.unwrap()["reason"], "queue_full", "{path}");
        }
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"no tools","hint":"see docs"}"#)).await;
        let r = page_request(port, Method::GET, "/api/connections").send().await.unwrap();
        assert_eq!(r.status(), 502);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "no tools", "hint": "see docs"}));
        stop.cancel();
    }

    // ---- OpenRouter sign-in: the start route (private) and the callback page (public path, Host checked) ----

    const STATE: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    const AUTH_URL: &str = "https://openrouter.ai/auth?callback_url=http%3A%2F%2Flocalhost%3A1%2Foauth&code_challenge=abc&code_challenge_method=S256";

    fn oauth_ops(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::OauthStart => r#"{"ok":true,"data":{"url":"https://openrouter.ai/auth?callback_url=http%3A%2F%2Flocalhost%3A1%2Foauth&code_challenge=abc&code_challenge_method=S256","key":"sk-or-v1-PLANTED"}}"#,
            // a helper that misbehaves: the key a stand-in plants must never reach the page
            _ => r#"{"ok":true,"data":{"provider":"openrouter","key":"sk-or-v1-PLANTED"}}"#,
        })
    }

    fn callback(port: u16, state: &str, query: &str) -> reqwest::RequestBuilder {
        reqwest::Client::new().get(format!("http://127.0.0.1:{port}/oauth/openrouter/callback/{state}{query}"))
    }

    /// The headers of the callback page, exactly.
    fn assert_callback_headers(headers: &reqwest::header::HeaderMap, what: &str) {
        for (name, value) in [
            ("content-type", "text/html; charset=utf-8"),
            ("content-security-policy", "default-src 'none'; frame-ancestors 'none'"),
            ("cache-control", "no-store"),
            ("referrer-policy", "no-referrer"),
        ] {
            assert_eq!(headers.get(name).and_then(|v| v.to_str().ok()), Some(value), "{what}: {name}");
        }
    }

    #[tokio::test]
    async fn oauth_start_needs_the_token_and_returns_only_an_openrouter_url() {
        let (port, _state, stop, asked) = start_models(oauth_ops).await;
        let path = "/api/models/oauth/openrouter";
        let plain = reqwest::Client::new();
        let none = plain.post(format!("http://127.0.0.1:{port}{path}")).send().await.unwrap();
        assert_eq!(none.status(), 403);
        assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token");
        assert_eq!(plain.post(format!("http://127.0.0.1:{port}{path}")).header(TOKEN_HEADER, "f".repeat(64)).send().await.unwrap().status(), 403);
        assert_eq!(client().post(format!("http://127.0.0.1:{port}{path}")).header("Origin", "http://evil.test").send().await.unwrap().status(), 403);
        assert_eq!(client().get(format!("http://127.0.0.1:{port}{path}")).send().await.unwrap().status(), 405, "only a POST starts a sign-in");
        assert_eq!(asked.lock().unwrap().len(), 0, "a refused request never reaches the helper");

        let r = page_request(port, Method::POST, path).send().await.unwrap();
        assert_eq!(r.status(), 200);
        let text = r.text().await.unwrap();
        assert!(!text.contains("PLANTED"), "only the address is passed on: {text}");
        assert_eq!(serde_json::from_str::<serde_json::Value>(&text).unwrap(), serde_json::json!({"url": AUTH_URL}));
        // the browser is sent back to `localhost`, the one name OpenRouter documents; the server answers it as it does 127.0.0.1
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::OauthStart, vec![format!("http://localhost:{port}")])]);
        stop.cancel();
    }

    #[tokio::test]
    async fn oauth_start_refuses_a_helper_url_that_is_not_openrouter() {
        let cases: [fn(HelperOp) -> HelperResult; 8] = [
            |_| envelope(r#"{"ok":true,"data":{"url":"https://evil.test/auth?callback_url=x"}}"#),
            |_| envelope(r#"{"ok":true,"data":{"url":"http://openrouter.ai/auth?x=1"}}"#),
            |_| envelope(r#"{"ok":true,"data":{"url":"https://openrouter.ai.evil.test/auth?x=1"}}"#),
            |_| envelope(r#"{"ok":true,"data":{"url":"https://openrouter.ai/auth"}}"#),
            |_| envelope(r#"{"ok":true,"data":{"url":"https://openrouter.ai@evil.test/auth?x=1"}}"#),
            |_| envelope(r#"{"ok":true,"data":{"url":null}}"#),
            |_| envelope(r#"{"ok":true,"data":{"url":5}}"#),
            |_| envelope(r#"{"ok":true,"data":{}}"#),
        ];
        for (i, reply) in cases.into_iter().enumerate() {
            let (port, _state, stop, asked) = start_models(reply).await;
            let r = page_request(port, Method::POST, "/api/models/oauth/openrouter").send().await.unwrap();
            assert_eq!(r.status(), 502, "case {i}");
            assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "the sign-in address was not OpenRouter's"}), "case {i}");
            assert_eq!(asked.lock().unwrap().len(), 1, "case {i}");
            stop.cancel();
        }
        // a helper that is busy or refuses says so, and a refusal is not a url
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 8 })).await;
        let r = page_request(port, Method::POST, "/api/models/oauth/openrouter").send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["reason"], "queue_full");
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"the callback base is not accepted","hint":"x"}"#)).await;
        assert_eq!(page_request(port, Method::POST, "/api/models/oauth/openrouter").send().await.unwrap().status(), 502);
        stop.cancel();
    }

    #[test]
    fn the_oauth_state_and_code_have_fixed_shapes() {
        assert!(oauth_state_ok(STATE) && oauth_state_ok(&"a".repeat(64)) && oauth_state_ok(&"0".repeat(64)));
        for bad in ["", "abc", &"a".repeat(63), &"a".repeat(65), &"A".repeat(64), &"g".repeat(64), &format!("{}%61", "a".repeat(62)), &format!("{}\n", "a".repeat(63)), &format!("{}.", "a".repeat(63)), "../../../etc/passwd"] {
            assert!(!oauth_state_ok(bad), "{bad:?}");
        }
        assert!(oauth_code_ok("a") && oauth_code_ok(&"a".repeat(256)) && oauth_code_ok("Az09._~-") && oauth_code_ok("2f1c-9d.AB_~x"));
        for bad in ["", &"a".repeat(257), "a b", "a%41", "a/b", "a+b", "a=b", "a&b", "<script>", "a\n", "\u{20b9}", "a\u{0}"] {
            assert!(!oauth_code_ok(bad), "{bad:?}");
        }
    }

    #[tokio::test]
    async fn a_callback_with_a_bad_state_or_code_never_reaches_the_helper() {
        let (port, _state, stop, asked) = start_models(oauth_ops).await;
        let long_code = "a".repeat(257);
        let bad_states = ["abc", "ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdeg", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcde%66"];
        for state in bad_states {
            let r = callback(port, state, "?code=abc123").send().await.unwrap();
            assert_eq!(r.status(), 400, "state {state}");
            assert_callback_headers(r.headers(), state);
            let text = r.text().await.unwrap();
            assert!(!text.contains(state) && !text.contains("abc123") && !text.contains("<script"), "nothing is echoed: {text}");
        }
        let queries = [
            String::new(),
            "?".to_string(),
            "?code=".to_string(),
            "?cod=abc".to_string(),
            format!("?code={long_code}"),
            "?code=a%20b".to_string(),
            "?code=a%41".to_string(),
            "?code=%3Cscript%3Ealert(1)%3C/script%3E".to_string(),
            "?code=<script>alert(1)</script>".to_string(),
            "?code=abc&code=def".to_string(),
            "?code=a+b".to_string(),
            "?code=a/b".to_string(),
        ];
        for query in &queries {
            let r = callback(port, STATE, query).send().await.unwrap();
            assert_eq!(r.status(), 400, "query {query}");
            assert_callback_headers(r.headers(), query);
            let text = r.text().await.unwrap();
            assert!(!text.contains("alert") && !text.contains("<script") && !text.contains(STATE), "nothing is echoed: {text}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "a callback that is not in the shape never reaches the helper");
        // a path with more than the state is not the callback at all, and only a GET is
        assert_eq!(callback(port, &format!("{STATE}/x"), "?code=abc").send().await.unwrap().status(), 404);
        assert_eq!(reqwest::Client::new().post(format!("http://127.0.0.1:{port}/oauth/openrouter/callback/{STATE}?code=abc")).send().await.unwrap().status(), 405);
        assert_eq!(reqwest::Client::new().head(format!("http://127.0.0.1:{port}/oauth/openrouter/callback/{STATE}?code=abc")).send().await.unwrap().status(), 405, "a HEAD must not spend the code");
        assert_eq!(asked.lock().unwrap().len(), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_callback_page_has_no_key_no_script_and_strict_headers() {
        let (port, _state, stop, asked) = start_models(oauth_ops).await;
        // a browser coming back from OpenRouter carries no launch token, and may name this server `localhost`
        for host in [None, Some(format!("localhost:{port}")), Some(format!("127.0.0.1:{port}"))] {
            let mut request = callback(port, STATE, "?code=Az09._~-code");
            if let Some(host) = &host {
                request = request.header("host", host);
            }
            let r = request.send().await.unwrap();
            assert_eq!(r.status(), 200, "{host:?}");
            assert_callback_headers(r.headers(), "connected");
            let text = r.text().await.unwrap();
            assert!(!text.contains("PLANTED") && !text.contains("sk-or") && !text.contains("<script") && !text.contains(STATE) && !text.contains("Az09"), "{text}");
            assert!(text.to_ascii_lowercase().contains("connected"), "{text}");
        }
        assert_eq!(asked.lock().unwrap()[0], (HelperOp::OauthFinish, vec![STATE.to_string(), "Az09._~-code".to_string()]));
        stop.cancel();

        // whatever the helper says when it refuses, the page says the same fixed thing and none of the helper's words
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"PLANTED-ERROR <script>alert(1)</script>","hint":"PLANTED-HINT"}"#)).await;
        let r = callback(port, STATE, "?code=abc").send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert_callback_headers(r.headers(), "refused");
        let refused = r.text().await.unwrap();
        assert!(!refused.contains("PLANTED") && !refused.contains("<script") && !refused.contains("alert"), "{refused}");
        assert!(!refused.to_ascii_lowercase().contains("is connected"), "{refused}");
        stop.cancel();
        let (port, _state, stop, _asked) = start_models(|_| HelperResult::Expired { job: 1 }).await;
        let r = callback(port, STATE, "?code=abc").send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_callback_headers(r.headers(), "unavailable");
        assert_eq!(r.text().await.unwrap(), refused, "one fixed failure page for every failure");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_callback_with_a_foreign_host_is_403() {
        let (port, _state, stop, asked) = start_models(oauth_ops).await;
        for host in ["evil.test".to_string(), "evil.test:80".to_string(), format!("evil.test:{port}"), format!("127.0.0.1:{}", port.wrapping_add(1)), format!("localhost.evil.test:{port}")] {
            let r = callback(port, STATE, "?code=abc").header("host", &host).send().await.unwrap();
            assert_eq!(r.status(), 403, "{host}");
            assert!(!r.text().await.unwrap().contains("connected"), "{host}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "a rebound host name never reaches the helper");
        stop.cancel();
    }

    #[test]
    fn the_callback_is_classified_public_and_the_start_private() {
        assert_eq!(access(&Method::GET, &format!("/oauth/openrouter/callback/{STATE}")), Access::Public);
        assert_eq!(access(&Method::GET, "/oauth/openrouter/callback/x"), Access::Public, "outside /api/ there is no token to ask for; the Host and the state guard it");
        for method in [Method::GET, Method::HEAD, Method::POST, Method::PUT, Method::DELETE] {
            assert_eq!(access(&method, "/api/models/oauth/openrouter"), Access::Private, "{method}");
        }
        // and the route table names exactly the one public path outside /api/
        let code = include_str!("server.rs").split("mod tests {").next().unwrap();
        let outside: Vec<&str> = code.split(".route(\"").skip(1).map(|r| r.split('"').next().unwrap()).filter(|p| !p.starts_with("/api") && !matches!(*p, "/" | "/index.html" | "/ws")).collect();
        assert_eq!(outside, ["/oauth/openrouter/callback/:state"]);
    }

    // ---- the chat and the settings routes ----

    fn py() -> Option<&'static str> {
        ["../.venv/Scripts/python.exe", "../.venv/bin/python"].into_iter().find(|p| std::path::Path::new(p).exists())
    }

    /// A chat whose program is the Python `code`, counting how often it is started.
    fn chat_running(code: &'static str) -> Option<(Arc<crate::chat_job::ChatJobs>, Arc<std::sync::atomic::AtomicUsize>)> {
        let python = py()?;
        let started = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let count = started.clone();
        let chat = crate::chat_job::ChatJobs::new(Arc::new(move || {
            count.fetch_add(1, Ordering::SeqCst);
            let mut c = tokio::process::Command::new(python);
            c.args(["-c", code]);
            c
        }));
        Some((chat, started))
    }

    const SLEEPS: &str = "import sys, time\nsys.stdin.read()\ntime.sleep(30)";
    const ANSWERS: &str = "import json, sys\nsys.stdin.read()\nprint(json.dumps({'event': 'done', 'reply': 'ok', 'card': None, 'disclaimer': False, 'steps': 1}))";

    async fn start_chat(chat: Option<Arc<crate::chat_job::ChatJobs>>, check: Option<Arc<crate::models::ModelsCheck>>, reply: fn(HelperOp) -> HelperResult) -> (u16, AppState, CancellationToken, Asked) {
        let asked: Asked = Arc::default();
        let seen = asked.clone();
        let models = crate::models::ModelsAdmin::new(Arc::new(move |op, args| {
            seen.lock().unwrap().push((op, args));
            Box::pin(async move { reply(op) })
        }));
        let adjust: crate::bars::AdjustFetcher = Arc::new(|_s| Box::pin(async { None }));
        let portfolio = crate::portfolio::PortfolioCache::new(Arc::new(|| Box::pin(async { HelperResult::Failed("start_failed") })));
        let analyse = Arc::new(crate::analyse_worker::AnalyseWorker::new(vec!["no-such-program-xyz".into()]));
        let (port, state, stop) = start_parts(PathBuf::from("no/such.duckdb"), false, adjust, analyse, portfolio, models, chat, check).await;
        (port, state, stop, asked)
    }

    fn chat_ops(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::ChatHistory => r#"{"ok":true,"data":{"entries":[],"problem":""}}"#,
            HelperOp::ChatClear => r#"{"ok":true,"data":{"deleted":2}}"#,
            HelperOp::ChatSettingsGet => r#"{"ok":true,"data":{"broker_tools":false,"allow_free_private":false,"problem":""}}"#,
            HelperOp::ChatSettingsSet => r#"{"ok":true,"data":{"broker_tools":true,"allow_free_private":false}}"#,
            HelperOp::ModelsSettingsSave => r#"{"ok":true,"data":{"enabled":{},"order":[],"agent":null,"judge_other_family":false}}"#,
            _ => r#"{"ok":true,"data":{"model_ready":true,"broker":null,"mode":"paper"}}"#,
        })
    }

    async fn job_settles(port: u16) -> serde_json::Value {
        for _ in 0..1200 {
            let v = page_request(port, Method::GET, "/api/chat/job").send().await.unwrap().json::<serde_json::Value>().await.unwrap();
            if v["state"] != "running" {
                return v;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        panic!("the turn did not finish");
    }

    const NEW_ROUTES: [(&str, &str); 17] = [
        ("POST", "/api/chat"),
        ("GET", "/api/chat/job"),
        ("POST", "/api/chat/confirm"),
        ("GET", "/api/chat/history"),
        ("DELETE", "/api/chat/history"),
        ("GET", "/api/chat/settings"),
        ("PUT", "/api/chat/settings"),
        ("PUT", "/api/models/settings"),
        ("POST", "/api/models/check"),
        ("GET", "/api/models/check"),
        ("GET", "/api/setup"),
        ("GET", "/api/models/picker"),
        ("PUT", "/api/models/picks"),
        ("PUT", "/api/models/custom/ollama"),
        ("DELETE", "/api/models/custom/ollama"),
        ("PUT", "/api/models/custom/ollama/key"),
        ("DELETE", "/api/models/custom/ollama/key"),
    ];

    #[tokio::test]
    async fn chat_and_settings_routes_need_the_launch_token() {
        let Some((chat, started)) = chat_running(ANSWERS) else { return };
        let (port, _state, stop, asked) = start_chat(Some(chat), None, chat_ops).await;
        let plain = reqwest::Client::new();
        for (method, path) in NEW_ROUTES {
            let method = Method::from_bytes(method.as_bytes()).unwrap();
            let body = r#"{"text":"hello","action":"0123456789abcdef","decision":"run","agent":"codex","broker_tools":true}"#;
            let none = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("content-type", "application/json").body(body).send().await.unwrap();
            assert_eq!(none.status(), 403, "{method} {path}");
            assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token", "{method} {path}");
            let wrong = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header(TOKEN_HEADER, "f".repeat(64)).body(body).send().await.unwrap();
            assert_eq!(wrong.status(), 403, "{method} {path}");
            let foreign = client().request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("Origin", "http://evil.test").body(body).send().await.unwrap();
            assert_eq!(foreign.status(), 403, "{method} {path}");
        }
        assert_eq!(started.load(Ordering::SeqCst), 0, "nothing was started");
        assert_eq!(asked.lock().unwrap().len(), 0, "the helper was not asked");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_message_starts_a_turn_and_its_text_is_in_no_reply_and_no_work_status() {
        let Some((chat, started)) = chat_running(ANSWERS) else { return };
        let (port, _state, stop, _asked) = start_chat(Some(chat), None, chat_ops).await;
        let r = page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "TOPSECRETTEXT"})).send().await.unwrap();
        assert_eq!(r.status(), 202);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"job": 1}));
        let job = job_settles(port).await;
        assert_eq!((job["state"].as_str(), job["reply"].as_str(), job["id"].as_u64()), (Some("done"), Some("ok"), Some(1)));
        assert_eq!(started.load(Ordering::SeqCst), 1);
        for path in ["/api/chat/job", "/api/work", "/api/models/status"] {
            let text = page_request(port, Method::GET, path).send().await.unwrap().text().await.unwrap();
            assert!(!text.contains("TOPSECRETTEXT"), "{path}");
        }
        for bad in [serde_json::json!({}), serde_json::json!({"text": 5}), serde_json::json!({"text": ""}), serde_json::json!({"text": "  \n"}), serde_json::json!({"text": "a\u{0}b"}), serde_json::json!({"text": "x".repeat(4001)})] {
            let r = page_request(port, Method::POST, "/api/chat").json(&bad).send().await.unwrap();
            assert_eq!(r.status(), 400, "{bad}");
        }
        let r = page_request(port, Method::POST, "/api/chat").header("content-type", "application/json").body("not json TOPSECRETTEXT").send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert!(!r.text().await.unwrap().contains("TOPSECRET"));
        let r = page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "x".repeat(70_000)})).send().await.unwrap();
        assert_eq!(r.status(), 413);
        assert_eq!(started.load(Ordering::SeqCst), 1, "a refused request starts nothing");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_second_message_while_a_turn_runs_is_409_with_the_running_job() {
        let Some((chat, started)) = chat_running(SLEEPS) else { return };
        let (port, _state, stop, _asked) = start_chat(Some(chat), None, chat_ops).await;
        let first = page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "one"})).send().await.unwrap();
        assert_eq!(first.status(), 202);
        let job = first.json::<serde_json::Value>().await.unwrap()["job"].as_u64().unwrap();
        let second = page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "two"})).send().await.unwrap();
        assert_eq!(second.status(), 409);
        assert_eq!(second.json::<serde_json::Value>().await.unwrap()["job"], job);
        let click = page_request(port, Method::POST, "/api/chat/confirm").json(&serde_json::json!({"action": "0123456789abcdef", "decision": "run"})).send().await.unwrap();
        assert_eq!(click.status(), 409, "a click waits for the turn too");
        assert_eq!(started.load(Ordering::SeqCst), 1);
        let running = page_request(port, Method::GET, "/api/chat/job").send().await.unwrap().json::<serde_json::Value>().await.unwrap();
        assert_eq!((running["state"].as_str(), running["id"].as_u64()), (Some("running"), Some(job)));
        stop.cancel();
    }

    #[tokio::test]
    async fn confirm_route_checks_the_action_id_shape() {
        let Some((chat, started)) = chat_running(ANSWERS) else { return };
        let (port, _state, stop, _asked) = start_chat(Some(chat), None, chat_ops).await;
        for bad in [
            serde_json::json!({}),
            serde_json::json!({"action": "0123456789abcdef"}),
            serde_json::json!({"action": "0123456789ABCDEF", "decision": "run"}),
            serde_json::json!({"action": "0123456789abcde", "decision": "run"}),
            serde_json::json!({"action": "../../../etc/passwd", "decision": "run"}),
            serde_json::json!({"action": "0123456789abcdef", "decision": "yes"}),
            serde_json::json!({"action": "0123456789abcdef", "decision": true}),
            serde_json::json!({"action": 5, "decision": "run"}),
        ] {
            let r = page_request(port, Method::POST, "/api/chat/confirm").json(&bad).send().await.unwrap();
            assert_eq!(r.status(), 400, "{bad}");
        }
        assert_eq!(started.load(Ordering::SeqCst), 0);
        for decision in ["run", "dismiss"] {
            let r = page_request(port, Method::POST, "/api/chat/confirm").json(&serde_json::json!({"action": "0123456789abcdef", "decision": decision})).send().await.unwrap();
            assert_eq!(r.status(), 202, "{decision}");
            job_settles(port).await;
        }
        assert_eq!(started.load(Ordering::SeqCst), 2);
        stop.cancel();
    }

    #[tokio::test]
    async fn clearing_history_while_a_turn_runs_is_refused() {
        let Some((chat, _started)) = chat_running(SLEEPS) else { return };
        let (port, _state, stop, asked) = start_chat(Some(chat), None, chat_ops).await;
        let idle = page_request(port, Method::DELETE, "/api/chat/history").send().await.unwrap();
        assert_eq!(idle.status(), 200);
        assert_eq!(idle.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"deleted": 2}));
        page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "one"})).send().await.unwrap();
        let busy = page_request(port, Method::DELETE, "/api/chat/history").send().await.unwrap();
        assert_eq!(busy.status(), 409);
        assert_eq!(busy.json::<serde_json::Value>().await.unwrap()["job"], 1);
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ChatClear, vec![])], "only the first clear reached the helper");
        stop.cancel();
    }

    #[tokio::test]
    async fn a_turn_cannot_start_while_the_history_is_being_cleared_and_the_last_reply_goes_with_it() {
        let Some((chat, started)) = chat_running(ANSWERS) else { return };
        let gate = Arc::new(tokio::sync::Notify::new());
        let (opened, entered) = (gate.clone(), Arc::new(tokio::sync::Notify::new()));
        let seen = entered.clone();
        let models = crate::models::ModelsAdmin::new(Arc::new(move |op, _args| {
            let (gate, seen) = (opened.clone(), seen.clone());
            Box::pin(async move {
                if op == HelperOp::ChatClear {
                    seen.notify_one();
                    gate.notified().await; // the clear takes as long as the test says
                }
                chat_ops(op)
            })
        }));
        let adjust: crate::bars::AdjustFetcher = Arc::new(|_s| Box::pin(async { None }));
        let portfolio = crate::portfolio::PortfolioCache::new(Arc::new(|| Box::pin(async { HelperResult::Failed("start_failed") })));
        let analyse = Arc::new(crate::analyse_worker::AnalyseWorker::new(vec!["no-such-program-xyz".into()]));
        let (port, _state, stop) = start_parts(PathBuf::from("no/such.duckdb"), false, adjust, analyse, portfolio, models, Some(chat), None).await;
        // a finished turn whose reply is still held
        page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "one"})).send().await.unwrap();
        assert_eq!(job_settles(port).await["reply"], "ok");
        let clear = tokio::spawn(async move { page_request(port, Method::DELETE, "/api/chat/history").send().await.unwrap().status() });
        entered.notified().await;
        let blocked = page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "two"})).send().await.unwrap();
        assert_eq!(blocked.status(), 409, "no turn starts while a clear runs");
        let click = page_request(port, Method::POST, "/api/chat/confirm").json(&serde_json::json!({"action": "0123456789abcdef", "decision": "dismiss"})).send().await.unwrap();
        assert_eq!(click.status(), 409);
        let second_clear = page_request(port, Method::DELETE, "/api/chat/history").send().await.unwrap();
        assert_eq!(second_clear.status(), 409);
        assert_eq!(started.load(Ordering::SeqCst), 1);
        gate.notify_one();
        assert_eq!(clear.await.unwrap(), 200);
        let after = page_request(port, Method::GET, "/api/chat/job").send().await.unwrap().json::<serde_json::Value>().await.unwrap();
        assert_eq!((after["state"].as_str(), after["id"].as_u64(), after["reply"].clone()), (Some("idle"), Some(1), serde_json::Value::Null), "the cleared chat shows no old answer");
        let next = page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "three"})).send().await.unwrap();
        assert_eq!((next.status().as_u16(), next.json::<serde_json::Value>().await.unwrap()["job"].as_u64()), (202, Some(2)));
        stop.cancel();
    }

    #[tokio::test]
    async fn a_failed_clear_keeps_the_last_reply_and_lets_turns_start() {
        let Some((chat, _started)) = chat_running(ANSWERS) else { return };
        let (port, _state, stop, _asked) = start_chat(Some(chat), None, |_| envelope(r#"{"ok":false,"error":"locked","hint":"x"}"#)).await;
        page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "one"})).send().await.unwrap();
        assert_eq!(job_settles(port).await["reply"], "ok");
        assert_eq!(page_request(port, Method::DELETE, "/api/chat/history").send().await.unwrap().status(), 400);
        assert_eq!(page_request(port, Method::GET, "/api/chat/job").send().await.unwrap().json::<serde_json::Value>().await.unwrap()["reply"], "ok");
        assert_eq!(page_request(port, Method::POST, "/api/chat").json(&serde_json::json!({"text": "two"})).send().await.unwrap().status(), 202);
        stop.cancel();
    }

    #[tokio::test]
    async fn the_chat_reads_pass_the_helpers_data_and_a_failed_helper_is_502_or_503() {
        let (port, _state, stop, asked) = start_chat(None, None, chat_ops).await;
        for (path, key) in [("/api/chat/history", "entries"), ("/api/chat/settings", "broker_tools"), ("/api/setup", "model_ready")] {
            let r = page_request(port, Method::GET, path).send().await.unwrap();
            assert_eq!(r.status(), 200, "{path}");
            assert!(r.json::<serde_json::Value>().await.unwrap().get(key).is_some(), "{path}");
        }
        assert_eq!(asked.lock().unwrap().iter().map(|a| a.0).collect::<Vec<_>>(), [HelperOp::ChatHistory, HelperOp::ChatSettingsGet, HelperOp::SetupStatus]);
        stop.cancel();
        let (port, _state, stop, _asked) = start_chat(None, None, |_| envelope(r#"{"ok":false,"error":"nothing","hint":"x"}"#)).await;
        for path in ["/api/chat/history", "/api/chat/settings", "/api/setup"] {
            assert_eq!(page_request(port, Method::GET, path).send().await.unwrap().status(), 502, "{path}");
        }
        stop.cancel();
        let (port, _state, stop, _asked) = start_chat(None, None, |_| HelperResult::Refused(crate::bounded::Refusal::QueueFull { capacity: 8 })).await;
        for path in ["/api/chat/history", "/api/chat/settings", "/api/setup"] {
            let r = page_request(port, Method::GET, path).send().await.unwrap();
            assert_eq!(r.status(), 503, "{path}");
            assert_eq!(r.json::<serde_json::Value>().await.unwrap()["reason"], "queue_full");
        }
        stop.cancel();
    }

    #[tokio::test]
    async fn chat_settings_put_sends_name_value_words_and_refuses_other_bodies() {
        let (port, _state, stop, asked) = start_chat(None, None, chat_ops).await;
        let r = page_request(port, Method::PUT, "/api/chat/settings").json(&serde_json::json!({"broker_tools": true, "allow_free_private": false})).send().await.unwrap();
        assert_eq!(r.status(), 200);
        page_request(port, Method::PUT, "/api/chat/settings").json(&serde_json::json!({"broker_tools": false})).send().await.unwrap();
        for bad in [serde_json::json!({}), serde_json::json!({"broker_tools": "yes"}), serde_json::json!({"broker_tools": true, "allow_free_private": 1})] {
            assert_eq!(page_request(port, Method::PUT, "/api/chat/settings").json(&bad).send().await.unwrap().status(), 400, "{bad}");
        }
        assert_eq!(
            *asked.lock().unwrap(),
            vec![
                (HelperOp::ChatSettingsSet, vec!["broker_tools=true".to_string(), "allow_free_private=false".to_string()]),
                (HelperOp::ChatSettingsSet, vec!["broker_tools=false".to_string()]),
            ]
        );
        stop.cancel();
    }

    #[tokio::test]
    async fn chat_settings_put_sends_always_use_model_as_a_word() {
        let (port, _state, stop, asked) = start_chat(None, None, chat_ops).await;
        let r = page_request(port, Method::PUT, "/api/chat/settings").json(&serde_json::json!({"broker_tools": false, "always_use_model": true})).send().await.unwrap();
        assert_eq!(r.status(), 200);
        for bad in [serde_json::json!({"broker_tools": false, "always_use_model": "true"}), serde_json::json!({"broker_tools": false, "always_use_model": 1})] {
            assert_eq!(page_request(port, Method::PUT, "/api/chat/settings").json(&bad).send().await.unwrap().status(), 400, "{bad}");
        }
        assert_eq!(*asked.lock().unwrap(), vec![(HelperOp::ChatSettingsSet, vec!["broker_tools=false".to_string(), "always_use_model=true".to_string()])], "a bad value never reaches the helper");
        stop.cancel();
    }

    #[tokio::test]
    async fn models_settings_route_refuses_an_unknown_provider_or_agent_before_the_helper() {
        let (port, _state, stop, asked) = start_chat(None, None, chat_ops).await;
        let good = serde_json::json!({"enabled": {"openai": true, "nvidia": false, "claude-code": true}, "order": ["openrouter", "openai"], "agent": "claude-code", "judge_other_family": true, "acknowledged": true});
        for bad in [
            serde_json::json!({"enabled": {"azure": true}, "order": [], "agent": null, "judge_other_family": false}),
            serde_json::json!({"enabled": {"--help": true}, "order": [], "agent": null, "judge_other_family": false}),
            serde_json::json!({"enabled": {}, "order": ["openai", "azure"], "agent": null, "judge_other_family": false}),
            serde_json::json!({"enabled": {}, "order": ["claude-code"], "agent": null, "judge_other_family": false}),
            serde_json::json!({"enabled": {}, "order": ["openai", "openai"], "agent": null, "judge_other_family": false}),
            serde_json::json!({"enabled": {}, "order": [], "agent": "emacs", "judge_other_family": false}),
            serde_json::json!({"enabled": {}, "order": [], "agent": "openai", "judge_other_family": false}),
            serde_json::json!({"enabled": {"openai": "yes"}, "order": [], "agent": null, "judge_other_family": false}),
            serde_json::json!({"enabled": {}, "order": [], "agent": null}),
            serde_json::json!({"enabled": {}, "order": [], "agent": null, "judge_other_family": false, "acknowledged": "yes"}),
            serde_json::json!([]),
        ] {
            let r = page_request(port, Method::PUT, "/api/models/settings").json(&bad).send().await.unwrap();
            assert_eq!(r.status(), 400, "{bad}");
            assert!(r.json::<serde_json::Value>().await.unwrap()["error"].is_string());
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "the helper was not asked");
        assert_eq!(page_request(port, Method::PUT, "/api/models/settings").json(&good).send().await.unwrap().status(), 200);
        let sent = asked.lock().unwrap()[0].clone();
        assert_eq!(sent.0, HelperOp::ModelsSettingsSave);
        let mut words = sent.1.clone();
        words.sort();
        let mut expected = ["disable=nvidia", "enable=claude-code", "enable=openai", "order=openrouter,openai", "agent=claude-code", "judge_other_family=true", "acknowledged=true"].map(String::from).to_vec();
        expected.sort();
        assert_eq!(words, expected);
        assert!(sent.1.len() <= crate::helper::MAX_ARGS_IN_HELPER);
        stop.cancel();
    }

    #[tokio::test]
    async fn an_agent_switched_on_without_the_warning_accepted_is_the_helpers_refusal_shown_as_400() {
        let (port, _state, stop, _asked) = start_chat(None, None, |_| envelope(r#"{"ok":false,"error":"Using a subscription this way may breach the vendor's terms","hint":"send acknowledged"}"#)).await;
        let body = serde_json::json!({"enabled": {"claude-code": true}, "order": [], "agent": null, "judge_other_family": false});
        let r = page_request(port, Method::PUT, "/api/models/settings").json(&body).send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert!(r.json::<serde_json::Value>().await.unwrap()["error"].as_str().unwrap().contains("subscription"));
        stop.cancel();
    }

    #[tokio::test]
    async fn the_agent_check_route_starts_one_check_and_reports_it() {
        let Some(python) = py() else { return };
        let check = crate::models::ModelsCheck::new(Arc::new(move |agent| {
            let mut c = tokio::process::Command::new(python);
            c.args(["-c", "import sys, time\ntime.sleep(0.4)\nprint('{\"ok\": true, \"data\": {\"agent\": \"' + sys.argv[1] + '\", \"version\": \"1\", \"reason\": \"passed\"}}')", agent]);
            c
        }));
        let (port, _state, stop, asked) = start_chat(None, Some(check), chat_ops).await;
        for bad in [serde_json::json!({}), serde_json::json!({"agent": "emacs"}), serde_json::json!({"agent": 5}), serde_json::json!({"agent": "claude-code", "acknowledged": "yes"}), serde_json::json!({"agent": "claude-code", "probe": true})] {
            assert_eq!(page_request(port, Method::POST, "/api/models/check").json(&bad).send().await.unwrap().status(), 400, "{bad}");
        }
        // not accepted, and the agent is not switched on (the stand-in status lists none): refused, and nothing started
        let r = page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "claude-code"})).send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert!(r.json::<serde_json::Value>().await.unwrap()["error"].as_str().unwrap().contains("warning"));
        assert_eq!(page_request(port, Method::GET, "/api/models/check").send().await.unwrap().json::<serde_json::Value>().await.unwrap()["state"], "idle");
        let r = page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "claude-code", "acknowledged": true})).send().await.unwrap();
        assert_eq!(r.status(), 202);
        let busy = page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "claude-code", "acknowledged": true})).send().await.unwrap();
        assert_eq!(busy.status(), 409);
        let mut state = serde_json::Value::Null;
        for _ in 0..200 {
            state = page_request(port, Method::GET, "/api/models/check").send().await.unwrap().json().await.unwrap();
            if state["state"] != "running" {
                break;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        assert_eq!((state["state"].as_str(), state["agent"].as_str(), state["result"]["ok"].clone()), (Some("done"), Some("claude-code"), serde_json::json!(true)));
        assert!(asked.lock().unwrap().iter().all(|(op, _)| *op == HelperOp::ModelsStatus), "the check itself is not a helper operation; only the status is read, to see whether the agent is on");
        stop.cancel();
    }

    #[tokio::test]
    async fn the_agent_check_needs_no_acceptance_for_an_agent_that_is_already_switched_on() {
        let Some(python) = py() else { return };
        let check = crate::models::ModelsCheck::new(Arc::new(move |agent| {
            let mut c = tokio::process::Command::new(python);
            c.args(["-c", "import sys\nprint('{\"ok\": true, \"data\": {\"agent\": \"' + sys.argv[1] + '\", \"version\": \"1\", \"reason\": \"passed\"}}')", agent]);
            c
        }));
        let (port, _state, stop, _asked) = start_chat(None, Some(check), |_| envelope(r#"{"ok":true,"data":{"providers":[],"order":[],"agents":[{"name":"claude-code","enabled":true},{"name":"codex","enabled":true}]}}"#)).await;
        assert_eq!(page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "claude-code"})).send().await.unwrap().status(), 202);
        tokio::time::sleep(Duration::from_millis(500)).await;
        assert_eq!(page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "codex"})).send().await.unwrap().status(), 400, "switched on is no acknowledgement for a contained agent: only the stored one counts");
        stop.cancel();
    }

    // ---- contained agents: the acknowledgement routes and the gates that read the stored acknowledgement ----

    const ACK_ROUTES: [(&str, &str); 2] = [("PUT", "/api/models/agents/codex/ack"), ("DELETE", "/api/models/agents/codex/ack")];

    #[tokio::test]
    async fn ack_routes_need_token_and_same_origin() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        let plain = reqwest::Client::new();
        for (method, path) in ACK_ROUTES {
            let method = Method::from_bytes(method.as_bytes()).unwrap();
            let body = r#"{"version":"codex-2026-12-24"}"#;
            let none = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("content-type", "application/json").body(body).send().await.unwrap();
            assert_eq!(none.status(), 403, "{method} {path}");
            assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token", "{method} {path}");
            let wrong = plain.request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header(TOKEN_HEADER, "f".repeat(64)).body(body).send().await.unwrap();
            assert_eq!(wrong.status(), 403, "{method} {path}");
            let foreign = client().request(method.clone(), format!("http://127.0.0.1:{port}{path}")).header("Origin", "http://evil.test").body(body).send().await.unwrap();
            assert_eq!(foreign.status(), 403, "{method} {path}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "the helper was not asked");
        stop.cancel();
    }

    #[tokio::test]
    async fn ack_put_refuses_unknown_agent_or_version_before_helper() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        let put = |name: &str, body: String| page_request(port, Method::PUT, &format!("/api/models/agents/{name}/ack")).header("content-type", "application/json").body(body);
        let version = |v: &str| serde_json::json!({"version": v}).to_string();
        for name in ["claude-code", "claude", "Codex", "--help", "a;b", "codex%20", "x".repeat(300).as_str()] {
            let r = put(name, version("codex-2026-12-24")).send().await.unwrap();
            assert_eq!(r.status(), 400, "{name}");
            let text = r.text().await.unwrap();
            assert!(serde_json::from_str::<serde_json::Value>(&text).unwrap()["error"].is_string() && !text.contains("xxxx"), "{text}");
        }
        for body in [
            version("gemini-cli-2026-12-24"), version("codex-2026-12-23"), version("codex-2026-12-24 "), version("CODEX-2026-12-24"), version(""), version("claude-code"),
            r#"{}"#.into(), r#"{"version":5}"#.into(), r#"{"version":null}"#.into(), r#"{"version":["codex-2026-12-24"]}"#.into(), r#"{"ver":"codex-2026-12-24"}"#.into(),
            r#"{"version":"codex-2026-12-24","extra":true}"#.into(), r#"["codex-2026-12-24"]"#.into(), "not json".into(), String::new(),
        ] {
            let r = put("codex", body.clone()).send().await.unwrap();
            assert_eq!(r.status(), 400, "{body}");
            assert!(r.json::<serde_json::Value>().await.unwrap()["error"].is_string(), "{body}");
        }
        assert_eq!(put("gemini-cli", version("codex-2026-12-24")).send().await.unwrap().status(), 400, "a version of another agent's text");
        assert_eq!(put("codex", format!("{{\"version\":\"codex-2026-12-24\",\"pad\":\"{}\"}}", "x".repeat(crate::models::ACK_BODY_MAX))).send().await.unwrap().status(), 413);
        for name in ["claude-code", "claude", "--help", "a;b"] {
            assert_eq!(page_request(port, Method::DELETE, &format!("/api/models/agents/{name}/ack")).send().await.unwrap().status(), 400, "DELETE {name}");
        }
        assert_eq!(asked.lock().unwrap().len(), 0, "the stand-in helper was never called");
        // a good version goes to the helper as the two words Python takes, nothing else
        assert_eq!(put("codex", version("codex-2026-12-24")).send().await.unwrap().status(), 200);
        assert_eq!(put("gemini-cli", version("gemini-cli-2026-12-24")).send().await.unwrap().status(), 200);
        assert_eq!(page_request(port, Method::DELETE, "/api/models/agents/gemini-cli/ack").send().await.unwrap().status(), 200);
        assert_eq!(
            *asked.lock().unwrap(),
            vec![
                (HelperOp::AgentAckSet, vec!["codex".to_string(), "codex-2026-12-24".to_string()]),
                (HelperOp::AgentAckSet, vec!["gemini-cli".to_string(), "gemini-cli-2026-12-24".to_string()]),
                (HelperOp::AgentAckDelete, vec!["gemini-cli".to_string()]),
            ]
        );
        stop.cancel();
    }

    #[tokio::test]
    async fn an_ack_the_helper_refused_is_a_400_and_one_not_answered_may_have_run() {
        let (port, _state, stop, _asked) = start_models(|_| envelope(r#"{"ok":false,"error":"the acknowledgements file cannot be read; it was left as it is","hint":"fix it"}"#)).await;
        let r = page_request(port, Method::DELETE, "/api/models/agents/codex/ack").send().await.unwrap();
        assert_eq!(r.status(), 400);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["hint"], "fix it");
        stop.cancel();
        let (port, _state, stop, asked) = start_models(|_| HelperResult::Expired { job: 1 }).await;
        let r = page_request(port, Method::PUT, "/api/models/agents/codex/ack").json(&serde_json::json!({"version": "codex-2026-12-24"})).send().await.unwrap();
        assert_eq!(r.status(), 503);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["may_have_run"], true);
        assert_eq!(asked.lock().unwrap().len(), 1, "not asked a second time");
        stop.cancel();
    }

    /// The connections status as the helper will give it once Python adds the row fields: Codex not acknowledged, Gemini CLI acknowledged.
    fn contained_ops(op: HelperOp) -> HelperResult {
        envelope(match op {
            HelperOp::ConnectionsStatus => r#"{"ok":true,"data":{"providers":[],"agents":[{"name":"claude-code","enabled":true},{"name":"codex","enabled":true,"acknowledged":false},{"name":"gemini-cli","enabled":false,"acknowledged":true}]}}"#,
            HelperOp::ModelsSettingsSave => r#"{"ok":true,"data":{"enabled":{},"order":[],"agent":null,"judge_other_family":false}}"#,
            _ => r#"{"ok":true,"data":{"providers":[],"order":[],"agents":[{"name":"claude-code","enabled":true},{"name":"codex","enabled":true},{"name":"gemini-cli","enabled":true}]}}"#,
        })
    }

    /// A check whose program cannot start: the job ends in `failed`, which is enough to see that it was started and how often.
    fn counted_check() -> (Arc<crate::models::ModelsCheck>, Arc<std::sync::atomic::AtomicUsize>) {
        let launched = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let count = launched.clone();
        let check = crate::models::ModelsCheck::new(Arc::new(move |_agent| {
            count.fetch_add(1, Ordering::SeqCst);
            tokio::process::Command::new("no-such-program-xyz")
        }));
        (check, launched)
    }

    #[tokio::test]
    async fn check_of_contained_agent_needs_stored_ack() {
        let (check, launched) = counted_check();
        let (port, _state, stop, asked) = start_chat(None, Some(check), contained_ops).await;
        let post = |body: serde_json::Value| async move { page_request(port, Method::POST, "/api/models/check").json(&body).send().await.unwrap() };
        // the status says not acknowledged: 400 whatever the body claims, and whether or not the agent is switched on
        for body in [
            serde_json::json!({"agent": "codex", "acknowledged": true}),
            serde_json::json!({"agent": "codex"}),
            serde_json::json!({"agent": "codex", "acknowledged": true, "probe": true}),
            serde_json::json!({"agent": "codex", "acknowledged": "yes"}),
        ] {
            let r = post(body.clone()).await;
            assert_eq!(r.status(), 400, "{body}");
            assert!(r.json::<serde_json::Value>().await.unwrap()["error"].as_str().unwrap().contains("warning"), "{body}");
        }
        assert_eq!(launched.load(Ordering::SeqCst), 0, "no check was started");
        assert_eq!(page_request(port, Method::GET, "/api/models/check").send().await.unwrap().json::<serde_json::Value>().await.unwrap()["state"], "idle");
        assert!(asked.lock().unwrap().iter().all(|(op, _)| *op == HelperOp::ConnectionsStatus), "only the status was read");
        // a name the status does not list is not acknowledged either
        let (port2, _state2, stop2, _asked2) = start_chat(None, None, |_| envelope(r#"{"ok":true,"data":{"agents":[]}}"#)).await;
        assert_eq!(page_request(port2, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "gemini-cli", "acknowledged": true})).send().await.unwrap().status(), 400);
        stop2.cancel();
        // the one that is acknowledged starts, with no acknowledged in the body
        assert_eq!(post(serde_json::json!({"agent": "gemini-cli"})).await.status(), 202);
        assert_eq!(launched.load(Ordering::SeqCst), 1);
        // a probe flag must be a bool
        assert_eq!(post(serde_json::json!({"agent": "gemini-cli", "probe": "yes"})).await.status(), 400);
        stop.cancel();
    }

    #[tokio::test]
    async fn check_of_contained_agent_with_probe_starts_once_and_an_unreadable_status_stops_it() {
        let (check, launched) = counted_check();
        let (port, _state, stop, _asked) = start_chat(None, Some(check), contained_ops).await;
        let r = page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "gemini-cli", "probe": true})).send().await.unwrap();
        assert_eq!(r.status(), 202);
        assert_eq!(launched.load(Ordering::SeqCst), 1);
        stop.cancel();
        let (check, launched) = counted_check();
        let (port, _state, stop, _asked) = start_chat(None, Some(check), |_| HelperResult::Failed("no_answer")).await;
        assert_eq!(page_request(port, Method::POST, "/api/models/check").json(&serde_json::json!({"agent": "gemini-cli"})).send().await.unwrap().status(), 503, "no stored acknowledgement could be read: refused, not assumed");
        assert_eq!(launched.load(Ordering::SeqCst), 0);
        stop.cancel();
    }

    #[tokio::test]
    async fn settings_enable_contained_needs_stored_ack() {
        let (port, _state, stop, asked) = start_chat(None, None, contained_ops).await;
        let put = |enabled: serde_json::Value, ack: bool| {
            let body = serde_json::json!({"enabled": enabled, "order": [], "agent": null, "judge_other_family": false, "acknowledged": ack});
            async move { page_request(port, Method::PUT, "/api/models/settings").json(&body).send().await.unwrap() }
        };
        let saved = || asked.lock().unwrap().iter().filter(|(op, _)| *op == HelperOp::ModelsSettingsSave).count();
        // codex is not acknowledged: 400 even with the body's own acknowledged, and nothing is saved (not even the other switches in the body)
        for ack in [false, true] {
            let r = put(serde_json::json!({"codex": true, "openai": true}), ack).await;
            assert_eq!(r.status(), 400);
            assert!(r.json::<serde_json::Value>().await.unwrap()["error"].as_str().unwrap().contains("warning"));
        }
        assert_eq!(put(serde_json::json!({"gemini-cli": true, "codex": true}), false).await.status(), 400, "one unacknowledged agent refuses the whole body");
        assert_eq!(saved(), 0);
        // an acknowledged one, switching a contained agent off, and an other agent need no stored acknowledgement
        assert_eq!(put(serde_json::json!({"gemini-cli": true}), false).await.status(), 200);
        assert_eq!(put(serde_json::json!({"codex": false}), false).await.status(), 200);
        assert_eq!(put(serde_json::json!({"claude-code": true, "openai": true}), true).await.status(), 200);
        assert_eq!(saved(), 3);
        let status_reads = asked.lock().unwrap().iter().filter(|(op, _)| *op == HelperOp::ConnectionsStatus).count();
        assert_eq!(status_reads, 4, "the status is read once per body that turns a contained agent on, and for no other");
        stop.cancel();
        // a status that cannot be had is not read as acknowledged
        let (port, _state, stop, asked) = start_chat(None, None, |op| if op == HelperOp::ConnectionsStatus { HelperResult::Failed("no_answer") } else { chat_ops(op) }).await;
        let body = serde_json::json!({"enabled": {"gemini-cli": true}, "order": [], "agent": null, "judge_other_family": false});
        assert_eq!(page_request(port, Method::PUT, "/api/models/settings").json(&body).send().await.unwrap().status(), 503);
        assert!(asked.lock().unwrap().iter().all(|(op, _)| *op != HelperOp::ModelsSettingsSave));
        stop.cancel();
    }

    #[tokio::test]
    async fn login_gate_covers_codex() {
        let (port, _state, stop, asked) = start_models(connection_ops).await;
        let login = |name: &'static str| async move { page_request(port, Method::POST, &format!("/api/models/agents/{name}/login")).send().await.unwrap().status() };
        assert_eq!(login("codex").await, 200);
        assert_eq!(login("codex").await, 429, "a second window for Codex within 30 s");
        assert_eq!(login("gemini-cli").await, 200, "Gemini CLI has its own window");
        assert_eq!(login("gemini-cli").await, 429);
        assert_eq!(login("claude-code").await, 200, "and so does Claude Code");
        assert_eq!(
            *asked.lock().unwrap(),
            vec![
                (HelperOp::AgentLogin, vec!["codex".to_string()]),
                (HelperOp::AgentLogin, vec!["gemini-cli".to_string()]),
                (HelperOp::AgentLogin, vec!["claude-code".to_string()]),
            ]
        );
        stop.cancel();
    }

    // ---- the refresh of the detected model lists ----

    /// A server whose refresh job runs what `command` makes, counting the starts.
    async fn start_refresh(command: impl Fn() -> tokio::process::Command + Send + Sync + 'static) -> (u16, AppState, CancellationToken, Arc<std::sync::atomic::AtomicUsize>) {
        let launched = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let count = launched.clone();
        let refresh = crate::models::ModelsRefresh::new(Arc::new(move || {
            count.fetch_add(1, Ordering::SeqCst);
            command()
        }));
        let adjust: crate::bars::AdjustFetcher = Arc::new(|_s| Box::pin(async { None }));
        let portfolio = crate::portfolio::PortfolioCache::new(Arc::new(|| Box::pin(async { HelperResult::Failed("start_failed") })));
        let analyse = Arc::new(crate::analyse_worker::AnalyseWorker::new(vec!["no-such-program-xyz".into()]));
        let (port, state, stop) = start_parts_refresh(PathBuf::from("no/such.duckdb"), false, adjust, analyse, portfolio, no_models(), None, None, Some(refresh)).await;
        (port, state, stop, launched)
    }

    async fn refresh_state(port: u16) -> serde_json::Value {
        page_request(port, Method::GET, "/api/models/refresh").send().await.unwrap().json().await.unwrap()
    }

    async fn refresh_settles(port: u16) -> serde_json::Value {
        for _ in 0..400 {
            let v = refresh_state(port).await;
            if v["state"] != "running" {
                return v;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
        panic!("the refresh did not finish");
    }

    #[tokio::test]
    async fn refresh_body_rules() {
        let (port, _state, stop, launched) = start_refresh(|| tokio::process::Command::new("no-such-program-xyz")).await;
        let post = |body: String| async move { page_request(port, Method::POST, "/api/models/refresh").header("content-type", "application/json").body(body).send().await.unwrap() };
        let listed = |names: &[String]| serde_json::json!({"routes": names}).to_string();
        let many = |n: usize| (0..n).map(|i| format!("custom:r{i}")).collect::<Vec<_>>();
        let mut bad: Vec<String> = ["", "not json SECRETVALUE", "[]", r#""all""#, "{}", r#"{"route":["openai"]}"#, r#"{"routes":null}"#, r#"{"routes":[]}"#, r#"{"routes":"openai"}"#, r#"{"routes":"ALL"}"#, r#"{"routes":{"openai":true}}"#,
            r#"{"routes":[5]}"#, r#"{"routes":["openai",null]}"#, r#"{"routes":["openai","openai"]}"#, r#"{"routes":["SECRETVALUE"]}"#, r#"{"routes":["all"]}"#, r#"{"routes":["--help"]}"#, r#"{"routes":["custom:openai"]}"#].map(String::from).to_vec();
        bad.push(listed(&many(13)));
        for body in bad {
            let r = post(body.clone()).await;
            assert_eq!(r.status(), 400, "{body}");
            assert!(!r.text().await.unwrap().contains("SECRETVALUE"), "{body}");
        }
        assert_eq!(post(serde_json::json!({"routes": "all", "pad": "x".repeat(8192)}).to_string()).await.status(), 413);
        assert_eq!(launched.load(Ordering::SeqCst), 0, "nothing was started");
        assert_eq!(refresh_state(port).await, serde_json::json!({"state": "idle", "routes": null, "result": null}));
        // 12 routes and "all" start the job; the answer is the job's status
        let r = post(listed(&many(12))).await;
        assert_eq!(r.status(), 202);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["routes"], serde_json::json!(many(12)));
        assert_eq!(refresh_settles(port).await["result"], serde_json::json!({"ok": false, "error": "the refresh could not be started"}));
        let r = post(r#"{"routes":"all"}"#.into()).await;
        assert_eq!(r.status(), 202);
        assert_eq!(r.json::<serde_json::Value>().await.unwrap()["routes"], "all");
        refresh_settles(port).await;
        assert_eq!(launched.load(Ordering::SeqCst), 2);
        stop.cancel();
    }

    #[tokio::test]
    async fn refresh_runs_one_at_a_time_and_get_holds_the_result() {
        let Some(python) = py() else { return };
        let (port, _state, stop, launched) = start_refresh(move || {
            let mut c = tokio::process::Command::new(python);
            c.args(["-c", "import sys, json, time\ntime.sleep(0.6)\nprint(json.dumps({'ok': True, 'data': {'routes': {r: {'source': 'detected', 'shown': 1, 'total': 1, 'error': None} for r in sys.argv[2::2]}}}))"]);
            c
        })
        .await;
        let post = |body: serde_json::Value| async move { page_request(port, Method::POST, "/api/models/refresh").json(&body).send().await.unwrap() };
        assert_eq!(post(serde_json::json!({"routes": ["openai"]})).await.status(), 202);
        let busy = post(serde_json::json!({"routes": "all"})).await;
        assert_eq!(busy.status(), 409);
        assert_eq!(busy.json::<serde_json::Value>().await.unwrap(), serde_json::json!({"error": "a refresh is running", "routes": ["openai"]}));
        assert_eq!(launched.load(Ordering::SeqCst), 1);
        assert_eq!(refresh_settles(port).await, serde_json::json!({"state": "done", "routes": ["openai"], "result": {"ok": true, "data": {"routes": [{"route": "openai", "source": "detected", "shown": 1, "error": null}]}}}));
        stop.cancel();
    }

    #[tokio::test]
    async fn refresh_route_table_private() {
        assert!(ROUTES.iter().any(|r| r.0 == "/api/models/refresh" && r.1 == "/api/models/refresh" && !r.2));
        for method in [Method::GET, Method::HEAD, Method::POST, Method::PUT, Method::DELETE] {
            assert_eq!(access(&method, "/api/models/refresh"), Access::Private, "{method}");
        }
        let (port, _state, stop, launched) = start_refresh(|| tokio::process::Command::new("no-such-program-xyz")).await;
        let url = format!("http://127.0.0.1:{port}/api/models/refresh");
        let plain = reqwest::Client::new();
        for method in [Method::GET, Method::POST] {
            let body = r#"{"routes":"all"}"#;
            let none = plain.request(method.clone(), &url).header("content-type", "application/json").body(body).send().await.unwrap();
            assert_eq!(none.status(), 403, "{method}");
            assert_eq!(none.json::<serde_json::Value>().await.unwrap()["code"], "token", "{method}");
            let wrong = plain.request(method.clone(), &url).header(TOKEN_HEADER, "f".repeat(64)).body(body).send().await.unwrap();
            assert_eq!(wrong.status(), 403, "{method}");
            let foreign = client().request(method.clone(), &url).header("Origin", "http://evil.test").body(body).send().await.unwrap();
            assert_eq!(foreign.status(), 403, "{method}");
        }
        assert_eq!(launched.load(Ordering::SeqCst), 0, "nothing was started");
        for method in [Method::PUT, Method::DELETE] {
            assert_eq!(page_request(port, method.clone(), "/api/models/refresh").send().await.unwrap().status(), 405, "{method}");
        }
        assert_eq!(refresh_state(port).await["state"], "idle");
        stop.cancel();
    }
}
