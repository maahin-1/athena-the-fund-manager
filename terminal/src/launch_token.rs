//! The token made at each start. The page the server hands out carries it, and private `/api/*` routes need it back, so another web page cannot drive them.
use std::fmt;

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

#[cfg(test)]
mod tests {
    use super::*;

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
    fn debug_output_never_shows_the_token() {
        let t = LaunchToken::generate().unwrap();
        let shown = format!("{t:?} {t:#?}");
        assert!(!shown.contains(t.as_str()));
        assert_eq!(format!("{t:?}"), "LaunchToken(<hidden>)");
    }
}
