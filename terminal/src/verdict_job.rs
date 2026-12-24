//! "Make a fresh verdict": runs the project's own Python command for one symbol, one at a time, and reports its state.
//! The command calls the language model (about 30 seconds). Of its output only the reason on a failed run's last line
//! (`{"failed": "..."}`) is forwarded to the page; the rest, and everything on stderr, is dropped.
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{json, Value};
use tokio::io::{AsyncRead, AsyncReadExt};

const LIMIT: Duration = Duration::from_secs(300);
/// How much of the end of the command's output is kept: several times the longest reason line.
const TAIL: usize = 8 * 1024;
/// How long to wait for the output to close once the command has exited (a process it started may still hold it open).
const DRAIN: Duration = Duration::from_secs(5);

/// Reads to the end, keeping only the last `TAIL` bytes, so that the command never blocks on a full pipe.
async fn tail(mut out: impl AsyncRead + Unpin) -> Vec<u8> {
    let mut kept = Vec::new();
    let mut chunk = [0u8; 4096];
    while let Ok(n @ 1..) = out.read(&mut chunk).await {
        kept.extend_from_slice(&chunk[..n]);
        kept.drain(..kept.len().saturating_sub(TAIL));
    }
    kept
}

/// The reason a failed command gave on its last line, cut to 300 characters; otherwise only its exit code.
fn failure_text(stdout: &[u8], code: i32) -> String {
    String::from_utf8_lossy(stdout)
        .lines()
        .last()
        .and_then(|line| serde_json::from_str::<Value>(line).ok())
        .and_then(|v| v["failed"].as_str().map(|why| why.chars().take(300).collect()))
        .unwrap_or_else(|| format!("the verdict command failed (exit code {code})"))
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum State {
    Idle,
    Running(String),
    Done(String),
    Failed(String, String),
}

#[derive(Debug, PartialEq, Eq)]
pub enum StartError {
    BadSymbol,
    Busy,
}

pub fn symbol_ok(symbol: &str) -> bool {
    symbol.chars().next().is_some_and(|c| c != '-') && symbol.len() <= 20 && symbol.chars().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '&' || c == '-')
}

#[derive(Clone)]
pub struct VerdictJobs {
    /// Program and its arguments; the symbol is added last.
    command: Arc<Vec<String>>,
    state: Arc<Mutex<State>>,
}

impl VerdictJobs {
    pub fn new(command: Vec<String>) -> Self {
        VerdictJobs { command: Arc::new(command), state: Arc::new(Mutex::new(State::Idle)) }
    }

    pub fn standard(python: &str) -> Self {
        Self::new(vec![python.into(), "-m".into(), "athena.verdicts.cli".into(), "--symbol".into()])
    }

    pub fn start(&self, symbol: &str) -> Result<(), StartError> {
        if !symbol_ok(symbol) {
            return Err(StartError::BadSymbol);
        }
        {
            let mut s = self.state.lock().unwrap();
            if matches!(*s, State::Running(_)) {
                return Err(StartError::Busy);
            }
            *s = State::Running(symbol.to_string());
        }
        let (command, state, symbol) = (self.command.clone(), self.state.clone(), symbol.to_string());
        tokio::spawn(async move {
            let mut cmd = tokio::process::Command::new(&command[0]);
            cmd.args(&command[1..]).arg(&symbol).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::null()).kill_on_drop(true);
            let outcome = match { crate::process::background(cmd.as_std_mut()); cmd.spawn() } {
                Err(_) => State::Failed(symbol.clone(), "could not start the verdict command".into()),
                Ok(mut child) => {
                    let output = child.stdout.take().map(|out| tokio::spawn(tail(out)));
                    match tokio::time::timeout(LIMIT, child.wait()).await {
                        Err(_) => {
                            let _ = child.kill().await;
                            State::Failed(symbol.clone(), "took longer than five minutes and was stopped".into())
                        }
                        Ok(Ok(status)) if status.success() => State::Done(symbol.clone()),
                        Ok(Ok(status)) => {
                            let printed = match output {
                                Some(reader) => tokio::time::timeout(DRAIN, reader).await.ok().and_then(Result::ok).unwrap_or_default(),
                                None => Vec::new(),
                            };
                            State::Failed(symbol.clone(), failure_text(&printed, status.code().unwrap_or(-1)))
                        }
                        Ok(Err(_)) => State::Failed(symbol.clone(), "the verdict command could not be waited on".into()),
                    }
                }
            };
            *state.lock().unwrap() = outcome;
        });
        Ok(())
    }

    pub fn status(&self) -> Value {
        match &*self.state.lock().unwrap() {
            State::Idle => json!({"state": "idle"}),
            State::Running(s) => json!({"state": "running", "symbol": s}),
            State::Done(s) => json!({"state": "done", "symbol": s}),
            State::Failed(s, why) => json!({"state": "failed", "symbol": s, "message": why}),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    async fn finished(jobs: &VerdictJobs) -> Value {
        for _ in 0..100 {
            let s = jobs.status();
            if s["state"] != "running" {
                return s;
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        panic!("the job never finished");
    }

    #[test]
    fn symbols_are_checked() {
        assert!(symbol_ok("SBIN") && symbol_ok("M&M") && symbol_ok("BAJAJ-AUTO"));
        for bad in ["", "sbin", "A B", "A;B", "../x", &"X".repeat(21)] {
            assert!(!symbol_ok(bad), "{bad}");
        }
    }

    #[tokio::test]
    async fn a_good_command_ends_done_and_only_one_runs_at_a_time() {
        let jobs = VerdictJobs::new(vec!["cmd".into(), "/C".into(), "ping -n 2 127.0.0.1 >NUL & exit 0 &".into()]);
        assert_eq!(jobs.status()["state"], "idle");
        jobs.start("SBIN").unwrap();
        assert_eq!(jobs.status(), json!({"state": "running", "symbol": "SBIN"}));
        assert_eq!(jobs.start("TCS"), Err(StartError::Busy));
        assert_eq!(finished(&jobs).await, json!({"state": "done", "symbol": "SBIN"}));
        jobs.start("TCS").unwrap(); // free again
    }

    #[tokio::test]
    async fn a_failing_command_reports_a_fixed_message() {
        let jobs = VerdictJobs::new(vec!["cmd".into(), "/C".into(), "exit 3 &".into()]);
        jobs.start("SBIN").unwrap();
        let s = finished(&jobs).await;
        assert_eq!(s["state"], "failed");
        assert_eq!(s["message"], "the verdict command failed (exit code 3)");
    }

    #[test]
    fn a_failure_shows_only_the_reason_the_command_gave() {
        assert_eq!(failure_text(b"noise\n{\"failed\": \"prices are old\"}\n", 1), "prices are old");
        assert_eq!(failure_text(b"Traceback: secret\n", 3), "the verdict command failed (exit code 3)");
        assert_eq!(failure_text(format!("{{\"failed\": \"{}\"}}", "x".repeat(900)).as_bytes(), 1).len(), 300);
    }

    #[test]
    fn a_reason_is_read_from_output_that_is_not_utf8() {
        // redirected Python output is cp1252 on Windows (0xE9 is its e-acute); the reason line escapes what is not ASCII
        assert_eq!(failure_text(b"caf\xe9\r\n{\"failed\": \"the last close \\u20b90 is not usable\"}\r\n", 1), "the last close \u{20b9}0 is not usable");
    }

    #[tokio::test]
    async fn a_chatty_failing_command_still_gives_its_reason() {
        // far more output than a pipe holds, so a command nobody reads from would block and never finish
        let file = std::env::temp_dir().join(format!("athena-verdict-output-{}.txt", std::process::id()));
        std::fs::write(&file, format!("{}{{\"failed\": \"prices are old\"}}\n", "noise\n".repeat(100_000))).unwrap();
        let jobs = VerdictJobs::new(vec!["cmd".into(), "/C".into(), format!("type {} & exit 1 &", file.display())]);
        jobs.start("SBIN").unwrap();
        let s = finished(&jobs).await;
        std::fs::remove_file(&file).ok();
        assert_eq!(s["message"], "prices are old");
    }

    #[tokio::test]
    async fn a_missing_program_is_a_failure_not_a_panic() {
        let jobs = VerdictJobs::new(vec!["no-such-program-xyz".into()]);
        jobs.start("SBIN").unwrap();
        assert_eq!(finished(&jobs).await["message"], "could not start the verdict command");
    }

    #[tokio::test]
    async fn a_bad_symbol_never_starts() {
        let jobs = VerdictJobs::new(vec!["cmd".into()]);
        assert_eq!(jobs.start("a;b"), Err(StartError::BadSymbol));
        assert_eq!(jobs.status()["state"], "idle");
    }
}
