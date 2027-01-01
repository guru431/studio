//! Снимки чатов, страницы сканов и расшифровки для выгрузок на языке пользователя.
use crate::phrases::compact;
use crate::schema::{at, is, items, string};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Parts = Vec<(&'static str, String)>;

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

fn plain(v: Value<'_>) -> PyResult<String> {
    if let Ok(s) = v.extract::<String>() {
        return Ok(s);
    }
    crate::agent_json::json_encode(&v, false, true, false, None, Some(2))?.extract()
}

fn fenced(text: &str) -> String {
    let longest = text
        .split(|c| c != '\x60')
        .map(str::len)
        .max()
        .unwrap_or_default();
    let fence = "\x60".repeat(3.max(longest + 1));
    format!("{fence}\n{text}\n{fence}")
}

fn literal(body: &str) -> String {
    static START: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^( {0,3})(?:(\d{1,9})[.)]|[#>+\-*=_~\x60|<])").unwrap());
    let text = body.replace("\r\n", "\n").replace('\r', "\n");
    let mut lines = text.split('\n').peekable();
    let mut out = String::with_capacity(text.len());
    while let Some(line) = lines.next() {
        if let Some(prefix) = START.captures(line) {
            let i = prefix
                .get(2)
                .unwrap_or_else(|| prefix.get(1).unwrap())
                .end();
            out.push_str(&line[..i]);
            out.push('\\');
            out.push_str(&line[i..]);
        } else {
            out.push_str(line);
        }
        if let Some(next) = lines.peek() {
            if !trim(line).is_empty() && !trim(next).is_empty() {
                out.push_str("  ");
            }
            out.push('\n');
        }
    }
    out
}

fn inline(text: &str) -> String {
    let mut out = String::new();
    for c in compact(text).chars() {
        if "\\\x60*_[]<>#|~!".contains(c) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

fn truth<'py>(row: &Value<'py>, key: &str) -> Option<Value<'py>> {
    at(row, &[key]).filter(|v| v.is_truthy().unwrap_or_default())
}

fn link(row: &Value<'_>, enabled: bool) -> PyResult<String> {
    static URL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^https?://[^\s\x1c-\x1f<>]+$").unwrap());
    let url = truth(row, "url");
    let words = inline(
        &truth(row, "title")
            .or_else(|| url.clone())
            .map(plain)
            .transpose()?
            .unwrap_or_default(),
    );
    if let Some(s) = url.and_then(string).filter(|s| enabled && URL.is_match(s)) {
        return Ok(format!("[{words}](<{s}>)"));
    }
    Ok(words)
}

struct Labels<'a, 'py> {
    lang: &'a str,
    english: &'a Bound<'py, PyDict>,
    server_word: &'a Value<'py>,
}

impl Labels<'_, '_> {
    fn word(&self, key: &str) -> PyResult<String> {
        if self.lang == "en" {
            self.english.as_any().get_item(key)?.extract()
        } else {
            Ok(key.to_owned())
        }
    }
    fn format(&self, key: &str, v: &str) -> PyResult<String> {
        Ok(self.word(key)?.replacen("{}", v, 1))
    }
    fn system(&self, v: Value<'_>) -> PyResult<String> {
        if self.lang == "en" && v.is_instance_of::<pyo3::types::PyString>() {
            self.server_word.call1((v, self.lang))?.extract()
        } else {
            plain(v)
        }
    }

    fn turn(&self, row: &Value<'_>) -> PyResult<(String, String)> {
        static LABEL: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"^Собеседник (\d+)$").unwrap());
        let mut speaker = truth(row, "speaker")
            .map(|v| v.extract::<String>())
            .transpose()?
            .unwrap_or_default();
        if let Some(found) = LABEL.captures(&speaker) {
            if row.call_method1("get", ("label",))?.eq(&speaker)? {
                speaker = self.format("Собеседник {}", &found[1])?;
            }
        }
        let text = row.get_item("text")?;
        let text = if truth(row, "system").is_some() {
            self.system(text)?
        } else {
            text.extract()?
        };
        Ok((speaker, text))
    }

    fn transcript(&self, segments: &Value<'_>) -> PyResult<Vec<(String, String)>> {
        let mut turns = Vec::new();
        for row in segments.try_iter()? {
            let row = row?;
            let (speaker, text) = self.turn(&row)?;
            let stamp = transcript_stamp(&row.get_item("start")?)?;
            let header = if speaker.is_empty() {
                stamp
            } else {
                format!("{speaker} · {stamp}")
            };
            turns.push((header, text));
        }
        Ok(turns)
    }

    fn sources(&self, steps: &[Value<'_>]) -> PyResult<String> {
        let mut links = 0;
        let mut called = 0;
        let mut body = String::new();
        for row in steps {
            let error = truth(row, "error");
            let kind = at(row, &["kind"]).and_then(string).unwrap_or_default();
            if truth(row, "auto").is_none() {
                called += 1;
            }
            if kind != "search" && truth(row, "url").is_some() && error.is_none() {
                links += 1;
            }
            let mut children = String::new();
            body.push_str("\n- ");
            match kind.as_str() {
                "search" => {
                    let title = if let Some(query) = truth(row, "query") {
                        self.format("Поиск: «{}»", &inline(&plain(query)?))?
                    } else {
                        self.word("Поиск")?
                    };
                    body.push_str(&title);
                    for result in items(at(row, &["results"])) {
                        links += 1;
                        if !result.is_instance_of::<PyDict>() {
                            continue;
                        }
                        write!(children, "\n  - {}", link(&result, true)?).unwrap();
                        if let Some(date) = truth(&result, "published") {
                            write!(children, " · {}", inline(&plain(date)?)).unwrap();
                        }
                    }
                }
                "page" | "youtube" => {
                    let target = link(row, error.is_none())?;
                    let title = if kind == "page" {
                        self.format("Страница: {}", &target)?
                    } else {
                        self.format("Ролик: {}", &target)?
                    };
                    body.push_str(&title);
                    if kind == "youtube" {
                        details(&mut body, row, &["channel", "lang"])?;
                    }
                }
                "mcp" => {
                    body.push_str("MCP");
                    details(&mut body, row, &["server", "tool"])?;
                    for f in items(at(row, &["files"])) {
                        if let Some(name) = truth(&f, "name") {
                            write!(children, "\n  - {}", inline(&plain(name)?)).unwrap();
                        }
                    }
                }
                "part" => {
                    let title = truth(row, "title")
                        .map(plain)
                        .transpose()?
                        .unwrap_or_default();
                    body.push_str(&self.format("Часть: {}", &inline(&title))?);
                }
                "knowledge" => {
                    body.push_str(&self.word("Знания")?);
                    let names: Vec<_> = items(at(row, &["sources"]))
                        .filter_map(string)
                        .map(|s| inline(&s))
                        .collect();
                    if !names.is_empty() {
                        write!(body, " · {}", names.join(", ")).unwrap();
                    }
                }
                _ => body.push_str(&self.word("Инструмент")?),
            }
            if let Some(v) = error.or_else(|| {
                at(row, &["note"]).filter(|v| v.is_instance_of::<pyo3::types::PyString>())
            }) {
                write!(body, " — {}", inline(&self.system(v)?)).unwrap();
            }
            body.push_str(&children);
        }
        let title = if links > 0 {
            self.format("Источники ({})", &links.to_string())?
        } else if called > 0 {
            self.format("Вызовы инструментов ({})", &called.to_string())?
        } else {
            self.word("Знания")?
        };
        Ok(format!("### {title}\n{body}"))
    }

    fn message(&self, parts: &mut Parts, msg: &Value<'_>) -> PyResult<()> {
        let user = is(msg, &["role"], "user");
        let role = if user {
            self.word("Пользователь")?
        } else {
            self.word("Помощник")?
        };
        parts.push(("md", format!("## {role}")));
        if let Some(skill) = truth(msg, "skill").and_then(string) {
            parts.push(("plain", self.format("Навык: {}", &skill)?));
        }
        if let Some(text) = truth(msg, "text") {
            parts.push((if user { "plain" } else { "md" }, text.extract()?));
        }
        if is(msg, &["status"], "streaming") {
            parts.push(("md", format!("*{}*", self.word("(ответ не дописан)")?)));
        }
        if let Some(error) = truth(msg, "error") {
            parts.push(("plain", self.format("Ошибка: {}", &self.system(error)?)?));
        }
        let tools: Vec<_> = items(at(msg, &["tools"]))
            .filter(|v| v.is_instance_of::<PyDict>())
            .collect();
        if !tools.is_empty() {
            parts.push(("md", self.sources(&tools)?));
        }
        for step in items(at(msg, &["steps"])) {
            let name = if let Some(v) = truth(&step, "name") {
                plain(v)?
            } else if let Some(v) = truth(&step, "tool") {
                self.system(v)?
            } else {
                self.word("Команда")?
            };
            parts.push(("md", format!("### {}", escape(&name))));
            if let Some(input) = at(&step, &["input"]) {
                parts.push(("md", fenced(&plain(input)?)));
            }
            parts.push((
                "md",
                fenced(
                    &at(&step, &["text"])
                        .map(plain)
                        .transpose()?
                        .unwrap_or_default(),
                ),
            ));
        }
        if let Some(v) = truth(msg, "reasoning") {
            parts.push(("md", format!("### {}", self.word("Рассуждение")?)));
            parts.push(("md", fenced(&plain(v)?)));
        }
        for item in items(at(msg, &["attachments"])).chain(items(at(msg, &["images"]))) {
            let name = match at(&item, &["name"]) {
                Some(v) => plain(v)?,
                None => self.word("Файл")?,
            };
            parts.push(("md", self.format("Вложение: {}", &escape(&name))?));
        }
        for name in items(at(msg, &["files"])) {
            parts.push(("md", self.format("Вложение: {}", &escape(&plain(name)?))?));
        }
        Ok(())
    }
}

fn details(out: &mut String, row: &Value<'_>, keys: &[&str]) -> PyResult<()> {
    for key in keys {
        if let Some(v) = truth(row, key) {
            write!(out, " · {}", inline(&plain(v)?)).unwrap();
        }
    }
    Ok(())
}

/// мм:сс, с часом — ч:мм:сс.
#[pyfunction]
pub fn transcript_stamp(seconds: &Value<'_>) -> PyResult<String> {
    let n = seconds
        .py()
        .get_type::<pyo3::types::PyInt>()
        .call1((seconds,))?;
    if n.lt(0)? {
        return Ok("00:00".to_owned());
    }
    let (h, rest) = n
        .call_method1("__divmod__", (3600,))?
        .extract::<(Value<'_>, u32)>()?;
    let time = format!("{:02}:{:02}", rest / 60, rest % 60);
    Ok(if h.is_truthy()? {
        format!("{}:{time}", h.str()?)
    } else {
        time
    })
}

#[pyfunction]
pub fn transcript_txt<'py>(
    segments: &Value<'py>,
    lang: &str,
    english: &Bound<'py, PyDict>,
    server_word: &Value<'py>,
) -> PyResult<String> {
    let labels = Labels {
        lang,
        english,
        server_word,
    };
    let mut out = String::new();
    for (header, text) in labels.transcript(segments)? {
        if !out.is_empty() {
            out.push('\n');
        }
        writeln!(out, "{header}\n{text}").unwrap();
    }
    Ok(out)
}

#[pyfunction]
pub fn transcript_word<'py>(
    segments: &Value<'py>,
    title: &str,
    lang: &str,
    english: &Bound<'py, PyDict>,
    server_word: &Value<'py>,
) -> PyResult<(String, String)> {
    let labels = Labels {
        lang,
        english,
        server_word,
    };
    Ok(crate::word::word_transcript(
        title,
        labels.transcript(segments)?,
    ))
}

#[pyfunction]
pub fn transcript_captions<'py>(
    segments: &Value<'py>,
    raw: &Value<'py>,
    limits: (f64, usize),
    lang: &str,
    english: &Bound<'py, PyDict>,
    server_word: &Value<'py>,
) -> PyResult<String> {
    let labels = Labels {
        lang,
        english,
        server_word,
    };
    let mut turns = Vec::new();
    for row in segments.try_iter()? {
        let row = row?;
        let (speaker, text) = labels.turn(&row)?;
        turns.push((
            row.get_item("start")?.extract()?,
            row.get_item("end")?.extract()?,
            speaker,
            text,
            truth(&row, "edited").is_some(),
            truth(&row, "system").is_some(),
        ));
    }
    crate::subtitles::transcript_srt(turns, raw, limits.0, limits.1)
}

pub(super) fn translation_heads(py: Python<'_>, lang: &str) -> PyResult<[String; 2]> {
    let exports = py.import("exports")?;
    let english = exports.getattr("ENGLISH")?;
    let labels = Labels {
        lang,
        english: english.cast()?,
        server_word: &exports.getattr("server_word")?,
    };
    Ok([labels.word("Исходник")?, labels.word("Перевод")?])
}

pub(super) fn table_heading(py: Python<'_>, lang: &str) -> PyResult<String> {
    let exports = py.import("exports")?;
    let english = exports.getattr("ENGLISH")?;
    let labels = Labels {
        lang,
        english: english.cast()?,
        server_word: &exports.getattr("server_word")?,
    };
    labels.word("Таблица {}")
}

#[pyfunction]
pub fn scan_sections<'py>(
    pages: &Value<'py>,
    lang: &str,
    english: &Bound<'py, PyDict>,
    server_word: &Value<'py>,
) -> PyResult<Vec<(String, String, bool)>> {
    let labels = Labels {
        lang,
        english,
        server_word,
    };
    let mut sections = Vec::new();
    for page in pages.try_iter()? {
        let page = page?;
        let title = labels.format("Страница {}", page.get_item("n")?.str()?.to_str()?)?;
        let state = page.get_item("state")?;
        let ready = state.eq("done")? || state.eq("layer")?;
        let text = if ready {
            let value = page.get_item("text")?;
            if value.is_truthy()? {
                value.str()?.extract()?
            } else {
                String::new()
            }
        } else if state.eq("blank")? {
            labels.word("[пустая страница]")?
        } else {
            let detail = page.get_item("detail")?;
            if detail.is_truthy()? {
                labels.format("[не распознана: {}]", &labels.system(detail)?)?
            } else {
                labels.word("[не распознана]")?
            }
        };
        sections.push((title, text, ready));
    }
    Ok(sections)
}

#[pyfunction]
pub fn export_parts<'py>(
    snapshot: &Bound<'py, PyDict>,
    lang: &str,
    english: &Bound<'py, PyDict>,
    server_word: &Value<'py>,
) -> PyResult<Parts> {
    let labels = Labels {
        lang,
        english,
        server_word,
    };
    let mut title = compact(snapshot.as_any().get_item("title")?.extract()?);
    if title.is_empty() {
        title = labels.word("Чат")?;
    }
    let mut parts = vec![("md", format!("# {}", escape(&title)))];
    for msg in items(snapshot.get_item("messages")?) {
        labels.message(&mut parts, &msg)?;
    }
    Ok(parts)
}

#[pyfunction]
pub fn chat_markdown(py: Python<'_>, parts: Vec<(String, String)>) -> String {
    py.detach(|| render_markdown(parts))
}

pub(super) fn render_markdown(parts: Vec<(impl AsRef<str>, String)>) -> String {
    let mut out = String::new();
    for (i, (kind, text)) in parts.into_iter().enumerate() {
        if i > 0 {
            out.push_str("\n\n");
        }
        if kind.as_ref() == "md" {
            out.push_str(&text);
        } else {
            out.push_str(&literal(&text));
        }
    }
    out.push('\n');
    out
}
