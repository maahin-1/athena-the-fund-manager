//! The portfolio column's data: funds and holdings from the broker, read by the warm Python helper (`portfolio` op) and kept for 30 seconds.
//!
//! Three rules follow from the broker login. Requests that find no fresh answer share ONE helper call (two logins at once can end each other's session), and
//! that holds for a failed call too: everything that was waiting when it was made gets its answer. Every answer of a call that reached the helper is kept for 30 seconds,
//! a failure too (502, and 503 for a deadline, a helper that failed, a reply that could not be read or a call that may have run), so a broker that is down is asked
//! once in 30 seconds and not once per request; a refusal before the helper (a full queue, held, shutting down) is not kept, because nothing was asked. And the route only
//! reads: when the helper cannot do the work it says so (503); the command is never run from here instead, whatever `Next` allows for the other pages.
use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tokio::sync::Mutex;
use tokio::time::Instant;

use crate::helper::{HelperOp, HelperResult, Helpers, Next, Why};

/// How long the answer to a call that reached the helper is kept, good or not.
pub const KEEP_FOR: Duration = Duration::from_secs(30);
/// The whole time one helper call has, wait included.
pub const LIMIT: Duration = Duration::from_secs(20);

/// What asks the helper: the standard one calls it; a test gives a stand-in.
pub type PortfolioSource = Arc<dyn Fn() -> Pin<Box<dyn Future<Output = HelperResult> + Send>> + Send + Sync>;

/// What the route answers.
#[derive(Clone, Debug, PartialEq)]
pub enum Reply {
    /// 200: the envelope's data and `fetched_at`.
    Data(Value),
    /// 502: the envelope said it failed.
    Failed { error: Value, hint: Value },
    /// 503: the helper did not give an answer (`reason` says why).
    Unavailable(&'static str),
}

impl Reply {
    /// Whether the answer is kept for `KEEP_FOR`: the helper was asked and this is what came of it. A refusal before the helper was reached (the queue is full, the work is held, the server is shutting down or a cancel
    /// could not be confirmed) asked nothing of the broker, so the next request asks again.
    fn is_kept(&self) -> bool {
        match self {
            Reply::Data(_) | Reply::Failed { .. } => true,
            Reply::Unavailable(reason) => matches!(*reason, "deadline" | "helper_failed" | "bad_reply" | "may_have_run"),
        }
    }
}

struct Inner {
    /// The answer to the last call that reached the helper, and when it was had.
    kept: Option<(Instant, Reply)>,
    /// The answer to the last helper call whatever it was (a refusal included), for the requests that were waiting for it.
    last: Option<Reply>,
}

pub struct PortfolioCache {
    source: PortfolioSource,
    inner: Mutex<Inner>,
    /// How many helper calls have finished; read before waiting for the lock, so a request knows whether a call finished while it waited.
    finished: AtomicU64,
    /// Milliseconds the clock has been moved on (tests only).
    #[cfg(test)]
    skew_ms: AtomicU64,
}

impl PortfolioCache {
    pub fn new(source: PortfolioSource) -> Arc<Self> {
        Arc::new(PortfolioCache {
            source,
            inner: Mutex::new(Inner { kept: None, last: None }),
            finished: AtomicU64::new(0),
            #[cfg(test)]
            skew_ms: AtomicU64::new(0),
        })
    }

    /// The source that asks the helper for the portfolio, inside `LIMIT`.
    pub fn source_from(helpers: Arc<Helpers>) -> PortfolioSource {
        Arc::new(move || {
            let helpers = helpers.clone();
            Box::pin(async move { helpers.run(HelperOp::Portfolio, &[], LIMIT).await })
        })
    }

    pub fn standard(helpers: Arc<Helpers>) -> Arc<Self> {
        Self::new(Self::source_from(helpers))
    }

    fn now(&self) -> Instant {
        #[cfg(test)]
        return Instant::now() + Duration::from_millis(self.skew_ms.load(Ordering::Relaxed));
        #[cfg(not(test))]
        Instant::now()
    }

    /// Move the cache's clock on, so a test need not wait out the 30 seconds.
    #[cfg(test)]
    pub fn advance_clock(&self, by: Duration) {
        self.skew_ms.fetch_add(by.as_millis() as u64, Ordering::Relaxed);
    }

    fn fresh(&self, inner: &Inner) -> Option<Reply> {
        inner.kept.as_ref().filter(|(at, _)| self.now().saturating_duration_since(*at) < KEEP_FOR).map(|(_, reply)| reply.clone())
    }

    /// The portfolio: the kept answer, or the one a call that is already running gives, or a call of its own. The call runs as its own task, so a page that goes away does not cancel it for the others.
    pub async fn get(self: &Arc<Self>) -> Reply {
        let seen = self.finished.load(Ordering::SeqCst);
        let me = self.clone();
        tokio::spawn(async move { me.fill(seen).await }).await.unwrap_or(Reply::Unavailable("helper_failed"))
    }

    async fn fill(&self, seen: u64) -> Reply {
        let mut inner = self.inner.lock().await;
        if let Some(reply) = self.fresh(&inner) {
            return reply;
        }
        // a call finished while this request waited for the lock: its answer is this request's too
        if self.finished.load(Ordering::SeqCst) > seen {
            if let Some(reply) = &inner.last {
                return reply.clone();
            }
        }
        let reply = reply_from((self.source)().await);
        if reply.is_kept() {
            inner.kept = Some((self.now(), reply.clone()));
        }
        inner.last = Some(reply.clone());
        self.finished.fetch_add(1, Ordering::SeqCst);
        reply
    }
}

/// What the helper's result comes to for the route.
fn reply_from(result: HelperResult) -> Reply {
    match result.next(HelperOp::Portfolio.idempotent()) {
        Next::Output(out) => reply_from_envelope(&out),
        // for a page the command may be run now; here it is not (a second broker login beside the first, from a route that only reads)
        Next::RunCommand => Reply::Unavailable("helper_failed"),
        Next::Stop(why) => Reply::Unavailable(match why {
            Why::Overloaded => "queue_full",
            Why::TimedOut => "deadline",
            Why::Held => "held",
            Why::ShuttingDown => "shutting_down",
            Why::Unconfirmed => "cancel_unconfirmed",
            Why::MayHaveRun => "may_have_run",
        }),
    }
}

fn reply_from_envelope(out: &[u8]) -> Reply {
    let Ok(envelope) = serde_json::from_slice::<Value>(out) else { return Reply::Unavailable("bad_reply") };
    match envelope["ok"] {
        Value::Bool(true) => match envelope.get("data") {
            Some(Value::Object(data)) => {
                let mut body = data.clone();
                body.insert("fetched_at".into(), json!(chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true)));
                Reply::Data(Value::Object(body))
            }
            _ => Reply::Unavailable("bad_reply"),
        },
        Value::Bool(false) => Reply::Failed { error: envelope.get("error").cloned().unwrap_or(Value::Null), hint: envelope.get("hint").cloned().unwrap_or(Value::Null) },
        _ => Reply::Unavailable("bad_reply"),
    }
}
