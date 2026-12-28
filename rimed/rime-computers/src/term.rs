//! The terminal: a state machine over the bytes an agent draws with.
//!
//! The same machine as the Android app's `core/term/Terminal.kt`, checked
//! against the same recordings of real agents. It answers the questions a TUI
//! opens with (cursor position, colours, modes), because some draw nothing
//! until they are answered: opencode sends 284 bytes of questions and waits.
//!
//! What it leaves out on purpose:
//! * no reflow on resize: the far end is told the new size and repaints;
//! * a clipboard write from the far end (`OSC 52`) is ignored, so printing
//!   bytes on a computer cannot put text on the phone's clipboard.

use std::collections::VecDeque;

use unicode_width::UnicodeWidthChar;

/// The second cell of a character two columns wide.
const TAIL: char = '\0';
const SCROLLBACK: usize = 4000;
const MAX_STRING: usize = 4096;
const MAX_TITLE: usize = 256;
/// The most a CSI may repeat or count to: larger numbers are the far end's
/// mistake or its malice, and no screen here is this big.
const MAX_PARAM: i32 = 65_535;
const MAX_PARAMS: usize = 32;
/// What one feed may leave to be written back. A far end that prints
/// questions in a loop is not allowed to grow the phone's memory.
const MAX_RESPONSES: usize = 16 * 1024;

pub const MAX_COLS: usize = 500;
pub const MAX_ROWS: usize = 300;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Colour {
    #[default]
    Default,
    Index(u8),
    Rgb(u8, u8, u8),
}

/// The sixteen named colours, the Android app's palette.
const ANSI: [u32; 16] = [
    0x45475A, 0xF38BA8, 0xA6E3A1, 0xF9E2AF, 0x89B4FA, 0xF5C2E7, 0x94E2D5, 0xBAC2DE, 0x585B70, 0xF5A4BB, 0xB9E9B5,
    0xFAE8C0, 0xA2C4FB, 0xF7CFEC, 0xABE8DE, 0xCDD6F4,
];
const FG: u32 = 0xCDD6F4;
const BG: u32 = 0x1A282A;

fn cube(i: u8) -> Option<u32> {
    const C: [u32; 6] = [0, 95, 135, 175, 215, 255];
    match i {
        0..=15 => None,
        16..=231 => {
            let i = (i - 16) as usize;
            Some((C[i / 36] << 16) | (C[(i / 6) % 6] << 8) | C[i % 6])
        }
        _ => {
            let v = 8 + (i as u32 - 232) * 10;
            Some((v << 16) | (v << 8) | v)
        }
    }
}

impl Colour {
    /// The colour to draw, or `None` for the renderer's own default.
    fn resolve(self, bold: bool) -> Option<u32> {
        match self {
            Colour::Default => None,
            Colour::Rgb(r, g, b) => Some(((r as u32) << 16) | ((g as u32) << 8) | b as u32),
            Colour::Index(i) => {
                let i = if bold && i < 8 { i + 8 } else { i };
                cube(i).or_else(|| ANSI.get(i as usize).copied())
            }
        }
    }
}

pub const BOLD: u8 = 1;
const DIM: u8 = 2;
pub const ITALIC: u8 = 4;
pub const UNDERLINE: u8 = 8;
const BLINK: u8 = 16;
const INVERSE: u8 = 32;
const HIDDEN: u8 = 64;
pub const STRIKE: u8 = 128;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Cell {
    ch: char,
    fg: Colour,
    bg: Colour,
    attrs: u8,
}

impl Cell {
    fn blank(bg: Colour) -> Cell {
        Cell { ch: ' ', fg: Colour::Default, bg, attrs: 0 }
    }
}

type Line = Vec<Cell>;

fn line_text(l: &Line) -> String {
    l.iter().filter(|c| c.ch != TAIL).map(|c| c.ch).collect()
}

/// A stretch of one row drawn alike: where it starts, how many columns it
/// covers, its text, and how it is drawn. `fg`/`bg` are `None` for the
/// renderer's own colours.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Run {
    pub col: usize,
    pub width: usize,
    pub text: String,
    pub fg: Option<u32>,
    pub bg: Option<u32>,
    pub attrs: u8,
}

struct Screen {
    grid: Vec<Line>,
    history: VecDeque<Line>,
    keep: usize,
}

impl Screen {
    fn new(cols: usize, rows: usize, keep: usize) -> Screen {
        Screen {
            grid: vec![vec![Cell::blank(Colour::Default); cols]; rows],
            history: VecDeque::new(),
            keep,
        }
    }

    fn remember(&mut self, l: Line) {
        if self.keep == 0 {
            return;
        }
        self.history.push_back(l);
        while self.history.len() > self.keep {
            self.history.pop_front();
        }
    }

    fn scroll_up(&mut self, top: usize, bottom: usize, n: usize, bg: Colour, keep: bool) {
        let cols = self.grid[0].len();
        for _ in 0..n.min(bottom + 1 - top) {
            let gone = self.grid.remove(top);
            if keep {
                self.remember(gone);
            }
            self.grid.insert(bottom, vec![Cell::blank(bg); cols]);
        }
    }

    fn scroll_down(&mut self, top: usize, bottom: usize, n: usize, bg: Colour) {
        let cols = self.grid[0].len();
        for _ in 0..n.min(bottom + 1 - top) {
            self.grid.remove(bottom);
            self.grid.insert(top, vec![Cell::blank(bg); cols]);
        }
    }

    fn clear(&mut self, bg: Colour) {
        for l in &mut self.grid {
            l.fill(Cell::blank(bg));
        }
    }

    /// How far the cursor's row moved up because lines went to the history.
    fn resize(&mut self, cols: usize, rows: usize, bg: Colour, cursor: usize) -> usize {
        for l in self.grid.iter_mut().chain(self.history.iter_mut()) {
            l.resize(cols, Cell::blank(bg));
        }
        // Blank rows under the cursor go first, then the oldest rows are
        // kept as history, so nothing written is lost.
        while self.grid.len() > rows
            && self.grid.len() - 1 > cursor
            && self.grid.last().is_some_and(|l| line_text(l).trim().is_empty())
        {
            self.grid.pop();
        }
        let mut pushed = 0;
        while self.grid.len() > rows {
            let l = self.grid.remove(0);
            self.remember(l);
            pushed += 1;
        }
        while self.grid.len() < rows {
            self.grid.push(vec![Cell::blank(bg); cols]);
        }
        pushed
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum St {
    Ground,
    Esc,
    EscInt,
    Csi,
    CsiInt,
    CsiIgnore,
    Osc,
    Dcs,
    DcsPass,
    Str,
}

pub struct Terminal {
    normal: Screen,
    alternate: Screen,
    on_alternate: bool,
    cols: usize,
    rows: usize,
    row: usize,
    col: usize,
    /// The cursor is past the right edge and the next character wraps.
    wrap_due: bool,
    saved: (usize, usize, Colour, Colour, u8),
    fg: Colour,
    bg: Colour,
    attrs: u8,
    top: usize,
    bottom: usize,
    pub cursor_visible: bool,
    /// DECCKM: the arrow keys must then be sent as `ESC O A`.
    pub application_cursor: bool,
    pub bracketed_paste: bool,
    pub mouse: bool,
    auto_wrap: bool,
    origin: bool,
    insert: bool,
    pub title: String,
    bell: bool,
    tabs: Vec<bool>,
    state: St,
    params: Vec<Vec<i32>>,
    group: Vec<i32>,
    digits: i32,
    private: u8,
    intermediate: u8,
    string: Vec<u8>,
    string_kind: u8,
    esc_in_string: bool,
    utf8_left: u8,
    utf8_acc: u32,
    last: Option<char>,
    responses: Vec<u8>,
}

fn tab_stops(cols: usize) -> Vec<bool> {
    (0..cols).map(|i| i % 8 == 0).collect()
}

impl Terminal {
    pub fn new(cols: usize, rows: usize) -> Terminal {
        Self::with_history(cols, rows, SCROLLBACK)
    }

    pub fn with_history(cols: usize, rows: usize, keep: usize) -> Terminal {
        let (cols, rows) = (cols.clamp(1, MAX_COLS), rows.clamp(1, MAX_ROWS));
        Terminal {
            normal: Screen::new(cols, rows, keep),
            // A full-screen program's redraws are not a transcript.
            alternate: Screen::new(cols, rows, 0),
            on_alternate: false,
            cols,
            rows,
            row: 0,
            col: 0,
            wrap_due: false,
            saved: (0, 0, Colour::Default, Colour::Default, 0),
            fg: Colour::Default,
            bg: Colour::Default,
            attrs: 0,
            top: 0,
            bottom: rows - 1,
            cursor_visible: true,
            application_cursor: false,
            bracketed_paste: false,
            mouse: false,
            auto_wrap: true,
            origin: false,
            insert: false,
            title: String::new(),
            bell: false,
            tabs: tab_stops(cols),
            state: St::Ground,
            params: Vec::new(),
            group: Vec::new(),
            digits: -1,
            private: 0,
            intermediate: 0,
            string: Vec::new(),
            string_kind: 0,
            esc_in_string: false,
            utf8_left: 0,
            utf8_acc: 0,
            last: None,
            responses: Vec::new(),
        }
    }

    pub fn size(&self) -> (usize, usize) {
        (self.cols, self.rows)
    }

    pub fn cursor(&self) -> (usize, usize) {
        (self.row, self.col)
    }

    pub fn on_alternate(&self) -> bool {
        self.on_alternate
    }

    fn screen(&self) -> &Screen {
        if self.on_alternate {
            &self.alternate
        } else {
            &self.normal
        }
    }

    fn screen_mut(&mut self) -> &mut Screen {
        if self.on_alternate {
            &mut self.alternate
        } else {
            &mut self.normal
        }
    }

    pub fn history(&self) -> usize {
        self.screen().history.len()
    }

    /// Row `row` of the view that starts `back` lines above the newest one.
    fn view_line(&self, back: usize, row: usize) -> Option<&Line> {
        let s = self.screen();
        let at = s.history.len().saturating_sub(back) + row;
        if at < s.history.len() {
            s.history.get(at)
        } else {
            s.grid.get(at - s.history.len())
        }
    }

    /// What to draw on row `row` of that view, blanks at the end left out.
    pub fn runs(&self, back: usize, row: usize) -> Vec<Run> {
        let Some(line) = self.view_line(back, row) else { return Vec::new() };
        let mut out: Vec<Run> = Vec::new();
        for (col, c) in line.iter().enumerate() {
            if c.ch == TAIL {
                if let Some(r) = out.last_mut() {
                    r.width += 1;
                }
                continue;
            }
            let bold = c.attrs & BOLD != 0;
            let mut fg = c.fg.resolve(bold);
            let mut bg = c.bg.resolve(false);
            if c.attrs & INVERSE != 0 {
                let (f, b) = (fg.unwrap_or(FG), bg.unwrap_or(BG));
                fg = Some(b);
                bg = Some(f);
            }
            if c.attrs & DIM != 0 {
                fg = Some(half(fg.unwrap_or(FG), bg.unwrap_or(BG)));
            }
            let ch = if c.attrs & HIDDEN != 0 { ' ' } else { c.ch };
            let attrs = c.attrs & (BOLD | ITALIC | UNDERLINE | STRIKE);
            // A character wider than one column gets a run of its own: a
            // renderer's idea of its width need not be this grid's.
            let wide = line.get(col + 1).is_some_and(|n| n.ch == TAIL);
            let ascii = ch.is_ascii();
            match out.last_mut() {
                Some(r)
                    if !wide
                        && ascii
                        && r.text.is_ascii()
                        && r.fg == fg
                        && r.bg == bg
                        && r.attrs == attrs
                        && r.col + r.width == col =>
                {
                    r.text.push(ch);
                    r.width += 1;
                }
                _ => out.push(Run { col, width: 1, text: ch.to_string(), fg, bg, attrs }),
            }
        }
        while let Some(r) = out.last_mut() {
            if r.bg.is_some() || r.attrs & (UNDERLINE | STRIKE) != 0 {
                break;
            }
            let kept = r.text.trim_end_matches(' ').len();
            if kept == 0 {
                out.pop();
                continue;
            }
            r.width -= r.text.len() - kept;
            r.text.truncate(kept);
            break;
        }
        // Runs of spaces with nothing to draw cost the renderer an item each.
        out.retain(|r| r.bg.is_some() || r.attrs & (UNDERLINE | STRIKE) != 0 || !r.text.trim().is_empty());
        out
    }

    /// The text of the view, one line per row, trailing blanks dropped.
    pub fn view_text(&self, back: usize) -> String {
        let mut v: Vec<String> = (0..self.rows)
            .map(|r| self.view_line(back, r).map(line_text).unwrap_or_default().trim_end().to_string())
            .collect();
        while v.last().is_some_and(|l| l.is_empty()) {
            v.pop();
        }
        v.join("\n")
    }

    /// The last `max` lines with anything after them dropped, for a preview.
    pub fn tail(&self, max: usize) -> Vec<String> {
        let s = self.screen();
        let mut all: Vec<String> =
            s.history.iter().chain(s.grid.iter()).map(|l| line_text(l).trim_end().to_string()).collect();
        while all.last().is_some_and(|l| l.trim().is_empty()) {
            all.pop();
        }
        let from = all.len().saturating_sub(max);
        all.drain(from..).skip_while(|l| l.trim().is_empty()).collect()
    }

    pub fn take_responses(&mut self) -> Vec<u8> {
        std::mem::take(&mut self.responses)
    }

    pub fn take_bell(&mut self) -> bool {
        std::mem::take(&mut self.bell)
    }

    pub fn feed(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.step(b);
        }
    }

    fn step(&mut self, b: u8) {
        if matches!(self.state, St::Osc | St::DcsPass | St::Str) {
            return self.string_byte(b);
        }
        if b == 0x1b {
            self.state = St::Esc;
            self.intermediate = 0;
            return;
        }
        if b < 0x20 {
            return self.control(b);
        }
        match self.state {
            St::Ground => self.ground(b),
            St::Esc => self.esc(b),
            St::EscInt => {
                // `ESC ( B` names a character set; it is consumed so its
                // letter is not printed. `ESC # 8` fills the screen with E.
                if self.intermediate == b'#' && b == b'8' {
                    let c = Cell { ch: 'E', fg: self.fg, bg: self.bg, attrs: self.attrs };
                    for l in &mut self.screen_mut().grid {
                        l.fill(c);
                    }
                }
                self.state = St::Ground;
            }
            St::Csi => self.csi(b),
            St::CsiInt => match b {
                0x20..=0x2f => self.intermediate = b,
                0x40..=0x7e => self.end_csi(b),
                _ => self.state = St::CsiIgnore,
            },
            St::CsiIgnore => {
                if (0x40..=0x7e).contains(&b) {
                    self.state = St::Ground;
                }
            }
            St::Dcs => match b {
                b'0'..=b'9' => self.digit(b),
                b';' => self.push_group(),
                0x20..=0x2f => self.intermediate = b,
                0x40..=0x7e => {
                    self.string.clear();
                    self.string_kind = b'P';
                    self.string.extend([self.intermediate, b]);
                    self.state = St::DcsPass;
                }
                _ => self.state = St::CsiIgnore,
            },
            St::Osc | St::DcsPass | St::Str => {}
        }
    }

    fn control(&mut self, b: u8) {
        match b {
            0x07 => self.bell = true,
            0x08 => {
                if self.wrap_due {
                    self.wrap_due = false;
                } else {
                    self.col = self.col.saturating_sub(1);
                }
            }
            0x09 => self.tab(1),
            0x0a..=0x0c => {
                self.wrap_due = false;
                self.line_feed();
            }
            0x0d => {
                self.col = 0;
                self.wrap_due = false;
            }
            _ => {}
        }
    }

    fn ground(&mut self, b: u8) {
        if self.utf8_left > 0 {
            if b & 0xc0 != 0x80 {
                self.utf8_left = 0;
                self.put('\u{fffd}');
                return self.ground(b);
            }
            self.utf8_acc = (self.utf8_acc << 6) | (b & 0x3f) as u32;
            self.utf8_left -= 1;
            if self.utf8_left == 0 {
                self.put(char::from_u32(self.utf8_acc).filter(|c| *c != TAIL).unwrap_or('\u{fffd}'));
            }
            return;
        }
        match b {
            0..=0x7f => self.put(b as char),
            0xc0..=0xdf => (self.utf8_acc, self.utf8_left) = ((b & 0x1f) as u32, 1),
            0xe0..=0xef => (self.utf8_acc, self.utf8_left) = ((b & 0x0f) as u32, 2),
            0xf0..=0xf7 => (self.utf8_acc, self.utf8_left) = ((b & 0x07) as u32, 3),
            _ => self.put('\u{fffd}'),
        }
    }

    fn esc(&mut self, b: u8) {
        self.state = St::Ground;
        match b {
            0x20..=0x2f => {
                self.intermediate = b;
                self.state = St::EscInt;
            }
            b'[' | b'P' => {
                self.params.clear();
                self.group.clear();
                self.digits = -1;
                self.private = 0;
                self.intermediate = 0;
                self.state = if b == b'[' { St::Csi } else { St::Dcs };
            }
            b']' | b'X' | b'^' | b'_' => {
                self.string.clear();
                self.string_kind = b;
                self.state = if b == b']' { St::Osc } else { St::Str };
            }
            b'7' => self.save(),
            b'8' => self.restore(),
            b'D' => self.line_feed(),
            b'E' => {
                self.line_feed();
                self.col = 0;
                self.wrap_due = false;
            }
            b'M' => {
                if self.row == self.top {
                    let (t, bt, bg) = (self.top, self.bottom, self.bg);
                    self.screen_mut().scroll_down(t, bt, 1, bg);
                } else {
                    self.row = self.row.saturating_sub(1);
                }
            }
            b'H' => {
                let c = self.col;
                self.tabs[c] = true;
            }
            b'c' => self.reset(),
            _ => {}
        }
    }

    fn digit(&mut self, b: u8) {
        self.digits = (self.digits.max(0) * 10 + (b - b'0') as i32).min(MAX_PARAM);
    }

    fn push_digits(&mut self) {
        if self.group.len() < MAX_PARAMS {
            self.group.push(self.digits);
        }
        self.digits = -1;
    }

    fn push_group(&mut self) {
        self.push_digits();
        let g = std::mem::take(&mut self.group);
        if self.params.len() < MAX_PARAMS {
            self.params.push(g);
        }
    }

    fn csi(&mut self, b: u8) {
        match b {
            // Only at the start: a marker further in makes it no sequence.
            0x3c..=0x3f if self.params.is_empty() && self.group.is_empty() && self.digits < 0 && self.private == 0 => {
                self.private = b
            }
            b'0'..=b'9' => self.digit(b),
            b':' => self.push_digits(),
            b';' => self.push_group(),
            0x20..=0x2f => {
                self.intermediate = b;
                self.state = St::CsiInt;
            }
            0x40..=0x7e => self.end_csi(b),
            _ => self.state = St::CsiIgnore,
        }
    }

    fn end_csi(&mut self, b: u8) {
        self.push_group();
        self.state = St::Ground;
        self.dispatch(b);
    }

    fn p(&self, i: usize, fallback: i32) -> i32 {
        match self.params.get(i).and_then(|g| g.first()) {
            Some(v) if *v >= 0 => *v,
            _ => fallback,
        }
    }

    /// Parameter `i` as a count, at least one.
    fn n(&self, i: usize) -> usize {
        self.p(i, 1).max(1) as usize
    }

    fn dispatch(&mut self, last: u8) {
        match self.private {
            b'?' => return self.private_csi(last),
            b'>' | b'<' | b'=' => {
                // Asked what this is. The keyboard protocols set through the
                // same marker are not acknowledged, because they are not spoken.
                match (self.private, last) {
                    (b'>', b'c') => self.respond("\x1b[>0;1;1c"),
                    (b'>', b'q') => self.respond("\x1bP>|rime-remote(1)\x1b\\"),
                    _ => {}
                }
                return;
            }
            _ => {}
        }
        if self.intermediate != 0 {
            return;
        }
        let (row, col, n) = (self.row as i64, self.col as i64, self.n(0) as i64);
        let (top, bottom, bg) = (self.top, self.bottom, self.bg);
        match last {
            b'@' => self.shift_in(n as usize),
            b'A' => self.go(row - n, col),
            b'B' | b'e' => self.go(row + n, col),
            b'C' | b'a' => self.go(row, col + n),
            b'D' => self.go(row, col - n),
            b'E' => self.go(row + n, 0),
            b'F' => self.go(row - n, 0),
            b'G' | b'`' => self.go(row, n - 1),
            b'H' | b'f' => {
                let r = n - 1 + if self.origin { top as i64 } else { 0 };
                self.go(r, self.n(1) as i64 - 1);
            }
            b'I' => self.tab(n as usize),
            b'J' => self.erase_display(self.p(0, 0)),
            b'K' => self.erase_line(self.p(0, 0)),
            b'L' if (top..=bottom).contains(&self.row) => {
                let r = self.row;
                self.screen_mut().scroll_down(r, bottom, n as usize, bg);
                self.col = 0;
                self.wrap_due = false;
            }
            b'M' if (top..=bottom).contains(&self.row) => {
                let r = self.row;
                self.screen_mut().scroll_up(r, bottom, n as usize, bg, false);
                self.col = 0;
                self.wrap_due = false;
            }
            b'P' => {
                let (c, cols) = (self.col, self.cols);
                let n = (n as usize).min(cols - c);
                let l = self.line();
                l.drain(c..c + n);
                l.resize(cols, Cell::blank(bg));
                self.wrap_due = false;
            }
            b'S' => self.scroll(n as usize),
            b'T' => self.screen_mut().scroll_down(top, bottom, n as usize, bg),
            b'X' => {
                let (c, cols) = (self.col, self.cols);
                self.line()[c..(c + n as usize).min(cols)].fill(Cell::blank(bg));
            }
            b'Z' => {
                self.wrap_due = false;
                for _ in 0..(n as usize).min(self.cols) {
                    let mut c = self.col.saturating_sub(1);
                    while c > 0 && !self.tabs[c] {
                        c -= 1;
                    }
                    self.col = c;
                }
            }
            b'b' => {
                if let Some(c) = self.last {
                    for _ in 0..(n as usize).min(self.cols * self.rows) {
                        self.put(c);
                    }
                }
            }
            b'd' => {
                let r = n - 1 + if self.origin { top as i64 } else { 0 };
                self.go(r, col);
            }
            b'c' => self.respond("\x1b[?62;22c"),
            b'g' => match self.p(0, 0) {
                0 => {
                    let c = self.col;
                    self.tabs[c] = false;
                }
                3 => self.tabs.fill(false),
                _ => {}
            },
            b'h' | b'l' if self.params.iter().any(|g| g.first() == Some(&4)) => self.insert = last == b'h',
            b'm' => self.sgr(),
            b'n' => match self.p(0, 0) {
                5 => self.respond("\x1b[0n"),
                6 => {
                    let r = self.row - if self.origin { top.min(self.row) } else { 0 };
                    let s = format!("\x1b[{};{}R", r + 1, self.col + 1);
                    self.respond(&s);
                }
                _ => {}
            },
            b'r' => {
                let t = self.n(0) - 1;
                let b = self.p(1, self.rows as i32).max(1) as usize - 1;
                (self.top, self.bottom) = if t < b && b < self.rows { (t, b) } else { (0, self.rows - 1) };
                self.go(if self.origin { self.top as i64 } else { 0 }, 0);
            }
            b's' => self.save(),
            b'u' => self.restore(),
            // Sizes, worked out from the grid so they agree with it.
            b't' => match self.p(0, 0) {
                14 => {
                    let s = format!("\x1b[4;{};{}t", self.rows * 17, self.cols * 8);
                    self.respond(&s);
                }
                18 => {
                    let s = format!("\x1b[8;{};{}t", self.rows, self.cols);
                    self.respond(&s);
                }
                _ => {}
            },
            _ => {}
        }
    }

    fn private_csi(&mut self, last: u8) {
        match last {
            b'h' | b'l' if self.intermediate == 0 => {
                let on = last == b'h';
                let modes: Vec<i32> = self.params.iter().filter_map(|g| g.first().copied()).collect();
                for m in modes {
                    match m {
                        1 => self.application_cursor = on,
                        6 => {
                            self.origin = on;
                            self.go(if on { self.top as i64 } else { 0 }, 0);
                        }
                        7 => self.auto_wrap = on,
                        25 => self.cursor_visible = on,
                        1000 | 1002 | 1003 | 1005 | 1006 | 1015 | 1016 => self.mouse = on,
                        47 | 1047 => self.switch(on, false),
                        1049 => self.switch(on, true),
                        2004 => self.bracketed_paste = on,
                        _ => {}
                    }
                }
            }
            // The kitty keyboard protocol's "which flags are set": none, it
            // is not spoken here.
            b'u' => self.respond("\x1b[?0u"),
            b'p' if self.intermediate == b'$' => {
                let mode = self.p(0, 0);
                let set = |b: bool| if b { 1 } else { 2 };
                // Zero is "never heard of it". Answering "off" would invite
                // the far end to turn it on and rely on it.
                let v = match mode {
                    1 => set(self.application_cursor),
                    6 => set(self.origin),
                    7 => set(self.auto_wrap),
                    25 => set(self.cursor_visible),
                    47 | 1047 | 1049 => set(self.on_alternate),
                    1000 | 1002 | 1003 | 1006 => set(self.mouse),
                    2004 => set(self.bracketed_paste),
                    _ => 0,
                };
                let s = format!("\x1b[?{mode};{v}$y");
                self.respond(&s);
            }
            _ => {}
        }
    }

    fn sgr(&mut self) {
        let params = std::mem::take(&mut self.params);
        let one = |i: usize| params.get(i).and_then(|g| g.first()).copied().unwrap_or(-1);
        let byte = |v: i32| u8::try_from(v).ok();
        let mut i = 0;
        while i < params.len() {
            let g = &params[i];
            let code = one(i);
            if matches!(code, 38 | 48 | 58) {
                // `38:2::r:g:b` keeps the colour in one group, `38;2;r;g;b`
                // spills it across several. Each takes only what it needs.
                let at = |k: usize| g.get(k).copied().unwrap_or(-1);
                let colour;
                if g.len() > 1 {
                    let o = if g.len() >= 6 { 3 } else { 2 };
                    colour = match at(1) {
                        5 => byte(at(2)).map(Colour::Index),
                        2 if g.len() >= 5 => Some(Colour::Rgb(
                            byte(at(o).max(0)).unwrap_or(255),
                            byte(at(o + 1).max(0)).unwrap_or(255),
                            byte(at(o + 2).max(0)).unwrap_or(255),
                        )),
                        _ => None,
                    };
                    i += 1;
                } else {
                    match one(i + 1) {
                        5 => {
                            colour = byte(one(i + 2)).map(Colour::Index);
                            i += 3;
                        }
                        2 => {
                            colour = match (byte(one(i + 2)), byte(one(i + 3)), byte(one(i + 4))) {
                                (Some(r), Some(g), Some(b)) => Some(Colour::Rgb(r, g, b)),
                                _ => None,
                            };
                            i += 5;
                        }
                        _ => {
                            colour = None;
                            i += 2;
                        }
                    }
                }
                match (code, colour) {
                    (38, Some(c)) => self.fg = c,
                    (48, Some(c)) => self.bg = c,
                    _ => {}
                }
                continue;
            }
            match code {
                -1 | 0 => (self.fg, self.bg, self.attrs) = (Colour::Default, Colour::Default, 0),
                1 => self.attrs |= BOLD,
                2 => self.attrs |= DIM,
                3 => self.attrs |= ITALIC,
                4 if g.get(1) == Some(&0) => self.attrs &= !UNDERLINE,
                4 | 21 => self.attrs |= UNDERLINE,
                5 | 6 => self.attrs |= BLINK,
                7 => self.attrs |= INVERSE,
                8 => self.attrs |= HIDDEN,
                9 => self.attrs |= STRIKE,
                22 => self.attrs &= !(BOLD | DIM),
                23 => self.attrs &= !ITALIC,
                24 => self.attrs &= !UNDERLINE,
                25 => self.attrs &= !BLINK,
                27 => self.attrs &= !INVERSE,
                28 => self.attrs &= !HIDDEN,
                29 => self.attrs &= !STRIKE,
                30..=37 => self.fg = Colour::Index(code as u8 - 30),
                39 => self.fg = Colour::Default,
                40..=47 => self.bg = Colour::Index(code as u8 - 40),
                49 => self.bg = Colour::Default,
                90..=97 => self.fg = Colour::Index(code as u8 - 82),
                100..=107 => self.bg = Colour::Index(code as u8 - 92),
                _ => {}
            }
            i += 1;
        }
    }

    fn string_byte(&mut self, b: u8) {
        if self.esc_in_string {
            self.esc_in_string = false;
            self.end_string(b == b'\\');
            if b != b'\\' {
                // Not the terminator: the string is abandoned and this is
                // the second byte of a new sequence.
                self.intermediate = 0;
                self.esc(b);
            }
            return;
        }
        match b {
            0x1b => self.esc_in_string = true,
            0x07 if self.state == St::Osc => self.end_string(true),
            0..=0x1f if b != 0x09 => {}
            _ if self.string.len() < MAX_STRING => self.string.push(b),
            _ => {}
        }
    }

    fn end_string(&mut self, act: bool) {
        let body = String::from_utf8_lossy(&std::mem::take(&mut self.string)).into_owned();
        self.state = St::Ground;
        if !act {
            return;
        }
        match self.string_kind {
            b']' => self.osc(&body),
            b'P' => {
                // XTGETTCAP: no capability is claimed.
                if let Some(names) = body.strip_prefix("+q") {
                    for n in names.split(';').filter(|n| !n.is_empty()) {
                        let s = format!("\x1bP0+r{n}\x1b\\");
                        self.respond(&s);
                    }
                }
            }
            _ => {}
        }
    }

    fn osc(&mut self, body: &str) {
        let (code, rest) = body.split_once(';').unwrap_or((body, ""));
        let rgb = |c: u32| {
            let (r, g, b) = (c >> 16 & 0xff, c >> 8 & 0xff, c & 0xff);
            format!("rgb:{r:02x}{r:02x}/{g:02x}{g:02x}/{b:02x}{b:02x}")
        };
        match code {
            "0" | "2" => self.title = rest.chars().filter(|c| !c.is_control()).take(MAX_TITLE).collect(),
            "4" => {
                let bits: Vec<&str> = rest.split(';').collect();
                for pair in bits.chunks_exact(2) {
                    if let (Ok(i), "?") = (pair[0].parse::<u8>(), pair[1]) {
                        if let Some(c) = cube(i) {
                            let s = format!("\x1b]4;{i};{}\x1b\\", rgb(c));
                            self.respond(&s);
                        }
                    }
                }
            }
            "10" if rest.starts_with('?') => {
                let s = format!("\x1b]10;{}\x1b\\", rgb(FG));
                self.respond(&s);
            }
            "11" if rest.starts_with('?') => {
                let s = format!("\x1b]11;{}\x1b\\", rgb(BG));
                self.respond(&s);
            }
            _ => {}
        }
    }

    fn put(&mut self, c: char) {
        let w = c.width().unwrap_or(0).min(2);
        if w == 0 {
            // A combining mark. It is dropped: a cell of its own would shift
            // the rest of the line.
            return;
        }
        if self.wrap_due && self.auto_wrap {
            self.col = 0;
            self.line_feed();
        }
        self.wrap_due = false;
        // Two columns do not fit in the last one.
        if w == 2 && self.col + 1 >= self.cols && self.cols > 1 {
            if self.auto_wrap {
                self.col = 0;
                self.line_feed();
            } else {
                return;
            }
        }
        if self.insert {
            self.shift_in(w);
        }
        let cell = Cell { ch: c, fg: self.fg, bg: self.bg, attrs: self.attrs };
        let (col, cols) = (self.col, self.cols);
        let line = self.line();
        // Writing over half of a wide character removes the other half.
        if line[col].ch == TAIL && col > 0 {
            line[col - 1].ch = ' ';
        }
        if let Some(n) = line.get_mut(col + w).filter(|n| n.ch == TAIL) {
            n.ch = ' ';
        }
        line[col] = cell;
        if w == 2 && col + 1 < cols {
            line[col + 1] = Cell { ch: TAIL, ..cell };
        }
        self.last = Some(c);
        self.col += w;
        if self.col >= self.cols {
            self.col = self.cols - 1;
            self.wrap_due = true;
        }
    }

    fn line(&mut self) -> &mut Line {
        let r = self.row;
        &mut self.screen_mut().grid[r]
    }

    fn shift_in(&mut self, n: usize) {
        let (c, cols, bg) = (self.col, self.cols, self.bg);
        let n = n.min(cols - c);
        let l = self.line();
        l.truncate(cols - n);
        l.splice(c..c, std::iter::repeat(Cell::blank(bg)).take(n));
        self.wrap_due = false;
    }

    fn tab(&mut self, n: usize) {
        self.wrap_due = false;
        for _ in 0..n.min(self.cols) {
            let mut c = self.col + 1;
            while c < self.cols && !self.tabs[c] {
                c += 1;
            }
            self.col = c.min(self.cols - 1);
        }
    }

    fn scroll(&mut self, n: usize) {
        let (t, b, bg) = (self.top, self.bottom, self.bg);
        let keep = !self.on_alternate && t == 0;
        self.screen_mut().scroll_up(t, b, n, bg, keep);
    }

    fn line_feed(&mut self) {
        if self.row == self.bottom {
            self.scroll(1);
        } else if self.row + 1 < self.rows {
            self.row += 1;
        }
    }

    fn erase_display(&mut self, what: i32) {
        let (r, bg) = (self.row, self.bg);
        match what {
            0 | 1 => {
                self.erase_line(what);
                let rows = self.rows;
                let lines = if what == 0 { r + 1..rows } else { 0..r };
                for l in &mut self.screen_mut().grid[lines] {
                    l.fill(Cell::blank(bg));
                }
            }
            2 => self.screen_mut().clear(bg),
            3 => self.screen_mut().history.clear(),
            _ => {}
        }
        self.wrap_due = false;
    }

    fn erase_line(&mut self, what: i32) {
        let (c, cols, bg) = (self.col, self.cols, self.bg);
        let part = match what {
            0 => c..cols,
            1 => 0..c + 1,
            2 => 0..cols,
            _ => return,
        };
        self.line()[part].fill(Cell::blank(bg));
        self.wrap_due = false;
    }

    fn go(&mut self, row: i64, col: i64) {
        let (lo, hi) = if self.origin { (self.top, self.bottom) } else { (0, self.rows - 1) };
        self.row = row.clamp(lo as i64, hi as i64) as usize;
        self.col = col.clamp(0, self.cols as i64 - 1) as usize;
        self.wrap_due = false;
    }

    fn save(&mut self) {
        self.saved = (self.row, self.col, self.fg, self.bg, self.attrs);
    }

    fn restore(&mut self) {
        let (r, c, fg, bg, attrs) = self.saved;
        (self.row, self.col) = (r.min(self.rows - 1), c.min(self.cols - 1));
        (self.fg, self.bg, self.attrs) = (fg, bg, attrs);
        self.wrap_due = false;
    }

    fn switch(&mut self, to_alternate: bool, cursor_too: bool) {
        if to_alternate == self.on_alternate {
            return;
        }
        if to_alternate {
            if cursor_too {
                self.save();
            }
            let bg = self.bg;
            self.alternate.clear(bg);
            (self.row, self.col) = (0, 0);
        } else if cursor_too {
            self.restore();
        }
        self.on_alternate = to_alternate;
        (self.top, self.bottom) = (0, self.rows - 1);
        self.wrap_due = false;
    }

    pub fn resize(&mut self, cols: usize, rows: usize) {
        let (cols, rows) = (cols.clamp(1, MAX_COLS), rows.clamp(1, MAX_ROWS));
        if (cols, rows) == (self.cols, self.rows) {
            return;
        }
        let bg = self.bg;
        // Only the shown screen has the cursor.
        let last = self.rows - 1;
        let shown = !self.on_alternate;
        let n = self.normal.resize(cols, rows, bg, if shown { self.row } else { last });
        let a = self.alternate.resize(cols, rows, bg, if shown { last } else { self.row });
        self.row = self.row.saturating_sub(if shown { n } else { a }).min(rows - 1);
        self.col = self.col.min(cols - 1);
        (self.cols, self.rows) = (cols, rows);
        (self.top, self.bottom) = (0, rows - 1);
        self.tabs = tab_stops(cols);
        self.wrap_due = false;
    }

    fn reset(&mut self) {
        let keep = self.normal.keep;
        *self = Terminal::with_history(self.cols, self.rows, keep);
    }

    fn respond(&mut self, s: &str) {
        if self.responses.len() + s.len() <= MAX_RESPONSES {
            self.responses.extend_from_slice(s.as_bytes());
        }
    }
}

/// Halfway between two colours: what "dim" draws.
fn half(a: u32, b: u32) -> u32 {
    let ch = |s: u32| ((a >> s & 0xff) + (b >> s & 0xff)) / 2;
    (ch(16) << 16) | (ch(8) << 8) | ch(0)
}

/// What a key sends. `mods` are the xterm bits: shift 1, alt 2, ctrl 4.
pub fn key_bytes(name: &str, mods: u8, application_cursor: bool) -> Option<Vec<u8>> {
    let alt = mods & 2 != 0;
    let plain = |s: &str| if alt { format!("\x1b{s}") } else { s.to_string() };
    let letter = |l: char, ss3: bool| match (mods, ss3) {
        (0, true) => format!("\x1bO{l}"),
        (0, false) => format!("\x1b[{l}"),
        _ => format!("\x1b[1;{}{l}", mods + 1),
    };
    let tilde = |n: u8| if mods == 0 { format!("\x1b[{n}~") } else { format!("\x1b[{n};{}~", mods + 1) };
    Some(
        match name {
            "enter" => plain("\r"),
            "tab" if mods & 1 != 0 => "\x1b[Z".into(),
            "tab" => plain("\t"),
            // DEL: a shell that is sent BS for this key deletes nothing.
            "backspace" if mods & 4 != 0 => "\x08".into(),
            "backspace" => plain("\x7f"),
            "escape" => plain("\x1b"),
            "up" => letter('A', application_cursor),
            "down" => letter('B', application_cursor),
            "right" => letter('C', application_cursor),
            "left" => letter('D', application_cursor),
            "home" => letter('H', application_cursor),
            "end" => letter('F', application_cursor),
            "insert" => tilde(2),
            "delete" => tilde(3),
            "pageup" => tilde(5),
            "pagedown" => tilde(6),
            "f1" => letter('P', true),
            "f2" => letter('Q', true),
            "f3" => letter('R', true),
            "f4" => letter('S', true),
            "f5" => tilde(15),
            "f6" => tilde(17),
            "f7" => tilde(18),
            "f8" => tilde(19),
            "f9" => tilde(20),
            "f10" => tilde(21),
            "f11" => tilde(23),
            "f12" => tilde(24),
            _ => return None,
        }
        .into_bytes(),
    )
}

/// What typed text sends, with Ctrl or Alt held.
pub fn text_bytes(text: &str, mods: u8) -> Vec<u8> {
    let mut out = Vec::new();
    if text.is_empty() {
        return out;
    }
    if mods & 2 != 0 {
        out.push(0x1b);
    }
    for c in text.chars() {
        let c = if mods & 4 == 0 {
            c
        } else {
            match c {
                ' ' | '@' => '\0',
                '?' => '\x7f',
                'a'..='z' => (c as u8 - b'a' + 1) as char,
                'A'..='Z' | '['..='_' => (c as u8 - b'@') as char,
                _ => c,
            }
        };
        out.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes());
    }
    out
}

/// What a paste sends. The marker that ends a bracketed paste is taken out
/// of the text first, again and again until none is left: a paste that
/// carried its own ending could type a command after it.
pub fn paste_bytes(text: &str, bracketed: bool) -> Vec<u8> {
    const END: &str = "\x1b[201~";
    let mut body = text.replace("\r\n", "\r").replace('\n', "\r");
    while body.contains(END) {
        body = body.replace(END, "");
    }
    if bracketed {
        format!("\x1b[200~{body}{END}").into_bytes()
    } else {
        body.into_bytes()
    }
}

/// A session's recent output (`peek`), as the last `max` lines it shows.
///
/// The bytes start wherever the ring did, so the start is skipped to the
/// next place a sequence or a line can begin.
pub fn preview(data: &[u8], cols: usize, rows: usize, truncated: bool, max: usize) -> Vec<String> {
    let mut start = 0;
    if truncated {
        while start < data.len() && data[start] & 0xc0 == 0x80 {
            start += 1;
        }
        start += data[start..].iter().take(128).position(|b| matches!(b, 0x1b | b'\r' | b'\n')).unwrap_or(0);
    }
    let mut t = Terminal::with_history(cols, rows, 200);
    t.feed(&data[start..]);
    t.tail(max)
}
