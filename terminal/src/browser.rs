//! Opening a launch link in the default browser (`--open`). The server does it itself, and only once it holds the port: a link opened before that would be sent to whatever program already had
//! the port. The link carries a single-use code, not the open key (see `OpenCode`).
use std::io;
use std::process::{Command, Stdio};

use crate::launch_token::OpenCode;

/// The program that opens `url` on `os` (as `std::env::consts::OS` names it). No shell is involved. What the program says is thrown away: a complaint of it could repeat the link, and so the
/// key, into a log.
pub fn opener(os: &str, url: &str) -> Command {
    let mut command = match os {
        "windows" => {
            let mut rundll = Command::new("rundll32");
            rundll.arg("url.dll,FileProtocolHandler");
            rundll
        }
        "macos" => Command::new("open"),
        _ => Command::new("xdg-open"),
    };
    command.arg(url).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    command
}

/// When `asked`, issues the single-use code into `code` (which the server reads) and opens the link that carries it through `start`. The open key is not handed to this function, so the
/// opener cannot be given it. The answer is the line to print when the browser was not opened; it carries no link and no code.
pub fn open_if_asked(asked: bool, port: u16, code: &OpenCode, start: impl FnOnce(Command) -> io::Result<()>) -> Option<&'static str> {
    if !asked {
        return None;
    }
    let Ok(link) = code.issue(port) else { return Some("could not make a code for the browser; the terminal is running") };
    start(opener(std::env::consts::OS, &link)).err().map(|_| "could not open the default browser; the terminal is running")
}

/// Starts the opener and leaves it to itself; a thread waits for it, so that it does not stay behind as a finished process.
pub fn start(mut command: Command) -> io::Result<()> {
    let mut child = command.spawn()?;
    std::thread::spawn(move || child.wait());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const URL: &str = "http://127.0.0.1:8700/?k=abababababababababababababababababababababababababababababababab";

    fn line(command: &Command) -> Vec<String> {
        std::iter::once(command.get_program()).chain(command.get_args()).map(|a| a.to_string_lossy().into_owned()).collect()
    }

    #[test]
    fn the_opener_is_given_exactly_the_link_and_no_shell() {
        assert_eq!(line(&opener("windows", URL)), ["rundll32", "url.dll,FileProtocolHandler", URL]);
        assert_eq!(line(&opener("macos", URL)), ["open", URL]);
        assert_eq!(line(&opener("linux", URL)), ["xdg-open", URL]);
        assert_eq!(line(&opener("freebsd", URL)), ["xdg-open", URL]);
    }

    #[test]
    fn asked_to_open_it_starts_this_systems_opener_with_a_link_that_carries_the_held_code() {
        let code = OpenCode::default();
        let mut started = Vec::new();
        let problem = open_if_asked(true, 8700, &code, |command| {
            started.push(line(&command));
            Ok(())
        });
        assert_eq!(problem, None);
        let link = started.first().and_then(|command| command.last()).expect("an opener was started").clone();
        assert_eq!(started, [line(&opener(std::env::consts::OS, &link))]);
        let value = link.strip_prefix("http://127.0.0.1:8700/?k=").expect("a launch link");
        assert!(code.spend(value), "the server takes the code the opener was given");
    }

    #[test]
    fn not_asked_it_starts_nothing_and_holds_no_code() {
        let code = OpenCode::default();
        let problem = open_if_asked(false, 8700, &code, |_| panic!("nothing is opened without --open"));
        assert_eq!(problem, None);
        assert!(!code.is_held());
    }

    #[test]
    fn an_opener_that_cannot_be_started_is_said_without_the_link_or_the_code() {
        let code = OpenCode::default();
        let said = open_if_asked(true, 8700, &code, |_| Err(io::Error::new(io::ErrorKind::NotFound, URL))).expect("a line to print");
        assert!(said.contains("browser") && !said.contains("?k=") && !said.contains("http"), "{said}");
    }
}
