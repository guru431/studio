//! Удерживаем только короткие полные источники из переданного сервером набора.
use crate::text::{lines, space as space_char, trim, word};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

const HEADER: &str = "\n\nEarlier source excerpts and replies, in chronological order within each list. Apply later corrections:\n";
const REPLIES: &str = "\n\nEarlier exact replies:\n";
const OPENING: &str = "\n\nOpening user request excerpt:\n";

fn documents(text: &str) -> Vec<&str> {
    static OPEN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"<document name="[^"\n]{1,200}">\n"#).unwrap());
    const END: &str = "\n</document>";
    let mut pos = 0;
    let mut rows = vec![];
    while let Some(m) = OPEN.find_at(text, pos) {
        pos = m.end();
        let body = &text[pos..];
        let window = head(body, 4096 + END.len());
        for (i, _) in window.match_indices(END) {
            if i == 0 {
                continue;
            }
            let end = pos + i + END.len();
            let rest = &text[end..];
            if rest.is_empty() || rest == "\n" || rest.starts_with("\n\n") {
                rows.push(&text[m.start()..end]);
                pos = end;
                break;
            }
        }
    }
    rows
}

fn reference(s: &str) -> bool {
    static DIGIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\d").unwrap());
    static LETTER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{Nl}\p{No}]").unwrap());
    s.contains(['.', '/', '-'])
        && s.split(['.', '/', '-'])
            .all(|word_| !word_.is_empty() && word_.chars().all(word))
        && DIGIT.is_match(s)
        && LETTER.is_match(s)
}

fn previous(s: &str) -> (&str, Vec<&str>, Vec<&str>) {
    if let Some((head, body)) = s.rsplit_once(HEADER) {
        if let Some((docs, answers)) = body.split_once(REPLIES) {
            let rows = documents(docs);
            let answers = answers.split_once(OPENING).map_or(answers, |p| p.0);
            let replies = lines(answers).collect::<Vec<_>>();
            if rows.join("\n\n") == docs && replies.iter().all(|s| reference(s)) {
                return (head, rows, replies);
            }
        }
    }
    (s, vec![], vec![])
}

// A reference must not match part of a longer ID. A requested filename also
// excludes preceding Windows path separators and permits a trailing slash.
pub fn mentioned(text: &str, name: &str, file: bool) -> bool {
    if name.is_empty() {
        return false;
    }
    let mut rest = text;
    while let Some(i) = rest.find(name) {
        let start = text.len() - rest.len() + i;
        let before = text[..start].chars().next_back();
        let mut after = text[start + name.len()..].chars();
        let next = after.next();
        if !before.is_some_and(|c| word(c) || matches!(c, '.' | '/' | '-') || file && c == '\\')
            && !next.is_some_and(|c| {
                word(c)
                    || c == '-'
                    || !file && c == '/'
                    || c == '.' && after.next().is_some_and(word)
            })
        {
            return true;
        }
        rest = &rest[i + name.chars().next().unwrap().len_utf8()..];
    }
    false
}

fn recent(items: Vec<String>, mut budget: usize) -> (Vec<String>, usize) {
    let mut chosen = vec![];
    let mut seen = HashSet::new();
    let mut spent = 0;
    for item in items.iter().rev() {
        let cost = item.chars().count() + 2;
        if cost <= budget && seen.insert(item) {
            chosen.push(item.clone());
            budget -= cost;
            spent += cost;
        }
    }
    chosen.reverse();
    (chosen, spent)
}

fn head(text: &str, limit: usize) -> &str {
    text.char_indices()
        .nth(limit)
        .map_or(text, |(i, _)| &text[..i])
}

fn user_content(value: &Bound<'_, PyAny>) -> PyResult<String> {
    if value.is_instance_of::<PyString>() {
        return value.extract();
    }
    let mut pieces = vec![];
    for p in value.try_iter()? {
        let p = p?;
        if p.cast::<PyDict>()?
            .get_item("type")?
            .is_some_and(|v| v.eq("text").unwrap_or(false))
        {
            pieces.push(p.get_item("text")?.extract::<String>()?);
        }
    }
    Ok(pieces.join("\n"))
}

#[pyfunction]
pub fn retain(
    summary: &str,
    seed: &str,
    turns: &Bound<'_, PyAny>,
    limit: usize,
    allowed: HashSet<String>,
    opening: &str,
) -> PyResult<String> {
    let (_, tables, replies) = previous(seed);
    let mut tables = tables
        .into_iter()
        .filter(|s| allowed.contains(*s))
        .map(str::to_owned)
        .collect::<Vec<_>>();
    let mut replies = replies.into_iter().map(str::to_owned).collect::<Vec<_>>();
    let mut source = String::new();
    for t in turns.try_iter()? {
        let t = t?;
        let role = t.get_item("role")?;
        let content = t.get_item("content")?;
        if role.eq("user")? {
            source = user_content(&content)?;
            if !allowed.is_empty() {
                tables.extend(
                    documents(&source)
                        .into_iter()
                        .filter(|s| allowed.contains(*s))
                        .map(str::to_owned),
                );
            }
        } else if role.eq("assistant")? && content.is_instance_of::<PyString>() {
            let answer = trim(content.extract()?);
            let line = answer.split('\n').next().unwrap_or_default();
            let mut first = trim(trim(line).trim_matches(['*', '`']));
            if !answer.contains('\n') && first.chars().count() <= 100 {
                if let Some((id, _)) = first.split_once([',', ';', '\t']) {
                    if lines(&source).any(|s| s == first) {
                        first = trim(id);
                    }
                }
            }
            if first.chars().count() <= 100 && reference(first) && mentioned(&source, first, false)
            {
                replies.push(first.to_owned());
            }
            source.clear();
        }
    }
    let narrative = previous(summary).0;
    let mut space = (limit / 2).saturating_sub(HEADER.len() + REPLIES.len());
    let bound = (space / 4).saturating_sub(OPENING.len()).min(240);
    let mut excerpt = String::new();
    if !tables.is_empty() || !replies.is_empty() {
        let first = head(opening.trim_start_matches(space_char), bound + 1)
            .split(['\r', '\n'])
            .next()
            .unwrap_or_default();
        let mut sentence = first;
        for (i, c) in first.char_indices() {
            if matches!(c, '.' | '!' | '?') && first[i + 1..].starts_with(space_char) {
                sentence = &first[..i + 1];
                break;
            }
        }
        for candidate in [first, sentence] {
            if !candidate.is_empty() && candidate.chars().count() <= bound {
                excerpt = format!("{OPENING}{candidate}");
                space -= excerpt.chars().count();
                break;
            }
        }
    }
    let (tables, cost) = recent(tables, if replies.is_empty() { space } else { space / 2 });
    let (replies, _) = recent(replies, space - cost);
    let footer = if tables.is_empty() && replies.is_empty() && excerpt.is_empty() {
        String::new()
    } else {
        format!(
            "{HEADER}{}{REPLIES}{}{excerpt}",
            tables.join("\n\n"),
            replies.join("\n")
        )
    };
    let text =
        head(narrative, limit.saturating_sub(footer.chars().count())).trim_end_matches(space_char);
    Ok(format!("{text}{footer}"))
}
