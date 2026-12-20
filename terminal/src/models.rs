//! The dashboard's model settings: what models are reached and by which keys, and storing or deleting a provider key. All three are Python's work, asked of a warm helper of its own.
//!
//! A key passes through here once, from the request to the helper's stdin. It is never kept, logged, put on a command line or sent back: a request is refused with fixed text before the helper sees a badly shaped one,
//! the pool records only the operation's name, and nothing is cached. As for the portfolio, the command is never run from here when the helper cannot do the work (the route says 503).
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;

use serde_json::Value;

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

pub struct ModelsAdmin {
    source: SettingsSource,
}

impl ModelsAdmin {
    pub fn new(source: SettingsSource) -> Arc<Self> {
        Arc::new(ModelsAdmin { source })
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

    /// The envelope's data.
    async fn ask(&self, op: HelperOp, args: Vec<String>) -> Result<Value, Fault> {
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
}
