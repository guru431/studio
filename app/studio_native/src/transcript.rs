//! Правки расшифровок, поиск по показываемому тексту и выдержки для протокола.
use crate::schema::{at, string};
use crate::speech::edited_segments;
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn index(key: &Bound<'_, PyAny>, max: usize) -> PyResult<usize> {
    let s = key.extract::<&str>()?;
    let digits = s.trim_start_matches('0');
    if !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit()) {
        let value = if digits.is_empty() {
            Some(0)
        } else {
            digits.parse().ok()
        };
        if let Some(i) = value.filter(|i| *i < max) {
            return Ok(i);
        }
    }
    Err(PyValueError::new_err("такой реплики нет"))
}

fn line(s: &str, controls: bool) -> String {
    let mut out = String::new();
    let mut gap = false;
    for c in s.chars() {
        if space(c) || (controls && c.is_control()) {
            gap = !out.is_empty();
            continue;
        }
        if gap {
            out.push(' ');
            gap = false;
        }
        out.push(c);
    }
    out
}

#[pyfunction]
pub fn check_edits<'py>(
    segments: &List<'py>,
    texts: &Dict<'py>,
    names: &Dict<'py>,
    speakers: &Dict<'py>,
    extra: usize,
    max_name: usize,
) -> PyResult<Dict<'py>> {
    let py = segments.py();
    let words = PyDict::new(py);
    let renamed = PyDict::new(py);
    let assigned = PyDict::new(py);
    for (key, value) in texts.iter() {
        let n = index(&key, segments.len())?;
        let original = segments.get_item(n)?.get_item("text")?;
        let limit = original.len()? + extra;
        let mut edit = value.extract::<Option<&str>>()?.map(|s| line(s, true));
        if let Some(s) = &edit {
            if s.is_empty() || s.chars().count() > limit {
                return Err(PyValueError::new_err(format!(
                    "текст реплики — от 1 до {limit} знаков"
                )));
            }
            if original.eq(s)? {
                edit = None;
            }
        }
        words.set_item(n.to_string(), edit)?;
    }
    let labels: HashSet<_> = segments
        .iter()
        .filter_map(|s| at(&s, &["speaker"]).and_then(string))
        .collect();
    let unknown = || PyValueError::new_err("такого собеседника нет");
    for (key, value) in names.iter() {
        let label = key.extract::<&str>()?;
        if !labels.contains(label) {
            return Err(unknown());
        }
        let edit = value.extract::<Option<&str>>()?.map(trim);
        if edit.is_some_and(|s| {
            s.is_empty()
                || s.chars().count() > max_name
                || s.chars()
                    .any(|c| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}'))
        }) {
            return Err(PyValueError::new_err(format!(
                "имя — от 1 до {max_name} знаков, одной строкой"
            )));
        }
        renamed.set_item(label, edit.filter(|s| *s != label))?;
    }
    for (key, value) in speakers.iter() {
        let n = index(&key, segments.len())?;
        let original = at(&segments.get_item(n)?, &["speaker"])
            .and_then(string)
            .ok_or_else(unknown)?;
        let edit = value.extract::<Option<&str>>()?;
        if edit.is_some_and(|s| !labels.contains(s)) {
            return Err(unknown());
        }
        assigned.set_item(n.to_string(), edit.filter(|s| *s != original))?;
    }
    Ok(obj!(py,"texts"=>words,"names"=>renamed,"speakers"=>assigned))
}

#[pyfunction]
pub fn transcript_text(segments: &List<'_>) -> PyResult<String> {
    let mut out = String::new();
    for (i, s) in segments.iter().enumerate() {
        if i != 0 {
            out.push(' ');
        }
        out.push_str(s.get_item("text")?.extract()?);
    }
    Ok(out)
}

#[pyfunction]
pub fn apply_edits<'py>(
    segments: &List<'py>,
    edits: &Dict<'py>,
    changes: &Dict<'py>,
    prefix: &str,
    suffix: &str,
) -> PyResult<(List<'py>, bool, String)> {
    let py = segments.py();
    let mut changed = false;
    let mut speakers = false;
    for part in ["texts", "names", "speakers"] {
        let current = edits.as_any().get_item(part)?.cast_into::<PyDict>()?;
        for (k, v) in changes.as_any().get_item(part)?.cast::<PyDict>()?.iter() {
            if !v.is_none() {
                current.set_item(k, v)?;
            } else if current.contains(&k)? {
                current.del_item(k)?;
            }
        }
        if !current.is_empty() {
            changed = true;
            speakers |= part != "texts";
        }
    }
    let rows = edited_segments(py, segments, edits, prefix, suffix)?;
    let count = speakers.then(|| {
        rows.iter()
            .filter_map(|s| at(&s, &["speaker"]).and_then(string))
            .filter(|s| !s.is_empty())
            .collect::<HashSet<_>>()
            .len()
    });
    edits.set_item("speaker_count", count)?;
    let text = transcript_text(&rows)?;
    Ok((rows, changed, text))
}

fn outline(text: &str, interview: bool) -> Vec<Vec<String>> {
    static DECISION: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new("(?i)решил|решен|решён|соглас|определ|утверд|итог|вывод|причин|привел|запрещ|нельзя|decid|agreed|cause").unwrap()
    });
    static TASK: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)обяз|задач|поручи|срок|ответствен|подготов|необходимо|требуется|до \d|deadline|action|must").unwrap()
    });
    static BOUNDARY: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[.!?][\s\x1c-\x1f]+|\n+").unwrap());
    let mut groups = vec![vec![], vec![], vec![]];
    let mut used = [0; 3];
    let mut length = 0;
    let mut seen = HashSet::new();
    let mut start = 0;
    let boundaries = BOUNDARY
        .find_iter(text)
        .map(|m| {
            let end = m.start() + usize::from(!m.as_str().starts_with('\n'));
            (end, m.end())
        })
        .chain([(text.len(), text.len())]);
    for (end, next) in boundaries {
        if length >= 10000 {
            used = [0; 3];
            length = 0;
        }
        let sentence = &text[start..end];
        start = next;
        length += sentence.chars().count();
        let quote = line(sentence, false);
        if quote.is_empty() || seen.contains(&quote) {
            continue;
        }
        let task = if interview {
            quote.ends_with('?')
        } else {
            TASK.is_match(&quote)
        };
        let group = if task {
            2
        } else {
            usize::from(DECISION.is_match(&quote))
        };
        if used[group] >= [3, 8, 8][group] || groups[group].len() >= 100 {
            continue;
        }
        let short = if let Some((i, _)) = quote.char_indices().nth(500) {
            format!("{}…", &quote[..i])
        } else {
            quote.clone()
        };
        groups[group].push(short);
        used[group] += 1;
        seen.insert(quote);
    }
    groups
}

#[pyfunction]
pub fn minutes_outline(py: Python<'_>, text: &str, kind: &str) -> Vec<Vec<String>> {
    py.detach(|| outline(text, kind == "interview"))
}
