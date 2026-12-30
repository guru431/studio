//! Поток ответа модели, запросы перевода, координат и OCR, повторные титры.
use crate::generation::stream_json;
use crate::ocr::{repeated, unwrap_ocr, visible_chars};
use crate::phrases::compact;
use crate::scans::layout_only;
use crate::schema::{at, string};
use crate::text::{decimal, trim, word};
use crate::translation_jobs::translation_answer;
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

static PAGE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^Страница (\d+)\n\n").unwrap());

#[pyfunction]
pub fn scan_sample(text: &str) -> String {
    PAGE.replace_all(text, "").into_owned()
}

#[pyfunction]
pub fn scan_notice(source: &str, pages: &Value<'_>) -> PyResult<(usize, bool)> {
    let present: HashSet<_> = PAGE
        .captures_iter(source)
        .filter_map(|m| decimal(&m[1]))
        .collect();
    let mut count = 0;
    let mut review = false;
    for page in pages.try_iter()? {
        let page = page?;
        if !present.contains(&page.get_item("n")?.extract::<u64>()?) {
            count += 1;
        } else if !page.get_item("state")?.eq("failed")? && page.get_item("detail")?.is_truthy()? {
            count += 1;
            review = true;
        }
    }
    Ok((count, review))
}

#[pyfunction]
pub fn unread_scan(pages: &Value<'_>) -> PyResult<Option<String>> {
    let mut failed = None;
    for page in pages.try_iter()? {
        let page = page?;
        match page.get_item("state")?.extract::<&str>()? {
            "done" | "layer" => return Ok(None),
            "failed" if failed.is_none() => failed = Some(page.get_item("detail")?),
            _ => {}
        }
    }
    Ok(Some(match failed {
        Some(value) if value.is_truthy()? => value.extract()?,
        _ => "текст не найден".to_owned(),
    }))
}

#[pyfunction]
pub fn subtitle_plan<'py>(waiting: &Value<'py>) -> PyResult<(Vec<Value<'py>>, Vec<usize>)> {
    let mut unique = Vec::new();
    let mut lookup = HashMap::new();
    let mut firsts = Vec::new();
    for row in waiting.try_iter()? {
        let row = row?;
        let source = row.get_item("source")?.extract::<String>()?;
        let n = row.get_item("n")?.extract::<usize>()?;
        let first = lookup.entry(source).or_insert_with(|| {
            unique.push(row);
            n
        });
        firsts.push(*first);
    }
    Ok((unique, firsts))
}

fn shorten(mut text: String, budget: usize) -> String {
    static PHRASES: LazyLock<Vec<(Regex, &str, &str)>> = LazyLock::new(|| {
        [
            ("в настоящее время", "сейчас", "Сейчас"),
            ("в связи с тем, что", "потому что", "Потому что"),
            ("для того чтобы", "чтобы", "Чтобы"),
            ("в том случае, если", "если", "Если"),
        ]
        .into_iter()
        .map(|(phrase, lower, upper)| (Regex::new(&format!("(?i){phrase}")).unwrap(), lower, upper))
        .collect()
    });
    for (pattern, lower, upper) in PHRASES.iter() {
        if text.chars().count() <= budget {
            break;
        }
        let mut out = String::new();
        let mut start = 0;
        for m in pattern.find_iter(&text) {
            if text[..m.start()].chars().next_back().is_some_and(word)
                || text[m.end()..].chars().next().is_some_and(word)
            {
                continue;
            }
            out.push_str(&text[start..m.start()]);
            out.push_str(if m.as_str().starts_with(char::is_uppercase) {
                upper
            } else {
                lower
            });
            start = m.end();
        }
        if start > 0 {
            out.push_str(&text[start..]);
            text = out;
        }
    }
    text
}

#[pyfunction]
pub fn subtitle_updates(
    waiting: &Value<'_>,
    firsts: Vec<usize>,
    cached: &Value<'_>,
    lang: &str,
) -> PyResult<Vec<(usize, String, bool)>> {
    let mut updates = Vec::new();
    for (row, first) in waiting.try_iter()?.zip(firsts) {
        let row = row?;
        let n = row.get_item("n")?.extract::<usize>()?;
        let value = cached.get_item(first)?;
        let text = value.extract::<String>()?;
        let info = stream_json(row.py(), row.get_item("box")?.extract()?)?;
        let budget = info.call_method1("get", ("budget",))?;
        let text = if lang == "ru" && budget.is_truthy()? {
            shorten(text, budget.extract()?)
        } else {
            text
        };
        if n != first || !value.eq(&text)? {
            updates.push((n, text, n != first));
        }
    }
    Ok(updates)
}

#[pyfunction]
pub fn glossary_pairs(glossary: &Value<'_>) -> PyResult<Vec<(String, String)>> {
    let mut pairs = Vec::new();
    for pair in glossary.try_iter()? {
        let pair = pair?;
        let term = compact(pair.getattr("term")?.extract()?);
        let value = compact(pair.getattr("translation")?.extract()?);
        if term.is_empty() && value.is_empty() {
            continue;
        }
        if term.is_empty() || value.is_empty() {
            return Err(PyValueError::new_err("у каждого термина нужен перевод"));
        }
        pairs.push((term, value));
    }
    Ok(pairs)
}

#[pyfunction]
pub fn translation_metadata<'py>(
    args: &Dict<'py>,
    auto: &str,
    languages: &Value<'py>,
    maximum: usize,
    normalize: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = args.py();
    let Some(text) = args
        .get_item("text")?
        .filter(|t| t.is_instance_of::<PyString>())
    else {
        return Ok(None);
    };
    if text.len()? > maximum.saturating_mul(2) {
        return Ok(None);
    }
    let value = normalize.call1((text,))?;
    if !value.is_truthy()? || value.len()? > maximum {
        return Ok(None);
    }
    let source = args
        .get_item("source_lang")?
        .or(args.get_item("source_language")?)
        .unwrap_or_else(|| PyString::new(py, auto).into_any());
    let Some(target) = args
        .get_item("target_lang")?
        .or(args.get_item("target_language")?)
    else {
        return Ok(None);
    };
    if !source.is_instance_of::<PyString>()
        || !target.is_instance_of::<PyString>()
        || (!source.eq(auto)? && !languages.contains(&source)?)
        || !languages.contains(&target)?
    {
        return Ok(None);
    }
    Ok(Some(
        obj!(py,"source"=>value,"source_lang"=>source,"target_lang"=>target),
    ))
}

#[pyfunction]
pub fn translation_request<'py>(
    py: Python<'py>,
    model: &str,
    system: &str,
    text: &str,
    temperature: &Value<'py>,
    max_tokens: usize,
    local: bool,
) -> PyResult<Dict<'py>> {
    let messages = vec![
        obj!(py,"role"=>"system","content"=>system),
        obj!(py,"role"=>"user","content"=>text),
    ];
    let body = obj!(py,"model"=>model,"messages"=>messages);
    if local {
        body.set_item("temperature", temperature)?;
        body.set_item("max_tokens", max_tokens)?;
        body.set_item("chat_template_kwargs", obj!(py,"enable_thinking"=>false))?;
    }
    Ok(body)
}

#[pyclass]
#[derive(Default)]
pub struct TranslationStream {
    answer: Vec<Py<PyString>>,
    ending: Option<String>,
}

fn translate_error<'py>(
    py: Python<'py>,
    name: &str,
    message: impl IntoPyObject<'py>,
) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("translate_text")?
            .call_method1(name, (message,))?,
    ))
}

#[pyfunction]
pub(super) fn translation_checked(
    py: Python<'_>,
    answer: &str,
    source: &str,
    context: &str,
) -> PyResult<String> {
    let result = translation_answer(py, answer, source, context)?;
    if result.is_empty() {
        return Err(translate_error(
            py,
            "TranslateError",
            py.import("translate_text")?.getattr("EMPTY")?,
        )?);
    }
    Ok(result)
}

#[pymethods]
impl TranslationStream {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn feed<'py>(
        &mut self,
        py: Python<'py>,
        line: &str,
    ) -> PyResult<Option<Vec<Bound<'py, PyString>>>> {
        let mut pieces = Vec::new();
        let Some(data) = line.strip_prefix("data:").map(trim) else {
            return Ok(Some(pieces));
        };
        if data == "[DONE]" {
            self.ending.get_or_insert_with(|| "stop".to_owned());
            return Ok(None);
        }
        // Сохраняем совместимость с json.loads для нестандартных чисел и escape-последовательностей.
        let event = match stream_json(py, data) {
            Ok(event) => event,
            Err(_) => match py.import("json")?.call_method1("loads", (data,)) {
                Ok(event) => event,
                Err(err) if err.is_instance_of::<PyValueError>(py) => return Ok(Some(pieces)),
                Err(err) => return Err(err),
            },
        };
        if let Some(error) = at(&event, &["error"]).filter(|v| v.is_truthy().unwrap_or_default()) {
            let words = if error.is_instance_of::<PyDict>() {
                error.call_method1("get", ("message",))?
            } else {
                error
            };
            let reason = words.str()?.to_str()?.chars().take(300).collect::<String>();
            return Err(PyValueError::new_err(format!(
                "модель прервала ответ: {reason}"
            )));
        }
        if let Some(choices) =
            at(&event, &["choices"]).filter(|v| v.is_truthy().unwrap_or_default())
        {
            for choice in choices.try_iter()? {
                let choice = choice?;
                if let Some(value) =
                    at(&choice, &["delta", "content"]).and_then(|v| v.cast_into::<PyString>().ok())
                {
                    if value.is_truthy()? {
                        self.answer.push(value.clone().unbind());
                        pieces.push(value);
                    }
                }
                if let Some(end) = at(&choice, &["finish_reason"])
                    .and_then(string)
                    .filter(|v| !v.is_empty())
                {
                    self.ending = Some(end);
                }
            }
        }
        Ok(Some(pieces))
    }

    fn finish<'py>(&self, py: Python<'py>) -> PyResult<Value<'py>> {
        match self.ending.as_deref() {
            Some("stop") => PyString::new(py, "").call_method1("join", (&self.answer,)),
            Some("length") => Err(PyOverflowError::new_err("ответ модели обрезан")),
            None => Err(PyValueError::new_err("модель оборвала ответ")),
            Some(reason) => Err(PyValueError::new_err(format!(
                "модель прервала ответ: {}",
                reason.chars().take(60).collect::<String>()
            ))),
        }
    }

    // Ошибка читателя потока относится к модели. Исключения подписчика, в том числе
    // отмена самого задания, должны пройти через границу без преобразования.
    pub(super) fn receive(&mut self, line: &str, on_delta: &Value<'_>) -> PyResult<bool> {
        let py = on_delta.py();
        let pieces = match self.feed(py, line) {
            Ok(Some(pieces)) => pieces,
            Ok(None) => return Ok(false),
            Err(error) if error.is_instance_of::<PyValueError>(py) => {
                return Err(translate_error(
                    py,
                    "TranslateError",
                    error.value(py).str()?,
                )?);
            }
            Err(error) => return Err(error),
        };
        for piece in pieces {
            on_delta.call1((piece,))?;
        }
        Ok(true)
    }

    pub(super) fn complete(&self, py: Python<'_>, source: &str, context: &str) -> PyResult<String> {
        match self.finish(py) {
            Ok(answer) => translation_checked(py, answer.extract()?, source, context),
            Err(e) if e.is_instance_of::<PyOverflowError>(py) => {
                Err(translate_error(py, "Cut", e.value(py).str()?)?)
            }
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                Err(translate_error(py, "TranslateError", e.value(py).str()?)?)
            }
            Err(e) => Err(e),
        }
    }
}

#[pyfunction]
pub fn scan_request<'py>(
    py: Python<'py>,
    model: &str,
    image: &str,
    prompt: &str,
    max_tokens: usize,
    compact: bool,
) -> PyResult<Dict<'py>> {
    if compact {
        return Ok(obj!(py,"model"=>model,"image"=>image));
    }
    let url = format!("data:image/png;base64,{image}");
    let content = vec![
        obj!(py,"type"=>"image_url","image_url"=>obj!(py,"url"=>url)),
        obj!(py,"type"=>"text","text"=>prompt),
    ];
    let messages = vec![
        obj!(py,"role"=>"system","content"=>""),
        obj!(py,"role"=>"user","content"=>content),
    ];
    Ok(obj!(py,"model"=>model,"temperature"=>0,"max_tokens"=>max_tokens,"messages"=>messages))
}

#[pyfunction]
pub fn scan_response(
    data: &Value<'_>,
    compact: bool,
    markdown: bool,
    empty: &str,
    repeat: &str,
) -> PyResult<(String, Option<String>)> {
    let py = data.py();
    let failed = |msg: &str| Ok((String::new(), Some(msg.to_owned())));
    let (content, finish) = if compact {
        (at(data, &["markdown"]), at(data, &["finish_reason"]))
    } else {
        let Some(choice) = at(data, &["choices"]).and_then(|v| v.get_item(0).ok()) else {
            return failed("ответ шлюза не разбирается");
        };
        let Some(message) = at(&choice, &["message"]).filter(|v| v.is_instance_of::<PyDict>())
        else {
            return failed("ответ шлюза не разбирается");
        };
        (at(&message, &["content"]), at(&choice, &["finish_reason"]))
    };
    let raw = content.and_then(string).unwrap_or_default();
    if layout_only(py, &raw)? {
        return failed("модель вернула разметку без текста");
    }
    let text = unwrap_ocr(&raw, false);
    if markdown && repeated(text) {
        return failed(repeat);
    }
    if finish.is_some_and(|v| v.eq("length").unwrap_or(false)) {
        let partial = if markdown && visible_chars(py, text)? >= 120 {
            text
        } else {
            ""
        };
        return Ok((
            partial.to_owned(),
            Some("ответ модели обрезан — страница слишком плотная".to_owned()),
        ));
    }
    if text.is_empty() {
        return failed(empty);
    }
    Ok((text.to_owned(), None))
}
