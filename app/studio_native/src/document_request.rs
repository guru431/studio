//! Формат и имя вложения должны следовать из запроса текущего хода.
use crate::text::{lines, space, word};
use pyo3::prelude::*;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

fn standalone<'a>(pattern: &Regex, s: &'a str) -> Option<regex::Match<'a>> {
    pattern.find_iter(s).find(|m| {
        !s[..m.start()].chars().next_back().is_some_and(word)
            && !s[m.end()..].chars().next().is_some_and(word)
    })
}

#[pyfunction]
pub fn document_formats(text: &str) -> HashSet<&'static str> {
    static DOC: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)docx?|word|ворд[\p{L}\p{N}_]*").unwrap());
    static PDF: LazyLock<Regex> = LazyLock::new(|| Regex::new("(?i)pdf|пдф").unwrap());
    static INTENT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
            r"(?i)сделай(?:те)?|создай(?:те)?|подготовь(?:те)?|сохрани(?:те)?|оформи(?:те)?|",
            r"выгрузи(?:те)?|экспортируй(?:те)?|преобразуй(?:те)?|переведи(?:те)?|нужен|нужна|",
            r"create|make|prepare|generate|save|export|convert|output|в формате|формат|format"
        ))
        .unwrap()
    });
    static DENY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)без|without|не[\s\x1c-\x1f]+(?:надо|нужен|нужна|делай|создавай|сохраняй)")
            .unwrap()
    });
    static TO: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)(?:в|as|to)[\s\x1c-\x1f]+$").unwrap());
    let mut found = HashSet::new();
    for line in lines(text) {
        let s = line.trim_matches([' ', '\x60', '.', '!', '?']);
        for (kind, pattern) in [("docx", &*DOC), ("pdf", &*PDF)] {
            let Some(m) = standalone(pattern, s) else {
                continue;
            };
            let prefix = &s[..m.start()];
            if standalone(&DENY, prefix).is_none()
                && (m.as_str() == s
                    || standalone(&INTENT, s).is_some()
                    || standalone(&TO, prefix).is_some())
            {
                found.insert(kind);
            }
        }
        if found.len() == 2 {
            break;
        }
    }
    found
}

fn invalid(c: char) -> bool {
    matches!(
        c,
        '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*' | '\0'
            ..='\x1f' | '\x7f' | '\u{fffe}' | '\u{ffff}'
    )
}

fn terminator(rest: &str) -> bool {
    let mut chars = rest.chars();
    match chars.next() {
        None | Some(',' | ';' | '!' | '?' | ')') => true,
        Some('.') => chars.next().is_none_or(space),
        Some(c) => space(c),
    }
}

#[pyfunction]
pub fn document_names(text: &str) -> HashMap<String, String> {
    static EXPLICIT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
        r"(?i)(?:имя файла|назови файл|под именем|сохрани как|filename|save as|file named)[\s\x1c-\x1f]*[:=]?[\s\x1c-\x1f]*",
        r#"(?:«([^«»\r\n]+)»|"([^"\r\n]+)"|\x60([^\x60\r\n]+)\x60|([\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)*\.(?:docx|pdf)))"#
    )).unwrap()
    });
    static NEG: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)(?:не|not|never|don't)[\s\x1c-\x1f]+$").unwrap());
    let mut unique: HashMap<String, HashSet<String>> = HashMap::new();
    for captures in EXPLICIT.captures_iter(text) {
        let m = captures.get(0).expect("matched");
        let before = &text[..m.start()];
        if before.chars().next_back().is_some_and(word)
            || !terminator(&text[m.end()..])
            || standalone(&NEG, before).is_some()
        {
            continue;
        }
        let Some(name) = captures.iter().skip(1).flatten().next() else {
            continue;
        };
        let name = name.as_str();
        let Some((stem, ext)) = name.rsplit_once('.') else {
            continue;
        };
        let ext = ext.to_ascii_lowercase();
        if matches!(ext.as_str(), "docx" | "pdf")
            && !stem.is_empty()
            && stem.trim_matches([' ', '.']) == stem
            && stem.chars().count() <= 120
            && !name.contains(invalid)
        {
            unique.entry(ext).or_default().insert(stem.into());
        }
    }
    unique
        .into_iter()
        .filter(|(_, names)| names.len() == 1)
        .filter_map(|(ext, names)| Some((ext, names.into_iter().next()?)))
        .collect()
}

#[pyfunction]
pub fn document_title(filename: &str) -> String {
    let clean = filename.replace(invalid, "_");
    let name = clean.trim_matches([' ', '.']);
    let stem = match name.rsplit_once('.') {
        Some((base, ext))
            if ext.eq_ignore_ascii_case("pdf") || ext.eq_ignore_ascii_case("docx") =>
        {
            base.trim_matches([' ', '.'])
        }
        _ => name,
    };
    if stem.is_empty() {
        "Документ".into()
    } else {
        stem.into()
    }
}
