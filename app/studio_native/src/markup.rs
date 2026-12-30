//! Разметка OCR для простого текста, таблиц и Word. Сохраняем сравнения и List<int>.
use crate::phrases::compact;
use crate::sheets::{Rows, Slot, string_grid};
use crate::text::{decimal, space, trim, word};
use pyo3::prelude::*;
use pyo3::types::PyList;
use regex::{Captures, Regex};
use std::borrow::Cow;
use std::sync::LazyLock;

pub const SPAN_MAX: usize = 50;
pub type Number = Option<(usize, char)>;
pub enum Block {
    Paragraph(String),
    Heading(usize, String),
    Item(Number, usize, String),
    Table(Rows<String>, Option<String>),
}
use Block::*;

static HTML_TAG: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)</?(?:a|abbr|b|bdi|bdo|big|blockquote|body|br|caption|center|cite|code|col|colgroup|dd|del|dfn|div|dl|dt|em|figcaption|figure|font|h[1-6]|head|header|footer|hr|html|i|img|ins|kbd|li|mark|math|ol|p|pre|q|s|samp|small|span|strike|strong|sub|sup|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|var|wbr)(?:\s[^<>\n]*)?/?>").unwrap()
});
static BR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)<br\s*/?>").unwrap());
static PIPE_RULE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$|^\s*\|\s*:?-{3,}:?\s*\|\s*$")
        .unwrap()
});

fn scripts(text: &str) -> Cow<'_, str> {
    static SCRIPT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)<(sup|sub)\b[^<>\n]*>([^<>\n]*)</(sup|sub)\s*>").unwrap()
    });
    SCRIPT.replace_all(text, |c: &Captures| {
        if !c[1].eq_ignore_ascii_case(&c[3]) {
            return c[0].to_owned();
        }
        let (source, target, marker) = if c[1].eq_ignore_ascii_case("sup") {
            ("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ", '^')
        } else {
            ("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", '_')
        };
        let inner = trim(&c[2]);
        if !inner.is_empty() && inner.chars().all(|ch| source.contains(ch)) {
            inner
                .chars()
                .filter_map(|ch| target.chars().nth(source.find(ch)?))
                .collect()
        } else if inner.chars().count() <= 1 {
            format!("{marker}{inner}")
        } else {
            format!("{marker}({inner})")
        }
    })
}

fn untag(py: Python<'_>, text: &str) -> PyResult<String> {
    let s = HTML_TAG.replace_all(text, "");
    if s.contains('&') {
        py.import("html")?
            .call_method1("unescape", (s.as_ref(),))?
            .extract()
    } else {
        Ok(s.into_owned())
    }
}

// Один проход без поиска конца с каждого незакрытого тега.
struct Tags {
    open: Regex,
    close: Regex,
}
struct Element<'a> {
    start: usize,
    end: usize,
    attrs: &'a str,
    body: &'a str,
}
impl Tags {
    fn new(name: &str) -> Self {
        Self {
            open: Regex::new(&format!(r"(?i)<{name}\b")).unwrap(),
            close: Regex::new(&format!(r"(?i)</{name}\s*>")).unwrap(),
        }
    }
    fn elements<'a>(&'a self, text: &'a str) -> impl Iterator<Item = Element<'a>> {
        let mut pos = 0;
        std::iter::from_fn(move || {
            let open = self.open.find_at(text, pos)?;
            let gt = open.end() + text[open.end()..].find('>')?;
            let mut end = self.close.find_at(text, gt + 1)?;
            let mut nested = self.open.find_at(text, gt + 1);
            let mut depth = 1usize;
            loop {
                if let Some(next) = nested.filter(|m| m.start() < end.start()) {
                    depth += 1;
                    nested = self.open.find_at(text, next.end());
                } else {
                    depth -= 1;
                    if depth == 0 {
                        break;
                    }
                    end = self.close.find_at(text, end.end())?;
                }
            }
            pos = end.end();
            Some(Element {
                start: open.start(),
                end: pos,
                attrs: &text[open.end()..gt],
                body: &text[gt + 1..end.start()],
            })
        })
    }
}
static TABLE: LazyLock<Tags> = LazyLock::new(|| Tags::new("table"));
static CAPTION: LazyLock<Tags> = LazyLock::new(|| Tags::new("caption"));
static TR: LazyLock<Tags> = LazyLock::new(|| Tags::new("tr"));
static CELL: LazyLock<Tags> = LazyLock::new(|| Tags::new("t[dh]"));

fn span(attrs: &str, re: &Regex) -> usize {
    let Some(c) = re.captures(attrs) else {
        return 1;
    };
    let number = c[1]
        .trim_start_matches('0')
        .chars()
        .take(6)
        .collect::<String>();
    (decimal(&number).unwrap_or_default() as usize).clamp(1, SPAN_MAX)
}

fn html_table(py: Python<'_>, body: &str, plain: bool) -> PyResult<(Vec<String>, Rows<String>)> {
    static COLSPAN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)\bcolspan\s*=\s*["']?(\d+)"#).unwrap());
    static ROWSPAN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)\browspan\s*=\s*["']?(\d+)"#).unwrap());
    let clean = |s: &str| {
        let flat = compact(&BR.replace_all(s, " "));
        if plain { Ok(flat) } else { inline(py, &flat) }
    };
    let mut rows = vec![];
    for row in TR.elements(body) {
        let mut cells = vec![];
        for cell in CELL.elements(row.body) {
            cells.push((
                clean(cell.body)?,
                span(cell.attrs, &COLSPAN),
                span(cell.attrs, &ROWSPAN),
                row.body.as_bytes()[cell.start + 2].eq_ignore_ascii_case(&b'h'),
            ));
        }
        rows.push(cells);
    }
    let captions = CAPTION
        .elements(body)
        .map(|c| clean(c.body))
        .collect::<PyResult<_>>()?;
    Ok((captions, rows))
}

fn pipe_lines(lines: &[&str]) -> Vec<bool> {
    let mut inside = vec![false; lines.len()];
    let mut active = false;
    for (i, s) in lines.iter().enumerate() {
        if i > 0 && lines[i - 1].contains('|') && PIPE_RULE.is_match(s) {
            inside[i - 1] = true;
            active = true;
        } else if !s.contains('|') {
            active = false;
        }
        inside[i] = active;
    }
    inside
}

fn pipe_cells(line: &str) -> Vec<String> {
    let line = trim(line);
    let line = line.strip_prefix('|').unwrap_or(line);
    let line = line.strip_suffix('|').unwrap_or(line);
    let mut escape = false;
    line.split(|c: char| {
        let cut = !escape && c == '|';
        escape = c == '\\';
        cut
    })
    .map(|s| trim(&BR.replace_all(s, " ")).replace("\\|", "|"))
    .collect()
}

fn pipes(text: &str) -> String {
    let lines: Vec<_> = text.split('\n').collect();
    lines
        .iter()
        .zip(pipe_lines(&lines))
        .filter_map(|(&s, inside)| {
            if !inside {
                Some(s.to_owned())
            } else if PIPE_RULE.is_match(s) {
                None
            } else {
                Some(pipe_cells(s).join("\t").trim_end_matches('\t').to_owned())
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

#[pyfunction]
pub fn loose_table(text: &str) -> String {
    static OPEN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)<(?:table|thead|tbody|tfoot|tr|t[dh])\b").unwrap());
    static CELL_END: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)</t[dh]\s*>\s*").unwrap());
    static ROW_END: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)</tr\s*>\s*").unwrap());
    if !text.contains('<') {
        return text.to_owned();
    }
    let mut pos = 0;
    let mut result = String::new();
    while let Some(m) = OPEN.find_at(text, pos) {
        let Some(end) = text[m.end()..].find('>') else {
            break;
        };
        result.push_str(&text[pos..m.start()]);
        pos = text.len() - text[m.end() + end + 1..].trim_start_matches(space).len();
    }
    result.push_str(&text[pos..]);
    for (re, sep) in [(&CELL_END, '\t'), (&ROW_END, '\n')] {
        let mut out = String::new();
        let mut pos = 0;
        for m in re.find_iter(&result) {
            let piece = &result[pos..m.start()];
            out.push_str(if sep == '\t' {
                piece.trim_end_matches(space)
            } else {
                piece.trim_end_matches('\t')
            });
            out.push(sep);
            pos = m.end();
        }
        out.push_str(&result[pos..]);
        result = out;
    }
    result
}

// Проверки до и после маркера выполняются по границам Unicode.
fn markdown(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < text.len() {
        let rest = &text[i..];
        let first = rest.chars().next().unwrap();
        let prev = || text[..i].chars().next_back();
        let marker = match first {
            '`' if prev() != Some('\\') => "`",
            '*' if rest.starts_with("**") && prev() != Some('*') => "**",
            '_' if rest.starts_with("__") && !prev().is_some_and(|c| word(c) || c == '\\') => "__",
            _ => "",
        };
        if !marker.is_empty() {
            let body = &rest[marker.len()..];
            let end = if first == '`' {
                body.find(['`', '\n'])
                    .filter(|&j| j > 0 && body[j..].starts_with(marker))
            } else if body.starts_with(space) {
                None
            } else {
                let mut end = None;
                for (j, ch) in body.char_indices() {
                    if matches!(ch, '\t' | '\n') {
                        break;
                    }
                    if ch == first && (first == '*' || body[j..].starts_with("__")) {
                        // The final non-space in the body can itself be a delimiter.
                        for k in [j, j + 1] {
                            if k > 0 && body[k..].starts_with(marker) && !body[..k].ends_with(space)
                            {
                                let next = body[k + 2..].chars().next();
                                if !next
                                    .is_some_and(|c| if first == '*' { c == '*' } else { word(c) })
                                {
                                    end = Some(k);
                                    break;
                                }
                            }
                        }
                        break;
                    }
                }
                end
            };
            if let Some(j) = end {
                out.push_str(&body[..j]);
                i += j + marker.len() * 2;
                continue;
            }
        }
        out.push(first);
        i += first.len_utf8();
    }
    out
}

fn inline(py: Python<'_>, text: &str) -> PyResult<String> {
    Ok(markdown(&untag(py, &scripts(text))?)
        .trim_matches([' ', '\r', '\n'])
        .to_owned())
}

/// Простой текст распознанной страницы с таблицами через табуляцию.
#[pyfunction]
pub fn md_plain(py: Python<'_>, md: &str) -> PyResult<String> {
    static TITLE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+").unwrap());
    static EMPTY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n{3,}").unwrap());
    let md = scripts(md);
    let mut out = String::new();
    let mut pos = 0;
    for t in TABLE.elements(&md) {
        out.push_str(&md[pos..t.start]);
        out.push('\n');
        let (mut parts, rows) = html_table(py, t.body, true)?;
        for row in string_grid(rows) {
            let mut line = String::new();
            for cell in row {
                if let Slot::Origin((s, ..)) = cell {
                    line.push_str(&s);
                }
                line.push('\t');
            }
            line.truncate(line.trim_end_matches('\t').len());
            parts.push(line);
        }
        out.push_str(&parts.join("\n"));
        out.push('\n');
        pos = t.end;
    }
    out.push_str(&md[pos..]);
    let text = loose_table(&pipes(&out));
    let text = untag(py, &BR.replace_all(&text, "\n"))?;
    let text = markdown(&TITLE.replace_all(&text, ""));
    Ok(EMPTY
        .replace_all(&text, "\n\n")
        .trim_matches(['\n', ' '])
        .to_owned())
}

fn heading_text(text: &str) -> &str {
    let text = text.trim_end_matches(space);
    let bare = text.trim_end_matches('#');
    if bare != text && (bare.is_empty() || bare.ends_with([' ', '\t'])) {
        bare.trim_end_matches(space)
    } else {
        text
    }
}

fn text_blocks(py: Python<'_>, text: &str, out: &mut Vec<Block>) -> PyResult<()> {
    static HEADING: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[ \t]{0,3}(#{1,6})[ \t]+(.*)$").unwrap());
    static HTML: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)^\s*<h([1-6])\b[^>]*>(.*?)</h([1-6])\s*>\s*$").unwrap());
    static ITEM: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^([ \t]*)(?:([-*+•])|(\d{1,9})([.)]))[ \t]+(.*)$").unwrap());
    let text = loose_table(text);
    let lines: Vec<_> = text.split('\n').collect();
    let pipes = pipe_lines(&lines);
    for (i, &line) in lines.iter().enumerate() {
        if pipes[i] {
            if PIPE_RULE.is_match(line) {
                continue;
            }
            let header = lines
                .get(i + 1)
                .is_some_and(|next| pipes[i + 1] && PIPE_RULE.is_match(next));
            let row = pipe_cells(line)
                .iter()
                .map(|s| Ok((inline(py, s)?, 1, 1, header)))
                .collect::<PyResult<_>>()?;
            if let Some(Table(rows, _)) = out.last_mut().filter(|_| i > 0 && pipes[i - 1]) {
                rows.push(row);
            } else {
                out.push(Table(vec![row], None));
            }
            continue;
        }
        if BR.is_match(line) {
            text_blocks(py, &BR.replace_all(line, "\n"), out)?;
            continue;
        }
        let heading = HTML
            .captures(line)
            .filter(|c| c[1] == c[3])
            .or_else(|| HEADING.captures(line));
        let block = if let Some(c) = heading {
            let level = c[1].parse().unwrap_or(c[1].len());
            Heading(level, inline(py, heading_text(&c[2]))?)
        } else if let Some(c) = ITEM.captures(line) {
            let number = c
                .get(3)
                .and_then(|m| decimal(m.as_str()))
                .map(|n| (n as usize, c[4].as_bytes()[0] as char));
            let indent = c[1]
                .chars()
                .fold(0, |n, ch| if ch == '\t' { n + 4 - n % 4 } else { n + 1 });
            Item(number, (indent / 2).min(8), inline(py, &c[5])?)
        } else {
            Paragraph(inline(py, line)?)
        };
        let value = match &block {
            Heading(_, s) | Item(_, _, s) | Paragraph(s) => s,
            Table(..) => unreachable!(),
        };
        if !trim(value).is_empty() {
            out.push(block);
        }
    }
    Ok(())
}

pub fn parse(py: Python<'_>, md: &str) -> PyResult<Vec<Block>> {
    let mut out = vec![];
    let mut pos = 0;
    for t in TABLE.elements(md) {
        text_blocks(py, &md[pos..t.start], &mut out)?;
        let (captions, rows) = html_table(py, t.body, false)?;
        let visible = captions
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>();
        let caption = visible.join(" · ");
        out.extend(visible.into_iter().map(Paragraph));
        if rows.iter().any(|r| !r.is_empty()) {
            out.push(Table(rows, Some(caption)));
        }
        pos = t.end;
    }
    text_blocks(py, &md[pos..], &mut out)?;
    Ok(out)
}

#[pyfunction]
pub fn document_blocks<'py>(
    py: Python<'py>,
    text: &str,
    captions: bool,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for block in parse(py, text)? {
        match block {
            Paragraph(s) => out.append(("p", s))?,
            Heading(n, s) => out.append(("h", n, s))?,
            Item(num, level, s) => out.append(("li", num, level, s))?,
            Table(rows, Some(c)) if captions => out.append(("table", rows, c))?,
            Table(rows, _) => out.append(("table", rows))?,
        }
    }
    Ok(out)
}
