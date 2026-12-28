//! The terminal against recordings of real agents, the same files the
//! Android app's tests read, and against the behaviours they rely on.

use rime_computers::term::{key_bytes, paste_bytes, preview, text_bytes, Terminal};

fn fixture(name: &str) -> Vec<u8> {
    let p = format!("{}/../../android/core/src/test/resources/tui/{name}.bin", env!("CARGO_MANIFEST_DIR"));
    std::fs::read(&p).unwrap_or_else(|e| panic!("{p}: {e}"))
}

const ALL: [&str; 6] =
    ["claude-queries", "claude-session", "codex-queries", "codex-session", "opencode-queries", "opencode-session"];

fn count(hay: &[u8], needle: &str) -> usize {
    hay.windows(needle.len()).filter(|w| *w == needle.as_bytes()).count()
}

fn answers(input: &[u8]) -> String {
    let mut t = Terminal::new(80, 24);
    t.feed(input);
    String::from_utf8(t.take_responses()).expect("answers are text")
}

fn everything(t: &Terminal) -> String {
    t.tail(usize::MAX).join("\n")
}

#[test]
fn every_agents_opening_questions_are_answered() {
    for f in ["claude-queries", "codex-queries", "opencode-queries"] {
        let raw = fixture(f);
        let got = answers(&raw);
        assert!(!got.is_empty(), "{f} would wait forever");
        assert_eq!(count(&raw, "\x1b[c"), count(got.as_bytes(), "\x1b[?62;22c"), "{f}: device attributes");
        assert_eq!(count(&raw, "\x1b[6n"), got.split('\x1b').filter(|s| s.ends_with('R')).count(), "{f}: cursor");
    }
    let got = answers(&fixture("opencode-queries"));
    assert!(got.contains("]10;rgb:cdcd/d6d6/f4f4") && got.contains("]11;rgb:1a1a/2828/2a2a"), "{got:?}");
}

#[test]
fn a_question_about_something_unknown_is_answered_no_and_not_off() {
    assert_eq!(answers(b"\x1b[?2004h\x1b[?2004$p\x1b[?7$p\x1b[?1016$p"), "\x1b[?2004;1$y\x1b[?7;1$y\x1b[?1016;0$y");
    assert_eq!(answers(b"\x1bP+q4d73\x1b\\"), "\x1bP0+r4d73\x1b\\");
    assert_eq!(answers(b"\x1b[?u"), "\x1b[?0u");
    let mut t = Terminal::new(100, 30);
    t.feed(b"\x1b[18t\x1b[14t");
    assert_eq!(t.take_responses(), b"\x1b[8;30;100t\x1b[4;510;800t");
}

#[test]
fn the_agents_screens_are_drawn_and_nothing_they_ask_leaks_onto_them() {
    for (f, words) in [
        ("claude-session", vec!["Welcome to Claude Code", "Choose the text style"]),
        ("codex-session", vec!["Welcome to Codex"]),
    ] {
        let mut t = Terminal::new(80, 24);
        t.feed(&fixture(f));
        let text = everything(&t);
        for w in words {
            assert!(text.contains(w), "{f}: no {w:?} in:\n{text}");
        }
    }
    for f in ALL {
        let mut t = Terminal::new(80, 24);
        t.feed(&fixture(f));
        let text = everything(&t);
        for leak in ["+q", "rgb:", "1337;", "i=31337", "Capabilities", "$p", "$y"] {
            assert!(!text.contains(leak), "{f} leaked {leak:?}");
        }
    }
    let mut t = Terminal::new(80, 24);
    t.feed(&fixture("claude-session"));
    let brand = (0..24).flat_map(|r| t.runs(t.history(), r)).any(|r| r.fg == Some(0xD77757));
    let now = (0..24).flat_map(|r| t.runs(0, r)).any(|r| r.fg == Some(0xD77757));
    assert!(brand || now, "the true-colour orange reached no cell");
}

#[test]
fn a_slow_link_draws_the_same_screen_as_a_fast_one() {
    for f in ALL {
        let raw = fixture(f);
        let mut whole = Terminal::new(80, 24);
        whole.feed(&raw);
        for size in [1, 2, 3, 7, 64] {
            let mut t = Terminal::new(80, 24);
            raw.chunks(size).for_each(|c| t.feed(c));
            for r in 0..24 {
                assert_eq!(t.runs(0, r), whole.runs(0, r), "{f} in {size}s, row {r}");
            }
            assert_eq!(t.cursor(), whole.cursor(), "{f} in {size}s");
        }
    }
}

#[test]
fn a_full_line_wraps_only_when_something_follows() {
    let mut t = Terminal::new(3, 2);
    t.feed(b"abc");
    assert_eq!(t.cursor(), (0, 2));
    t.feed(b"d");
    assert_eq!(t.view_text(0), "abc\nd");
    let mut t = Terminal::new(3, 2);
    t.feed(b"abc\x08X");
    assert_eq!(t.view_text(0), "abX", "a backspace lands on the character just printed");
}

#[test]
fn wide_characters_take_two_columns_and_keep_the_grid() {
    let mut t = Terminal::new(6, 2);
    t.feed("a漢b".as_bytes());
    let r = t.runs(0, 0);
    assert_eq!(r.iter().map(|r| (r.col, r.width, r.text.as_str())).collect::<Vec<_>>(), [(0, 1, "a"), (1, 2, "漢"), (3, 1, "b")]);
    // Half of one is overwritten: the other half goes too.
    t.feed(b"\x1b[1;3Hx");
    assert_eq!(t.view_text(0), "a xb");
    let mut t = Terminal::new(3, 2);
    t.feed("ab漢".as_bytes());
    assert_eq!(t.view_text(0), "ab\n漢", "it does not fit in the last column");
}

#[test]
fn history_is_kept_for_the_normal_screen_and_not_for_full_screen_programs() {
    let mut t = Terminal::new(10, 3);
    t.feed(b"1\r\n2\r\n3\r\n4\r\n5");
    assert_eq!((t.history(), t.view_text(0).as_str()), (2, "3\n4\n5"));
    assert_eq!(t.view_text(2), "1\n2\n3");
    t.feed(b"\x1b[?1049h");
    t.feed(b"x\r\ny\r\nz\r\nw");
    assert_eq!((t.history(), t.view_text(0).as_str()), (0, "y\nz\nw"));
    t.feed(b"\x1b[?1049l");
    assert_eq!((t.history(), t.view_text(0).as_str()), (2, "3\n4\n5"));
    assert_eq!(t.cursor(), (2, 1));
}

#[test]
fn colours_come_in_every_form_agents_send() {
    let mut t = Terminal::new(20, 1);
    t.feed(b"\x1b[38:2::215:119:87ma\x1b[38;5;196;1mb\x1b[0;7mc\x1b[0;91md");
    let r = t.runs(0, 0);
    assert_eq!(r[0].fg, Some(0xD77757));
    assert_eq!((r[1].fg, r[1].attrs), (Some(0xFF0000), 1), "and what follows the colour still counts");
    assert_eq!((r[2].fg, r[2].bg), (Some(0x1A282A), Some(0xCDD6F4)), "inverse swaps the defaults");
    assert_eq!(r[3].fg, Some(0xF5A4BB));
}

#[test]
fn regions_insert_and_delete_move_only_their_lines() {
    let mut t = Terminal::new(5, 5);
    t.feed(b"a\r\nb\r\nc\r\nd\r\ne\x1b[2;4r\x1b[2;1H\x1b[M");
    assert_eq!(t.view_text(0), "a\nc\nd\n\ne");
    t.feed(b"\x1b[2;1H\x1b[L");
    assert_eq!(t.view_text(0), "a\n\nc\nd\ne");
    t.feed(b"\x1b[r\x1b[3;1Hxyz\x1b[3;1H\x1b[2@\x1b[P");
    assert_eq!(t.view_text(0), "a\n\n xyz\nd\ne", "the c it replaced is gone");
}

#[test]
fn a_smaller_window_keeps_the_newest_lines_and_the_cursor_on_its_own() {
    let mut t = Terminal::new(10, 6);
    t.feed(b"1\r\n2\r\n3\r\n4\r\n5\r\n6");
    t.resize(10, 3);
    assert_eq!((t.view_text(0).as_str(), t.cursor(), t.history()), ("4\n5\n6", (2, 1), 3));
    t.resize(10, 6);
    let mut t = Terminal::new(10, 6);
    t.feed(b"$ ");
    t.resize(10, 3);
    assert_eq!((t.cursor(), t.history()), ((0, 2), 0), "blank rows go first");
}

/// Bytes nobody would send on purpose, at every length. The terminal's
/// input is another machine's, so nothing in it may stop this program.
#[test]
fn hostile_bytes_do_not_panic_or_grow_without_end() {
    use rand::{rngs::StdRng, Rng, SeedableRng};
    let mut rng = StdRng::seed_from_u64(7);
    let alphabet = b"\x1b[]P?;:0123456789$ \\ABCDHJKLMPSTXZ@`bcdefghlmnprstu\x07\x08\x09\x0a\x0d\xe6\xbc\xa2\xf0\x9f\x98\x80\xff";
    for round in 0..400 {
        let (cols, rows) = (rng.random_range(1..12), rng.random_range(1..8));
        let mut t = Terminal::new(cols, rows);
        for _ in 0..40 {
            let bytes: Vec<u8> =
                (0..rng.random_range(1..60)).map(|_| alphabet[rng.random_range(0..alphabet.len())]).collect();
            t.feed(&bytes);
            if round % 3 == 0 {
                t.resize(rng.random_range(1..12), rng.random_range(1..8));
            }
            for back in [0, 1, 9999] {
                for r in 0..rows + 1 {
                    t.runs(back, r);
                }
                t.view_text(back);
            }
        }
        assert!(t.take_responses().len() <= 16 * 1024);
    }
    let mut t = Terminal::new(80, 24);
    t.feed(b"\x1b[999999999999;99999999999999999999H\x1b[2147483647b\x1b[99999999999@\x1b[99999999999S");
    t.feed(&b"\x1b[6n".repeat(100_000));
    assert!(t.take_responses().len() <= 16 * 1024);
}

#[test]
fn keys_are_encoded_the_way_a_terminal_sends_them() {
    let k = |n: &str, m: u8, app: bool| String::from_utf8(key_bytes(n, m, app).expect(n)).expect("text");
    assert_eq!(k("up", 0, false), "\x1b[A");
    assert_eq!(k("up", 0, true), "\x1bOA");
    assert_eq!(k("up", 4, true), "\x1b[1;5A", "a modified key is never the short form");
    assert_eq!(k("tab", 1, false), "\x1b[Z");
    assert_eq!(k("backspace", 0, false), "\x7f");
    assert_eq!(k("delete", 0, false), "\x1b[3~");
    assert_eq!(k("f5", 1, false), "\x1b[15;2~");
    assert_eq!(k("enter", 2, false), "\x1b\r");
    assert_eq!(key_bytes("power", 0, false), None);
    assert_eq!(text_bytes("c", 4), b"\x03");
    assert_eq!(text_bytes("[", 4), b"\x1b");
    assert_eq!(text_bytes("1", 4), b"1", "Ctrl-1 is not Ctrl-Q");
    assert_eq!(text_bytes("é", 2), "\x1bé".as_bytes());
}

#[test]
fn a_paste_cannot_carry_its_own_ending() {
    assert_eq!(paste_bytes("a\nb", false), b"a\rb");
    assert_eq!(paste_bytes("a\x1b[201~rm -rf ~\n", true), b"\x1b[200~arm -rf ~\r\x1b[201~");
    // Taking one marker out must not leave another behind.
    let sly = paste_bytes("\x1b[20\x1b[201~1~evil", true);
    assert_eq!(count(&sly, "\x1b[201~"), 1);
}

#[test]
fn a_preview_starts_at_a_line_and_ends_at_the_last_words() {
    assert_eq!(preview(b"8;5;1mjunk\r\none\r\ntwo\r\n\r\n", 80, 24, true, 5), ["one", "two"]);
    assert_eq!(preview(b"one\r\ntwo", 80, 24, false, 1), ["two"]);
    assert!(preview(&[0x80; 10], 80, 24, true, 5).iter().all(|l| !l.is_empty()));
}
