//! The background data jobs. The terminal starts one Python supervisor (`athena.ops.supervisor`) when it starts; that supervisor runs the data jobs when they are due, one at a time, and ends when
//! this process does (it is given our pid). Nothing is registered with the operating system unless a person asks for it (`athena jobs schedule on`, which runs the same supervisor once from the system's scheduler). `/api/jobs` shows what the supervisor and the jobs have written to their status files.

use std::path::Path;
use std::process::{Command, Stdio};

use serde_json::{json, Value};

/// Start the supervisor. A second one (the terminal restarted while the old one was still ending) waits for the first to go and then takes over, or gives up: either way this never blocks.
pub fn spawn_supervisor(python: &str) -> std::io::Result<std::process::Child> {
    let mut cmd = Command::new(python);
    cmd.args(["-m", "athena.ops.supervisor", "--parent-pid", &std::process::id().to_string()]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd.spawn()
}

/// The data jobs, in the order of the supervisor's `TASKS`; a test in the Python suite compares this list with `athena.ops.switches.JOB_NAMES`. A job name from outside is never used unless it is on this list.
pub const JOB_NAMES: [&str; 14] = [
    "prices", "derivs", "events", "evidence", "evidence_nse", "ipo", "evidence_claims", "index_members", "fundamentals_ingest", "holdings", "documents", "annual_reports",
    "valuation_snapshot", "checks",
];

/// Whether `name` is a job: an exact match against the list, so nothing else (a path, a different case, a longer text) is ever passed on.
pub fn job_ok(name: &str) -> bool {
    JOB_NAMES.contains(&name)
}

/// The helper's `name=value` words for a change to one job, or why the body is refused: a JSON object with `enabled` (true or false) and/or `every_hours` (a number from 0.25 to 744) and nothing else.
/// Numbers are written without an exponent. The caller has checked `job_ok`.
pub fn jobs_set_args(name: &str, body: &[u8]) -> Result<Vec<String>, &'static str> {
    const SHAPE: &str = "the body must be JSON with enabled (true or false) and/or every_hours (a number of hours from 0.25 to 744), and nothing else";
    let Ok(Value::Object(map)) = serde_json::from_slice::<Value>(body) else { return Err(SHAPE) };
    if map.is_empty() || map.keys().any(|k| k != "enabled" && k != "every_hours") {
        return Err(SHAPE);
    }
    let mut args = vec![format!("name={name}")];
    if let Some(enabled) = map.get("enabled") {
        args.push(format!("enabled={}", enabled.as_bool().ok_or("enabled must be true or false")?));
    }
    if let Some(hours) = map.get("every_hours") {
        let hours = hours.as_f64().filter(|h| h.is_finite() && (0.25..=744.0).contains(h)).ok_or("every_hours must be a number from 0.25 to 744")?;
        args.push(format!("every_hours={hours}"));
    }
    Ok(args)
}

fn read_json(path: &Path) -> Option<Value> {
    serde_json::from_str(&std::fs::read_to_string(path).ok()?).ok()
}

/// What the supervisor knows (`supervisor.json`) and every job's status file, as one value.
pub fn read_jobs(supervisor: &Path, status_dir: &Path) -> Value {
    let mut jobs: Vec<Value> = Vec::new();
    if let Ok(entries) = std::fs::read_dir(status_dir) {
        let mut paths: Vec<_> = entries.flatten().map(|e| e.path()).filter(|p| p.extension().map(|x| x == "json").unwrap_or(false)).collect();
        paths.sort();
        jobs.extend(paths.iter().filter_map(|p| read_json(p)));
    }
    json!({"supervisor": read_json(supervisor).unwrap_or(Value::Null), "jobs": jobs})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn job_names_are_fixed_and_job_ok_refuses_anything_else() {
        assert_eq!(JOB_NAMES.len(), 14);
        assert!(job_ok("prices") && job_ok("checks") && job_ok("annual_reports"));
        for bad in ["", "PRICES", "Prices", "../x", "prices/run", "prices ", " prices", "prices\n", "prices;ls", &"x".repeat(300)] {
            assert!(!job_ok(bad), "{bad:?}");
        }
        let mut seen = std::collections::BTreeSet::new();
        assert!(JOB_NAMES.iter().all(|n| seen.insert(*n)), "no name twice");
    }

    #[test]
    fn set_args_take_enabled_and_every_hours_and_refuse_anything_else() {
        for bad in ["{}", r#"{"enabled":"no"}"#, r#"{"enabled":1}"#, r#"{"every_hours":0.1}"#, r#"{"every_hours":1e9}"#, r#"{"every_hours":"6"}"#, r#"{"every_hours":null}"#, r#"{"every_hours":745}"#,
            r#"{"enabled":true,"x":1}"#, "not json", "[]", "5", r#""enabled""#, ""] {
            assert!(jobs_set_args("prices", bad.as_bytes()).is_err(), "{bad}");
        }
        assert_eq!(jobs_set_args("prices", br#"{"enabled":false}"#).unwrap(), ["name=prices", "enabled=false"]);
        assert_eq!(jobs_set_args("derivs", br#"{"every_hours":24}"#).unwrap(), ["name=derivs", "every_hours=24"]);
        assert_eq!(jobs_set_args("derivs", br#"{"every_hours":0.25,"enabled":true}"#).unwrap(), ["name=derivs", "enabled=true", "every_hours=0.25"]);
        assert_eq!(jobs_set_args("ipo", br#"{"every_hours":744.0}"#).unwrap(), ["name=ipo", "every_hours=744"]);
        assert_eq!(jobs_set_args("ipo", br#"{"every_hours":1.5e1}"#).unwrap(), ["name=ipo", "every_hours=15"], "no exponent on the wire");
    }

    #[test]
    fn reads_the_supervisor_and_every_status_file_and_survives_missing_or_damaged_ones() {
        let dir = std::env::temp_dir().join(format!("athena-jobs-{}", std::process::id()));
        let status = dir.join("status");
        std::fs::create_dir_all(&status).unwrap();
        std::fs::write(dir.join("supervisor.json"), r#"{"running":"prices"}"#).unwrap();
        std::fs::write(status.join("a.json"), r#"{"name":"a","state":"running"}"#).unwrap();
        std::fs::write(status.join("b.json"), "{damaged").unwrap();
        std::fs::write(status.join("notes.txt"), "ignored").unwrap();
        let v = read_jobs(&dir.join("supervisor.json"), &status);
        assert_eq!(v["supervisor"]["running"], "prices");
        assert_eq!(v["jobs"].as_array().unwrap().len(), 1);
        assert_eq!(v["jobs"][0]["name"], "a");
        let none = read_jobs(&dir.join("absent.json"), &dir.join("absent"));
        assert!(none["supervisor"].is_null() && none["jobs"].as_array().unwrap().is_empty());
        std::fs::remove_dir_all(&dir).ok();
    }
}
