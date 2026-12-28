//! Английские подписи выгрузок из того же каталога, что у страницы.
use jiter::{Jiter, JiterError};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

static SLOT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\{([0-9]*)\}").unwrap());

struct Template {
    pattern: Regex,
    slots: Vec<(usize, bool)>,
    output: String,
}

fn index(digits: &str, next: &mut usize) -> usize {
    if digits.is_empty() {
        let n = *next;
        *next += 1;
        n
    } else {
        digits.parse().unwrap_or(usize::MAX)
    }
}

fn compile(key: &str, verbatim: bool, output: String) -> PyResult<Template> {
    let mut pattern = String::from("(?is)^");
    let mut slots = Vec::new();
    let mut auto = 0;
    let mut previous = 0;
    for m in SLOT.captures_iter(key) {
        let range = m.get(0).unwrap().range();
        let prefix = &key[previous..range.start];
        let named =
            verbatim || prefix.ends_with(['«', '“']) && key[range.end..].starts_with(['»', '”']);
        slots.push((index(&m[1], &mut auto), named));
        pattern.push_str(&regex::escape(prefix));
        pattern.push_str("(.*?)");
        previous = range.end;
    }
    pattern.push_str(&regex::escape(&key[previous..]));
    pattern.push_str(r"\n?$");
    let pattern = Regex::new(&pattern).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(Template {
        pattern,
        slots,
        output,
    })
}

fn capitalized(s: &str) -> String {
    let mut chars = s.chars();
    let Some(c) = chars.next() else {
        return String::new();
    };
    c.to_uppercase().chain(chars).collect()
}

#[pyclass(frozen)]
pub struct EnglishCatalog {
    exact: HashMap<String, String>,
    templates: Vec<Template>,
}

impl EnglishCatalog {
    fn translate(&self, source: &str, depth: usize) -> String {
        if let Some(text) = self.exact.get(source) {
            return text.clone();
        }
        let mut chars = source.chars();
        let Some(first) = chars.next() else {
            return String::new();
        };
        let lower = first.to_lowercase().chain(chars).collect::<String>();
        if let Some(text) = self.exact.get(&lower) {
            return if lower == source {
                text.clone()
            } else {
                capitalized(text)
            };
        }
        if depth > 3 || source.chars().count() > 4096 {
            return source.to_owned();
        }
        for entry in &self.templates {
            let Some(found) = entry.pattern.captures(source) else {
                continue;
            };
            let mut values = HashMap::new();
            for (n, &(slot, named)) in entry.slots.iter().enumerate() {
                let part = &found[n + 1];
                let quoted = part
                    .strip_prefix('«')
                    .and_then(|s| s.strip_suffix('»'))
                    .filter(|s| !s.contains(['«', '»']));
                let value = if named {
                    part.to_owned()
                } else if let Some(s) = quoted {
                    format!("“{}”", self.translate(s, depth + 1))
                } else {
                    self.translate(part, depth + 1)
                };
                values.insert(slot, value);
            }
            let mut auto = 0;
            let out = SLOT.replace_all(&entry.output, |m: &regex::Captures<'_>| {
                let i = index(&m[1], &mut auto);
                values
                    .get(&i)
                    .cloned()
                    .unwrap_or_else(|| format!("{{{i}}}"))
            });
            return if first.is_uppercase() {
                capitalized(&out)
            } else {
                out.into_owned()
            };
        }
        source.to_owned()
    }
}

fn dictionary(source: &str) -> Result<HashMap<String, String>, JiterError> {
    let mut parser = Jiter::new(source.as_bytes());
    let mut table = HashMap::new();
    let mut field = parser.next_object()?;
    while let Some(key) = field {
        let key = key.to_owned();
        table.insert(key, parser.next_str()?.to_owned());
        field = parser.next_key()?;
    }
    Ok(table)
}

fn strings(source: &str) -> Result<Vec<String>, JiterError> {
    let mut parser = Jiter::new(source.as_bytes());
    let mut values = Vec::new();
    let mut next = parser.next_array()?;
    while next.is_some() {
        values.push(parser.next_str()?.to_owned());
        next = parser.array_step()?;
    }
    Ok(values)
}

#[pymethods]
impl EnglishCatalog {
    #[staticmethod]
    fn from_source(py: Python<'_>, source: &str) -> PyResult<Self> {
        // Only consume the JSON prefix of each frozen JS value, never evaluate the script.
        py.detach(|| {
            let error =
                || PyValueError::new_err("en.js должен содержать три словаря StudioEnglish");
            let mut chunks = source.split("Object.freeze(").skip(1);
            let mut chunk = || chunks.next().ok_or_else(error);
            let exact = dictionary(chunk()?).map_err(|_| error())?;
            let keys = strings(chunk()?).map_err(|_| error())?;
            let verbatim = strings(chunk()?).map_err(|_| error())?;
            Self::new(exact, keys, verbatim)
        })
    }

    #[new]
    fn new(
        exact: HashMap<String, String>,
        keys: Vec<String>,
        verbatim: Vec<String>,
    ) -> PyResult<Self> {
        let verbatim = verbatim.into_iter().collect::<HashSet<_>>();
        let mut templates = Vec::with_capacity(keys.len());
        for key in keys {
            let output = exact
                .get(&key)
                .ok_or_else(|| PyValueError::new_err("missing translation"))?;
            templates.push(compile(&key, verbatim.contains(&key), output.clone())?);
        }
        Ok(Self { exact, templates })
    }

    #[pyo3(signature=(source,depth=0))]
    fn message<'py>(&self, source: &Bound<'py, PyString>, depth: usize) -> Bound<'py, PyString> {
        match source.to_str() {
            Ok(s) => PyString::new(source.py(), &self.translate(s, depth)),
            Err(_) => source.clone(),
        }
    }
}
