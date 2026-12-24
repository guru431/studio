//! Именованные текстовые файлы ответа. Границы блоков даёт CommonMark.
use crate::handoff::mentioned;
use crate::text::{lines_with_ends, space, trim, word};
use pyo3::prelude::*;
use pyo3::types::PyString;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

static FILENAME: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)^[^<>:"/\\|?*\x00-\x1f\x7f-\x9f]{1,160}\.[a-z0-9İı]{1,16}$"#).unwrap()
});
const BINARY: [&str; 12] = [
    "pdf", "docx", "xlsx", "pptx", "png", "jpg", "jpeg", "gif", "webp", "mp3", "mp4", "zip",
];
const TAGS: [&str; 6] = [
    "file",
    "block",
    "studio",
    "studio-block",
    "studio:block",
    "studio:file",
];
type File = (String, Vec<u8>);

fn casefold(py: Python<'_>, s: &str) -> PyResult<String> {
    if s.is_ascii() {
        Ok(s.to_ascii_lowercase())
    } else {
        PyString::new(py, s).call_method0("casefold")?.extract()
    }
}

fn extension(name: &str) -> String {
    name.rsplit('.').next().unwrap_or_default().to_lowercase()
}

#[pyfunction]
pub fn safe_name(name: &str) -> bool {
    !name.starts_with('.') && FILENAME.is_match(name) && !BINARY.contains(&extension(name).as_str())
}

#[pyfunction]
pub fn requested_name(name: &str, requested: &str) -> bool {
    safe_name(name) && mentioned(requested, name, true)
}

#[pyfunction]
pub fn leading_filename(language: &str, line: &str, requested: &str) -> Option<String> {
    let lang = language.to_lowercase();
    let ext = extension(line);
    let ok = if matches!(lang.as_str(), "md" | "markdown") {
        matches!(ext.as_str(), "md" | "markdown")
    } else {
        lang == ext
    };
    (ok && requested_name(line, requested)).then(|| line.to_owned())
}

fn attribute_name(mut attrs: &str) -> Option<&str> {
    static ATTRIBUTE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"^[\s\x1c-\x1f]+([a-z]+)=(?:"([^"<>]*)"|'([^'<>]*)'|([^\s\x1c-\x1f'"<>]+))"#)
            .unwrap()
    });
    let mut name = None;
    while !attrs.is_empty() {
        let c = ATTRIBUTE.captures(attrs)?;
        match &c[1] {
            "name" | "file" | "filename" if name.is_none() => {
                name = (2..=4).find_map(|i| c.get(i)).map(|m| m.as_str());
            }
            "format" | "lang" | "mode" => {}
            _ => return None,
        }
        attrs = &attrs[c.get(0)?.end()..];
    }
    name
}

#[pyfunction]
pub fn alternate_fence(info: &str, requested: &str) -> Option<String> {
    let (label, rest) = info.split_once(' ').unwrap_or((info, ""));
    if let Some(name) = rest.strip_prefix("— ") {
        if !requested_name(rest, requested) {
            return leading_filename(label, trim(name), requested);
        }
    }
    let name = if TAGS.contains(&label) && !rest.is_empty() {
        attribute_name(&info[label.len()..])?
    } else {
        let (lang, name) = info.split_once(':')?;
        if lang.is_empty()
            || !lang
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_+-".contains(&c))
        {
            return None;
        }
        name
    };
    requested_name(name, requested).then(|| name.to_owned())
}

fn tag_char(c: char) -> bool {
    word(c) || matches!(c, '.' | ':' | '-')
}

#[pyfunction]
pub fn wrapped_files(
    py: Python<'_>,
    answer: &str,
    requested: &str,
    maximum: usize,
    byte_limit: usize,
) -> PyResult<Option<Vec<File>>> {
    let Some(prefix) = answer.trim_start_matches(space).strip_prefix('<') else {
        return Ok(None);
    };
    let Some(end) = prefix.find(|c| !tag_char(c)) else {
        return Ok(None);
    };
    let first = &prefix[..end];
    if first.is_empty()
        || !prefix[end..].starts_with(|c| space(c) || c == '>')
        || !TAGS.contains(&first) && !safe_name(first)
    {
        return Ok(None);
    }
    let mut files = vec![];
    let mut seen = HashSet::new();
    let mut lines = lines_with_ends(answer);
    while let Some(line) = lines.next() {
        let line = trim(line);
        if line.is_empty() {
            continue;
        }
        let Some(open) = line.strip_prefix('<').and_then(|s| s.strip_suffix('>')) else {
            return Ok(Some(vec![]));
        };
        if files.len() >= maximum || open.contains(['<', '>']) {
            return Ok(Some(vec![]));
        }
        let (tag, attrs) = open.split_at(open.find(|c| !tag_char(c)).unwrap_or(open.len()));
        let name = if TAGS.contains(&tag) {
            attribute_name(attrs.trim_end_matches(space))
        } else {
            attrs.is_empty().then_some(tag)
        };
        let Some(name) = name.filter(|s| requested_name(s, requested)) else {
            return Ok(Some(vec![]));
        };
        if !seen.insert(casefold(py, name)?) {
            return Ok(Some(vec![]));
        }
        let closing = format!("</{tag}>");
        let mut data = vec![];
        loop {
            let Some(line) = lines.next() else {
                return Ok(Some(vec![]));
            };
            if trim(line) == closing {
                break;
            }
            if data.len() + line.len() > byte_limit {
                return Ok(Some(vec![]));
            }
            data.extend_from_slice(line.as_bytes());
        }
        if data.iter().all(|c| c.is_ascii_whitespace() || *c == 11) {
            return Ok(Some(vec![]));
        }
        files.push((name.to_owned(), data));
    }
    Ok(Some(files))
}

fn named(info: &str, requested: &str, caption: &str) -> Option<String> {
    if let Some(other) = alternate_fence(info, requested) {
        return Some(other);
    }
    let (tag, label) = if let Some((tag, tail)) = info.split_once(space) {
        (Some(tag), tail.trim_start_matches(space))
    } else {
        (None, info)
    };
    let kv = label.split_once('=');
    if tag.is_some_and(|s| TAGS.contains(&s)) && matches!(kv, Some(("name", _))) {
        return None;
    }
    let explicit = matches!(kv, Some(("file" | "filename", _)));
    let mut name = trim(if explicit { kv?.1 } else { label }).trim_matches(['"', '\'']);
    if tag.is_none() && !explicit {
        if !FILENAME.is_match(name) {
            static HEADING: LazyLock<Regex> =
                LazyLock::new(|| Regex::new(r"^#{1,6}[\s\x1c-\x1f]+").unwrap());
            name = trim(caption);
            if let Some(m) = HEADING.find(name) {
                name = &name[m.end()..];
            }
            for marker in ["**", "`"] {
                if name.starts_with(marker) && name.ends_with(marker) {
                    name = if name.len() < 2 * marker.len() {
                        ""
                    } else {
                        trim(&name[marker.len()..name.len() - marker.len()])
                    };
                }
            }
        }
        if !requested_name(name, requested) {
            return None;
        }
    }
    safe_name(name).then(|| name.to_owned())
}

fn web(text: &str) -> Option<&'static str> {
    static HTML: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?is)^(?:<!doctype\s+html\b[^>]*>\s*|<html\b[^>]*>).*?</html\s*>$").unwrap()
    });
    static SVG: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?is)^(?:<\?xml[^?]*\?>\s*)?<svg\b[^>]*(?:/>|>.*?</svg\s*>)$").unwrap()
    });
    let text = trim(text);
    if HTML.is_match(text) {
        Some("index.html")
    } else if SVG.is_match(text) {
        Some("image.svg")
    } else {
        None
    }
}

#[pyfunction]
pub fn answer_files(
    py: Python<'_>,
    answer: &str,
    requested: &str,
    maximum: usize,
    byte_limit: usize,
    parser: &Bound<'_, PyAny>,
) -> PyResult<Vec<File>> {
    let answer = answer.replace("\r\n", "\n").replace('\r', "\n");
    if let Some(files) = wrapped_files(py, &answer, requested, maximum, byte_limit)? {
        return Ok(files);
    }
    if !answer.contains("```") && !answer.contains("~~~") {
        if let Some(name) = web(&answer).filter(|_| answer.len() <= byte_limit) {
            return Ok(vec![(name.to_owned(), answer.into_bytes())]);
        }
        return Ok(vec![]);
    }
    let lines = answer.split('\n').collect::<Vec<_>>();
    let mut inline = HashSet::new();
    let mut fences = vec![];
    let mut explicit = HashSet::new();
    let mut first_lines = HashSet::new();
    let mut delivery = false;
    for token in parser.call_method1("parse", (&answer,))?.try_iter()? {
        let token = token?;
        match token.getattr("type")?.extract::<&str>()? {
            "inline" => {
                let children = token.getattr("children")?;
                if children.is_none() {
                    continue;
                }
                for child in children.try_iter()? {
                    let child = child?;
                    if child.getattr("type")?.eq("code_inline")? {
                        let text = child.getattr("content")?.extract::<String>()?;
                        if FILENAME.is_match(&text) {
                            inline.insert(text);
                        }
                    }
                }
            }
            "fence" => {
                let Some([start, end]) = token.getattr("map")?.extract::<Option<[usize; 2]>>()?
                else {
                    continue;
                };
                let Some(close) = end.checked_sub(1).and_then(|i| lines.get(i)) else {
                    continue;
                };
                let markup = token.getattr("markup")?;
                let markup = markup.extract::<&str>()?;
                let close = trim(close);
                if !close.starts_with(markup) || !close.chars().all(|c| markup.starts_with(c)) {
                    continue;
                }
                let caption = lines[..start.min(lines.len())]
                    .iter()
                    .rev()
                    .find(|s| !trim(s).is_empty())
                    .copied()
                    .unwrap_or("");
                let info = token.getattr("info")?;
                let info = trim(info.extract()?);
                let content = token.getattr("content")?.extract::<String>()?;
                let name = named(info, requested, caption);
                let mut inside = None;
                if let Some(n) = &name {
                    explicit.insert(casefold(py, n)?);
                    delivery |= !trim(&content).is_empty() && requested_name(n, requested);
                } else if let Some(lead) = leading_filename(
                    info,
                    content.split('\n').next().unwrap_or_default(),
                    requested,
                ) {
                    let key = casefold(py, &lead)?;
                    first_lines.insert(key.clone());
                    inside = Some((key, lead));
                }
                fences.push((name, content, inside));
            }
            _ => {}
        }
    }
    delivery |= first_lines.len() >= 2;
    let mut rendered: Vec<File> = vec![];
    let mut index: HashMap<String, usize> = HashMap::new();
    for (mut name, body, inside) in fences {
        let mut content = body.as_str();
        if let Some((_, lead)) = inside.filter(|(k, _)| delivery && !explicit.contains(k)) {
            name = Some(lead);
            content = content.split_once('\n').map_or("", |p| p.1);
        }
        if trim(content).is_empty() || content.len() > byte_limit {
            continue;
        }
        let name = if let Some(name) = name {
            name
        } else {
            let Some(default) = web(content) else {
                continue;
            };
            let mut candidates = inline.iter().filter(|s| {
                if default == "index.html" {
                    matches!(extension(s).as_str(), "html" | "htm")
                } else {
                    extension(s) == "svg"
                }
            });
            let n = match (candidates.next(), candidates.next()) {
                (Some(s), None) => s.as_str(),
                _ => default,
            };
            let mut chosen = n.to_owned();
            if index
                .get(&casefold(py, n)?)
                .is_some_and(|&i| rendered[i].1 != content.as_bytes())
            {
                if let Some((stem, ext)) = n.rsplit_once('.') {
                    for i in 2..=maximum + 1 {
                        chosen = format!("{stem}-{i}.{ext}");
                        if !index.contains_key(&casefold(py, &chosen)?) {
                            break;
                        }
                    }
                }
            }
            chosen
        };
        let key = casefold(py, &name)?;
        let file = (name, content.as_bytes().to_vec());
        if let Some(&i) = index.get(&key) {
            rendered[i] = file;
        } else {
            index.insert(key, rendered.len());
            rendered.push(file);
        }
        if rendered.len() >= maximum {
            break;
        }
    }
    Ok(rendered)
}
