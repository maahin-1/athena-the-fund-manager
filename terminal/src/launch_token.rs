//! The secrets of a run. The launch token is made at each start: the page the server hands out carries it, and private `/api/*` routes need it back, so another web page cannot drive them.
//! The open key is in the launch link: only a browser that opened that link is given the page, so another program on this computer cannot fetch the token. The link the server opens itself
//! carries a single-use code in the key's place.
use std::ffi::OsString;
use std::fmt;
use std::sync::{Mutex, MutexGuard, PoisonError};

/// The request header the page sends the token in.
pub const TOKEN_HEADER: &str = "x-athena-token";
/// The name of the `<meta>` tag the served page carries the token in.
pub const TOKEN_META: &str = "athena-token";

/// 32 bytes from the operating system's random source, as 64 lowercase hex characters. It has no `Display`, and its `Debug` hides it, so it cannot end up in a log by accident.
pub struct LaunchToken(String);

impl fmt::Debug for LaunchToken {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("LaunchToken(<hidden>)")
    }
}

impl LaunchToken {
    pub fn generate() -> Result<LaunchToken, &'static str> {
        let mut bytes = [0u8; 32];
        getrandom::getrandom(&mut bytes).map_err(|_| "no random source")?;
        Ok(LaunchToken(bytes.iter().map(|b| format!("{b:02x}")).collect()))
    }

    #[cfg(test)]
    pub fn fixed(value: &str) -> LaunchToken {
        LaunchToken(value.to_string())
    }

    /// True only for the exact token; the time taken does not depend on where a wrong value of the right length first differs.
    pub fn matches(&self, presented: Option<&str>) -> bool {
        let Some(p) = presented else { return false };
        if p.is_empty() || p.len() != self.0.len() {
            return false;
        }
        std::hint::black_box(p.bytes().zip(self.0.bytes()).fold(0u8, |d, (a, b)| d | (a ^ b))) == 0
    }

    /// The token itself, for the one place that hands it out: the served page.
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// The environment variable the launcher hands the open key in.
pub const OPEN_KEY_VAR: &str = "ATHENA_OPEN_KEY";

/// Reads the handed-in key and removes it from this process's environment, so that no helper, job or coding agent started later inherits it. Call it before any thread is started.
pub fn take_open_key_var() -> Option<OsString> {
    let given = std::env::var_os(OPEN_KEY_VAR);
    std::env::remove_var(OPEN_KEY_VAR);
    given
}

/// The key the launch link carries, which lets a browser be given the page: the one handed in (64 hex characters), or a new one when there is none. The flag is true for a new one,
/// which the caller must then print, as nobody else knows it. A handed-in value of another shape is an error that does not repeat it: a new key would be printed where the starter
/// expects none (its log).
pub fn open_key(given: Option<OsString>) -> Result<(LaunchToken, bool), &'static str> {
    let Some(value) = given.filter(|v| !v.is_empty()) else { return LaunchToken::generate().map(|key| (key, true)) };
    match value.into_string() {
        Ok(v) if v.len() == 64 && v.bytes().all(|c| c.is_ascii_hexdigit()) => Ok((LaunchToken(v), false)),
        _ => Err("ATHENA_OPEN_KEY must be 64 hexadecimal characters (or unset)"),
    }
}

/// The launch link: the one address that gives a browser the page.
pub fn launch_link(port: u16, key: &LaunchToken) -> String {
    format!("http://127.0.0.1:{port}/?k={}", key.as_str())
}

/// What the start says about opening the page. The key is in it only when this run made it: a handed-in one stays out of whatever file the output goes to.
pub fn open_line(port: u16, key: &LaunchToken, generated: bool) -> String {
    if generated {
        format!("open it with this link (it works while this run lasts): {}", launch_link(port, key))
    } else {
        "open it with the launcher's link".to_string()
    }
}

/// The single-use code in the link the server opens itself (`--open`), in place of the open key: that link goes on the opener's command line, and often stays on the browser's, where any
/// program running as the same user can read it.
#[derive(Default)]
pub struct OpenCode(Mutex<Option<LaunchToken>>);

impl OpenCode {
    /// Makes a new code, holds it (in place of any before) and gives the launch link that carries it.
    pub fn issue(&self, port: u16) -> Result<String, &'static str> {
        let code = LaunchToken::generate()?;
        let link = launch_link(port, &code);
        *self.held() = Some(code);
        Ok(link)
    }

    /// True once, for the code that is held, which is then gone. Any other value is false and changes nothing.
    pub fn spend(&self, presented: &str) -> bool {
        let mut held = self.held();
        let right = held.as_ref().is_some_and(|code| code.matches(Some(presented)));
        if right {
            *held = None;
        }
        right
    }

    fn held(&self) -> MutexGuard<'_, Option<LaunchToken>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner) // the value inside is whole whatever happened to a holder of the lock
    }

    #[cfg(test)]
    pub fn is_held(&self) -> bool {
        self.0.lock().is_ok_and(|held| held.is_some())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_openers_code_is_spent_once_and_only_by_its_own_value() {
        let code = OpenCode::default();
        assert!(!code.spend("") && !code.spend(&"0".repeat(64)), "nothing is held before one is issued");
        let link = code.issue(8700).unwrap();
        let value = link.strip_prefix("http://127.0.0.1:8700/?k=").expect("a launch link").to_string();
        assert!(value.len() == 64 && value.bytes().all(|c| c.is_ascii_hexdigit()), "{value}");
        for wrong in ["", &"0".repeat(64), &value[..63], &format!("{value}0")] {
            assert!(!code.spend(wrong), "{wrong:?}");
        }
        assert!(code.spend(&value), "a wrong value did not use it up");
        assert!(!code.spend(&value), "once");
        assert!(!code.is_held());
    }

    #[test]
    fn each_issued_code_is_new() {
        let code = OpenCode::default();
        assert_ne!(code.issue(8700).unwrap(), code.issue(8700).unwrap());
    }

    #[test]
    fn a_token_is_64_hex_characters_and_two_launches_differ() {
        let (a, b) = (LaunchToken::generate().unwrap(), LaunchToken::generate().unwrap());
        for t in [&a, &b] {
            assert_eq!(t.as_str().len(), 64);
            assert!(t.as_str().bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)));
        }
        assert_ne!(a.as_str(), b.as_str());
    }

    #[test]
    fn matches_only_the_exact_token() {
        let t = LaunchToken::fixed("abc123def456");
        assert!(t.matches(Some("abc123def456")));
        for wrong in [None, Some(""), Some("abc123def45"), Some("abc123def456x"), Some("ABC123DEF456"), Some("abc123def457"), Some("bbc123def456")] {
            assert!(!t.matches(wrong), "{wrong:?}");
        }
        assert!(!LaunchToken::fixed("").matches(Some("")), "an empty token matches nothing");
    }

    #[test]
    fn a_key_the_starter_hands_in_is_used_as_it_is() {
        let given = "0123456789abcdef".repeat(4);
        for _restart in 0..2 {
            let (key, generated) = open_key(Some(given.clone().into())).unwrap();
            assert!(!generated);
            assert!(key.matches(Some(&given)), "a restart that hands in the same key keeps the same cookie");
        }
    }

    #[test]
    fn with_no_key_handed_in_a_new_one_is_made_each_time() {
        for absent in [None, Some(std::ffi::OsString::new())] {
            let ((a, made_a), (b, made_b)) = (open_key(absent.clone()).unwrap(), open_key(absent).unwrap());
            assert!(made_a && made_b);
            assert_eq!(a.as_str().len(), 64);
            assert_ne!(a.as_str(), b.as_str());
        }
    }

    #[test]
    fn a_key_that_is_not_64_hex_characters_is_refused_without_being_repeated() {
        for bad in ["short".to_string(), "a".repeat(63), "a".repeat(65), "g".repeat(64), format!(" {}", "a".repeat(63)), format!("{};x", "a".repeat(62))] {
            let said = open_key(Some(bad.clone().into())).unwrap_err();
            assert!(said.contains(OPEN_KEY_VAR) && !said.contains(&bad), "{said}");
        }
    }

    #[test]
    fn the_key_is_printed_only_when_the_terminal_made_it_itself() {
        let key = LaunchToken::fixed(&"ab".repeat(32));
        assert!(open_line(8700, &key, true).contains(&format!("http://127.0.0.1:8700/?k={}", key.as_str())));
        let given = open_line(8700, &key, false);
        assert!(!given.contains(key.as_str()) && given.contains("launcher"), "{given}");
    }

    #[test]
    fn taking_the_handed_in_key_removes_it_from_the_environment() {
        std::env::set_var(OPEN_KEY_VAR, "cd".repeat(32));
        assert_eq!(take_open_key_var(), Some("cd".repeat(32).into()));
        assert_eq!(std::env::var_os(OPEN_KEY_VAR), None, "no helper, job or coding agent may inherit it");
    }

    #[test]
    fn debug_output_never_shows_the_token() {
        let t = LaunchToken::generate().unwrap();
        let shown = format!("{t:?} {t:#?}");
        assert!(!shown.contains(t.as_str()));
        assert_eq!(format!("{t:?}"), "LaunchToken(<hidden>)");
    }
}
