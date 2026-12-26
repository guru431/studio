//! Разбиение для TTS и субтитров. Все ограничения заданы в символах.
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;
use std::sync::LazyLock;

pub fn compact(text: &str) -> String {
    text.split(space)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

pub fn sentences(text: &str, newlines: bool) -> impl Iterator<Item = &str> {
    let mut stop = false;
    text.split(move |c: char| {
        let cut = stop && space(c) || newlines && c == '\n';
        stop = matches!(c, '.' | '!' | '?' | '…');
        cut
    })
    .map(trim)
    .filter(|s| !s.is_empty())
}

#[derive(Default)]
struct Parts {
    items: Vec<String>,
    last: usize,
}

impl Parts {
    fn add(&mut self, txt: &str, sep: &str, limit: usize) {
        let size = txt.chars().count();
        if let Some(last) = self
            .items
            .last_mut()
            .filter(|_| self.last + sep.len() + size <= limit)
        {
            last.push_str(sep);
            last.push_str(txt);
            self.last += sep.len() + size;
        } else if size > 0 {
            self.items.push(txt.to_owned());
            self.last = size;
        }
    }

    fn word(&mut self, mut word: &str, width: usize, limit: usize) {
        while let Some((i, _)) = word.char_indices().nth(width) {
            self.items.push(word[..i].to_owned());
            self.last = width;
            word = &word[i..];
        }
        self.add(word, " ", limit);
    }
}

fn check_width(width: usize) -> PyResult<()> {
    if width == 0 {
        return Err(PyValueError::new_err("limit"));
    }
    Ok(())
}

pub fn captions(text: &str, limit: usize, width: usize) -> Vec<String> {
    let limit = limit.min(width);
    let mut result = Parts::default();
    for sentence in sentences(text, false) {
        if sentence.chars().count() <= limit {
            result.add(sentence, " ", limit);
        } else {
            let mut pieces = Parts::default();
            for w in sentence.split(space).filter(|s| !s.is_empty()) {
                pieces.word(w, width, limit);
            }
            for piece in pieces.items {
                result.add(&piece, " ", limit);
            }
        }
    }
    result.items
}

#[pyfunction]
pub fn speech_phrases(text: &str, limit: usize) -> PyResult<Vec<String>> {
    check_width(limit)?;
    let mut out = Parts::default();
    for sentence in sentences(text, true) {
        let sentence = compact(sentence);
        if sentence.chars().count() <= limit {
            out.add(&sentence, " ", limit);
            continue;
        }
        let mut pieces = Parts::default();
        let mut stop = false;
        for chunk in sentence.split(|c: char| {
            let cut = stop && c == ' ';
            stop = matches!(c, ',' | ';' | ':');
            cut
        }) {
            if chunk.chars().count() <= limit {
                pieces.add(chunk, " ", limit);
            } else {
                for w in chunk.split(' ') {
                    pieces.word(w, limit, limit);
                }
            }
        }
        for piece in pieces.items {
            out.add(&piece, " ", limit);
        }
    }
    Ok(out.items)
}

#[pyfunction]
pub fn speech_parts(text: &str, limit: usize) -> PyResult<Vec<String>> {
    static PARAGRAPHS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\n[\s\x1c-\x1f]*\n").unwrap());
    check_width(limit)?;
    let mut out = Parts::default();
    for p in PARAGRAPHS.split(text).map(trim).filter(|s| !s.is_empty()) {
        if p.chars().count() <= limit {
            out.add(p, "\n\n", limit);
            continue;
        }
        for s in sentences(p, true) {
            if s.chars().count() <= limit {
                out.add(s, " ", limit);
            } else {
                for w in s.split(space).filter(|s| !s.is_empty()) {
                    out.word(w, limit, limit);
                }
            }
        }
    }
    Ok(out.items)
}

#[pyfunction]
pub fn speech_language(text: &str) -> &'static str {
    let mut balance = 0isize;
    for c in text.chars() {
        match c {
            'a'..='z' | 'A'..='Z' => balance += 1,
            'а'..='я' | 'А'..='Я' | 'ё' | 'Ё' => balance -= 1,
            _ => {}
        }
    }
    if balance > 0 { "en" } else { "ru" }
}
