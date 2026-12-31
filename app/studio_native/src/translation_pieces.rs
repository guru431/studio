//! Контекст фрагментов MCP и повторов, выбор языка, выдача и параметры выгрузки.
use crate::layout::{spot_blocks, spot_lines};
use crate::text::{
    language_code, repeats, split_translation, translation_tail, trim, without_echo,
};
use crate::translation_delivery::{translation_instructions, translation_mcp_answer};
use crate::translation_io::{glossary_pairs, scan_sample};
use crate::translation_jobs::{translation_mcp, translation_normalize, translation_values};
use pyo3::exceptions::{PyIndexError, PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[derive(PartialEq)]
enum Mode {
    Cut,
    Instructions,
    Plain,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct TranslationPieces {
    pieces: Vec<(String, String)>,
    index: usize,
    context: String,
    mode: Mode,
    limit: usize,
    count: usize,
    #[pyo3(get)]
    pub(super) text: String,
}

#[pymethods]
impl TranslationPieces {
    #[staticmethod]
    pub(super) fn cut(
        py: Python<'_>,
        text: &str,
        context: String,
        limit: usize,
        count: usize,
    ) -> PyResult<Self> {
        let pieces = split_translation(py, text, (text.chars().count() / 2).max(1))?;
        Ok(Self {
            pieces,
            index: 0,
            context,
            mode: Mode::Cut,
            limit,
            count,
            text: String::new(),
        })
    }

    #[staticmethod]
    fn tool(
        pieces: Vec<(String, String)>,
        context: String,
        allow: bool,
        limit: usize,
        count: usize,
    ) -> Self {
        let mode = if allow {
            Mode::Instructions
        } else {
            Mode::Plain
        };
        Self {
            pieces,
            index: 0,
            context,
            mode,
            limit,
            count,
            text: String::new(),
        }
    }

    pub(super) fn current(&self) -> Option<(&str, Option<&str>)> {
        let (piece, _) = self.pieces.get(self.index)?;
        Some((piece, (self.mode != Mode::Plain).then_some(&self.context)))
    }

    pub(super) fn append(&mut self, py: Python<'_>, answer: &str) -> PyResult<bool> {
        let (piece, sep) = self
            .pieces
            .get(self.index)
            .ok_or_else(|| PyValueError::new_err("parts"))?;
        let normalized;
        let answer = if self.mode == Mode::Cut {
            answer
        } else {
            let answer = trim(answer);
            if answer.is_empty() {
                return Ok(false);
            }
            normalized = py
                .import("unicodedata")?
                .call_method1("normalize", ("NFC", answer))?;
            let answer = normalized.extract::<&str>()?;
            if self.mode == Mode::Instructions {
                without_echo(answer, &self.context)
            } else {
                answer
            }
        };
        self.text.push_str(answer);
        self.text.push_str(sep);
        self.index += 1;
        if self.mode != Mode::Plain {
            if let Some((following, _)) = self.pieces.get(self.index) {
                self.context = if repeats(piece, following) {
                    String::new()
                } else {
                    translation_tail(answer, self.limit, self.count)
                };
            }
        }
        Ok(true)
    }

    #[staticmethod]
    pub(super) fn for_tool<'py>(
        text: &str,
        context: String,
        tool: &Value<'py>,
        arguments: &Dict<'py>,
        settings: &Value<'py>,
    ) -> PyResult<(Self, Value<'py>)> {
        let py = tool.py();
        let props = tool
            .get_item("schema")?
            .call_method1("get", ("properties", PyDict::new(py)))?;
        let (pieces, allow, user) = match translation_mcp(text, props.cast()?, arguments) {
            Err(error) if error.is_instance_of::<PyValueError>(py) => {
                return Err(PyErr::from_value(
                    settings.call_method1("TranslateError", (error.value(py).str()?,))?,
                ));
            }
            other => other?,
        };
        let limit = settings.getattr("CONTEXT_CHARS")?.extract()?;
        let count = settings.getattr("CONTEXT_SENTENCES")?.extract()?;
        Ok((Self::tool(pieces, context, allow, limit, count), user))
    }

    pub(super) fn values<'py>(
        &self,
        job: &Value<'py>,
        origin: &str,
        lang: &str,
        user: &Value<'py>,
        rules: &Value<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let Some((piece, context)) = self.current() else {
            return Ok(None);
        };
        let arguments = job.getattr("mcp_source")?.get_item("arguments")?;
        let extra = translation_instructions(
            PyString::new(job.py(), piece).as_any(),
            &job.getattr("glossary")?,
            context,
            job.getattr("tone")?.extract()?,
            false,
            rules.extract()?,
        )?;
        translation_values(arguments.cast()?, piece, origin, lang, user, &extra).map(Some)
    }

    pub(super) fn accept_tool(&mut self, result: &Value<'_>, settings: &Value<'_>) -> PyResult<()> {
        if self.append(result.py(), &translation_mcp_answer(result)?)? {
            return Ok(());
        }
        Err(PyErr::from_value(settings.call_method1(
            "TranslateError",
            (settings.getattr("EMPTY")?,),
        )?))
    }
}

#[pyfunction]
pub(super) fn translation_detected(
    body: &Value<'_>,
    langs: &Value<'_>,
) -> PyResult<Option<String>> {
    let py = body.py();
    let content = body
        .get_item("choices")
        .and_then(|v| v.get_item(0))
        .and_then(|v| v.get_item("message"))
        .and_then(|v| v.get_item("content"));
    match content {
        Err(e)
            if e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyIndexError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
        Ok(s) if s.is_instance_of::<PyString>() => {
            language_code(s.call_method0("lower")?.extract()?, langs)
        }
        _ => Ok(None),
    }
}

#[pyfunction]
pub(super) fn translation_direction(
    row: &Value<'_>,
    auto: &str,
    connected: bool,
) -> PyResult<(String, Option<String>)> {
    let mut origin = row.get_item("source_lang")?.extract::<String>()?;
    if origin == auto {
        let detected = row.get_item("detected_lang")?;
        if detected.is_none() && row.get_item("result_lang")?.is_none() && connected {
            let source = row.get_item("source")?;
            let sample = if row.get_item("scan_id")?.is_none() {
                source.extract()?
            } else {
                scan_sample(source.extract()?)
            };
            return Ok((origin, Some(sample)));
        }
        if detected.is_truthy()? {
            origin = detected.extract()?
        }
    }
    Ok((origin, None))
}

#[pyfunction]
pub(crate) fn translation_prompt(
    source: &str,
    target: &str,
    langs: &Dict<'_>,
    default: &str,
    render: &Value<'_>,
    additions: &str,
) -> PyResult<String> {
    let origin = if let Some(language) = langs.get_item(source)? {
        format!("from {}", language.get_item(1)?.extract::<&str>()?)
    } else {
        "from its original language".to_string()
    };
    let name = langs.as_any().get_item(target)?.get_item(1)?;
    let lang = name.extract::<&str>()?;
    let kwargs = obj!(langs.py(),"source"=>&origin,"lang"=>lang);
    let custom = render.call(("translate_text",), Some(&kwargs))?;
    let mut prompt = if custom.is_truthy()? {
        custom.extract::<String>()?
    } else {
        default
            .replace("{source}", &origin)
            .replace("{target}", lang)
    };
    if !additions.is_empty() {
        prompt.push('\n');
        prompt.push_str(additions)
    }
    Ok(prompt)
}

#[pyfunction]
pub(super) fn translation_export(
    row: &Value<'_>,
    stem: &str,
    fmt: &str,
    suffix: &str,
    auto: &str,
    rtl: &Value<'_>,
) -> PyResult<(String, bool, (bool, bool))> {
    let language = |key: &str, fallback: &str| -> PyResult<String> {
        let lang = row.get_item(key)?;
        if lang.is_truthy()? {
            lang.extract()
        } else {
            row.get_item(fallback)?.extract()
        }
    };
    let mut target = language("result_lang", "target_lang")?;
    let mut origin = language("detected_lang", "source_lang")?;
    if origin == auto {
        origin = "und".to_string()
    }
    let name = match fmt {
        "layout" | "bilingual_srt" => {
            if !row.get_item("has_layout")?.is_truthy()?
                || !row.get_item("state")?.eq("done")?
                || !row.get_item("source_media_id")?.is_truthy()?
            {
                return Err(PyValueError::new_err((
                    409,
                    "нет готового перевода с макетом",
                )));
            }
            if fmt == "bilingual_srt" {
                if suffix != ".srt" {
                    return Err(PyValueError::new_err((422, "ожидаются субтитры SRT")));
                }
                target = format!("dual-{target}");
            }
            format!("{stem}.{target}{suffix}")
        }
        "bilingual" => format!("{stem}.{origin}-{target}.docx"),
        _ => format!("{stem}.{target}.{fmt}"),
    };
    Ok((
        name,
        !row.get_item("scan_id")?.is_none(),
        (rtl.contains(origin)?, rtl.contains(target)?),
    ))
}

#[pyfunction]
pub(super) fn translation_detail<'py>(
    row: &Value<'py>,
    out: &Dict<'py>,
    parts: &Value<'py>,
    job: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let result = out.copy()?;
    result.set_item("connection_id", row.get_item("connection_id")?)?;
    result.set_item("media_id", row.get_item("source_media_id")?)?;
    result.set_item("scan_id", row.get_item("scan_id")?)?;
    if !job.is_none() && row.get_item("state")?.eq("working")? {
        result.set_item("live", job.getattr("live")?)?
    } else {
        result.set_item("live", "")?
    }
    result.set_item("parts", parts)?;
    Ok(result)
}

#[pyfunction]
pub(super) fn translation_layout(kind: &str, scanned: bool, suffix: &str, requested: bool) -> bool {
    kind == "file"
        && !scanned
        && (matches!(suffix, ".srt" | ".xlsx" | ".xlsm" | ".pptx")
            || requested && matches!(suffix, ".pdf" | ".docx"))
}

#[pyfunction]
pub(crate) fn translation_blocks<'py>(
    py: Python<'py>,
    content: &str,
    scale: u32,
    gap: f64,
    heights: f64,
) -> PyResult<Vec<Dict<'py>>> {
    let rows = spot_lines(content, scale)
        .into_iter()
        .map(|(s, (a, b, c, d))| (s, (a as i32, b as i32, c as i32, d as i32)))
        .collect();
    spot_blocks(rows, gap, heights)
        .into_iter()
        .map(|(s, (a, b, c, d))| Ok(obj!(py,"source"=>s,"box"=>vec![a,b,c,d])))
        .collect()
}

#[pyfunction]
pub(super) fn translation_text_input<'py>(
    py: Python<'py>,
    text: &str,
    maximum: usize,
) -> PyResult<Value<'py>> {
    let text = translation_normalize(py, text)?;
    if !text.is_truthy()? {
        return Err(PyValueError::new_err("empty"));
    }
    if text.len()? > maximum {
        return Err(PyValueError::new_err("too_long"));
    }
    Ok(text)
}

#[pyfunction]
pub(super) fn translation_preview_ids<'py>(rows: &Value<'py>) -> PyResult<Vec<Value<'py>>> {
    let mut ids = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        if row.get_item("kind")?.eq("photo")? {
            ids.push(row.get_item("id")?)
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(crate) fn translation_glossary_rows(
    uid: i64,
    glossary: &Value<'_>,
) -> PyResult<Vec<(i64, usize, String, String)>> {
    Ok(glossary_pairs(glossary)?
        .into_iter()
        .enumerate()
        .map(|(i, (key, val))| (uid, i + 1, key, val))
        .collect())
}

#[pyfunction]
pub(super) fn translation_preferences<'py>(
    rows: &Value<'py>,
    tone: &Value<'py>,
) -> PyResult<(Bound<'py, PyTuple>, String)> {
    let mut pairs = Vec::new();
    for r in rows.try_iter()? {
        let row = r?;
        pairs.push((row.get_item("term")?, row.get_item("translation")?));
    }
    let tone = if tone.is_none() {
        String::new()
    } else {
        tone.get_item(0)?.extract()?
    };
    Ok((PyTuple::new(rows.py(), pairs)?, tone))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_detected, m)?)?;
    m.add_function(wrap_pyfunction!(translation_direction, m)?)?;
    m.add_function(wrap_pyfunction!(translation_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(translation_export, m)?)?;
    m.add_function(wrap_pyfunction!(translation_detail, m)?)?;
    m.add_function(wrap_pyfunction!(translation_layout, m)?)?;
    m.add_function(wrap_pyfunction!(translation_blocks, m)?)?;
    m.add_function(wrap_pyfunction!(translation_text_input, m)?)?;
    m.add_function(wrap_pyfunction!(translation_preview_ids, m)?)?;
    m.add_function(wrap_pyfunction!(translation_glossary_rows, m)?)?;
    m.add_function(wrap_pyfunction!(translation_preferences, m)?)?;
    m.add_class::<TranslationPieces>()?;
    Ok(())
}
