//! Подготовка запросов и накопление перевода. У снимков служебные номера блоков остаются внутри задания.
use crate::contracts::{mcp_first_text, mcp_result_text};
use crate::scan_pipeline::scan_mcp_result;
use crate::schema::at;
use crate::sources::prompt_additions;
use crate::text::trim;
use crate::translation_jobs::{translation_target, translation_terms};
use crate::translation_pieces::translation_prompt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

// На каждой дельте сохраняем только ссылку. Склейка нужна при опросе страницы и при делении куска.
#[pyclass(module = "studio_native._core")]
#[derive(Default)]
pub(super) struct TranslationBuffer {
    parts: Vec<Py<PyString>>,
    head: usize,
    blocks: bool,
}

#[pymethods]
impl TranslationBuffer {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    #[getter]
    pub(super) fn text<'py>(&self, py: Python<'py>) -> PyResult<Value<'py>> {
        PyString::new(py, "").call_method1("join", (&self.parts,))
    }

    fn set(&mut self, value: Py<PyString>) {
        self.parts.clear();
        self.parts.push(value);
        self.head = 1;
    }

    fn begin(&mut self, blocks: bool) {
        self.head = self.parts.len();
        self.blocks = blocks;
    }

    fn restart(&mut self) {
        self.parts.truncate(self.head);
    }

    pub(super) fn append(&mut self, value: Py<PyString>) {
        if !self.blocks {
            self.parts.push(value)
        }
    }

    pub(super) fn replace(&mut self, value: Py<PyString>) {
        self.restart();
        self.append(value);
    }
}

#[pyfunction]
fn translation_subtitle_hint(target: &str, render: &Value<'_>) -> PyResult<String> {
    let mut hints = vec![];
    for key in ["subs_translate", "subs_ru_hint"] {
        if key == "subs_ru_hint" && target != "ru" {
            continue;
        }
        let hint = render.call1((key,))?;
        if hint.is_truthy()? {
            hints.push(hint.extract::<String>()?)
        }
    }
    Ok(hints.join("\n"))
}

type Rules<'py> = (String, Dict<'py>, String, String, usize);

#[pyfunction]
pub(super) fn translation_instructions<'py>(
    text: &Value<'py>,
    glossary: &Value<'py>,
    context: Option<&str>,
    tone: &str,
    blocks: bool,
    rules: Rules<'py>,
) -> PyResult<String> {
    let Some(context) = context else {
        return Ok(String::new());
    };
    let (numbered, tones, pairs, previous, stem) = rules;
    let selected = translation_terms(glossary, text, stem)?
        .into_iter()
        .map(|pair| Ok((pair.get_item(0)?.extract()?, pair.get_item(1)?.extract()?)))
        .collect::<PyResult<_>>()?;
    let style = tones.call_method1("get", (tone, ""))?;
    prompt_additions(
        text.py(),
        if blocks { &numbered } else { "" },
        context,
        selected,
        style.extract()?,
        &pairs,
        &previous,
    )
}

#[pyfunction]
fn translation_system<'py>(
    text: &Value<'py>,
    languages: (&str, &str),
    glossary: &Value<'py>,
    context: &str,
    style: (&str, bool, bool, &str),
    prompts: (Dict<'py>, String, Rules<'py>),
    render: &Value<'py>,
) -> PyResult<String> {
    let (tone, blocks, subtitle, override_text) = style;
    let (source, target) = languages;
    let mut system = if override_text.is_empty() {
        let (names, default, rules) = prompts;
        let extra = translation_instructions(text, glossary, Some(context), tone, blocks, rules)?;
        translation_prompt(source, target, &names, &default, render, &extra)?
    } else {
        override_text.to_owned()
    };
    if subtitle {
        let hint = translation_subtitle_hint(target, render)?;
        if !hint.is_empty() {
            system.push('\n');
            system.push_str(&hint);
        }
    }
    Ok(system)
}

#[pyfunction]
pub(super) fn translation_destination(
    row: &Value<'_>,
    origin: &str,
    auto: &str,
) -> PyResult<String> {
    let result = row.get_item("result_lang")?;
    if !result.is_none() {
        return result.extract();
    }
    let target = row.get_item("target_lang")?;
    let target = target.extract::<&str>()?;
    Ok(if origin == auto {
        target
    } else {
        translation_target(origin, target)
    }
    .to_owned())
}

#[pyfunction]
pub(super) fn translation_mcp_answer(result: &Value<'_>) -> PyResult<String> {
    if let Some(data) = at(result, &["structuredContent"]).filter(|v| v.is_instance_of::<PyDict>())
    {
        mcp_result_text(result.py(), &data, 60_000)?.extract()
    } else {
        mcp_first_text(result, 60_000)
    }
}

#[pyfunction]
pub(super) fn scan_tool_page<'py>(
    result: &Value<'py>,
    maximum: usize,
    empty: &str,
) -> PyResult<Value<'py>> {
    let py = result.py();
    let mut content = String::new();
    if let Some(data) = at(result, &["structuredContent"]).filter(|v| v.is_instance_of::<PyDict>())
    {
        content = mcp_result_text(py, &data, maximum.saturating_add(1))?.extract()?;
    }
    if trim(&content).is_empty() {
        content = mcp_first_text(result, usize::MAX)?;
    }
    let text = scan_mcp_result(trim(&content), maximum, empty)?;
    py.import("unicodedata")?
        .call_method1("normalize", ("NFC", text))
}

#[pyfunction]
pub(super) fn translation_mcp_error<'py>(detail: &Value<'py>, scan: bool) -> PyResult<Value<'py>> {
    if let Some(value) = at(detail, &["message"]) {
        if scan || value.is_truthy()? {
            return Ok(value);
        }
    }
    Ok(PyString::new(detail.py(), "сбой MCP").into_any())
}

#[pyfunction]
pub(super) fn translation_free_recent(
    job: &Value<'_>,
    elapsed: f64,
    maximum: f64,
) -> PyResult<bool> {
    let conn = job.getattr("conn")?;
    if conn.is_none() {
        return Ok(false);
    }
    let reader = job.getattr("ocr_conn")?;
    Ok(reader.getattr("kind")?.eq("srvllm")?
        && reader.getattr("base_url")?.eq(conn.getattr("base_url")?)?
        && elapsed < maximum)
}

#[pyfunction]
pub(super) fn translation_upload_name(
    name: &str,
    ext: &str,
    photo: bool,
) -> (String, Option<&'static str>) {
    let target = if photo {
        Some(".png")
    } else {
        match ext {
            ".doc" | ".odt" | ".rtf" => Some(".docx"),
            ".vtt" => Some(".srt"),
            _ => None,
        }
    };
    let stem = name.rsplit_once('.').map_or(name, |(s, _)| s);
    (
        target.map_or_else(|| name.to_owned(), |to| format!("{stem}{to}")),
        target,
    )
}

#[pyfunction]
pub(super) fn translation_body_kind<'py>(
    name: &Value<'py>,
    accepted: &Value<'py>,
) -> PyResult<Option<(String, String)>> {
    let path = name
        .py()
        .import("pathlib")?
        .call_method1("PurePosixPath", (name.call_method0("lower")?,))?;
    let ext = path.getattr("suffix")?.extract::<String>()?;
    let value = name.extract::<&str>()?;
    if ext == ".xlsm" {
        let stem = value.rsplit_once('.').map_or(value, |(s, _)| s);
        Ok(Some((ext, format!("{stem}.xlsx"))))
    } else if accepted.contains(&ext)? {
        Ok(Some((ext, value.to_owned())))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn translation_routes<'py>(
    source: &Value<'py>,
    reader: &Value<'py>,
    kind: &str,
) -> PyResult<Dict<'py>> {
    let py = source.py();
    let kwargs = obj!(py,"mcp_source"=>source);
    if kind == "photo" {
        kwargs.set_item("ocr_conn", reader.get_item(0)?)?;
        kwargs.set_item("ocr_model", reader.get_item(1)?)?;
    }
    Ok(kwargs)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_subtitle_hint, m)?)?;
    m.add_function(wrap_pyfunction!(translation_instructions, m)?)?;
    m.add_function(wrap_pyfunction!(translation_system, m)?)?;
    m.add_function(wrap_pyfunction!(translation_destination, m)?)?;
    m.add_function(wrap_pyfunction!(translation_mcp_answer, m)?)?;
    m.add_function(wrap_pyfunction!(scan_tool_page, m)?)?;
    m.add_function(wrap_pyfunction!(translation_mcp_error, m)?)?;
    m.add_function(wrap_pyfunction!(translation_free_recent, m)?)?;
    m.add_function(wrap_pyfunction!(translation_upload_name, m)?)?;
    m.add_function(wrap_pyfunction!(translation_body_kind, m)?)?;
    m.add_function(wrap_pyfunction!(translation_routes, m)?)?;
    m.add_class::<TranslationBuffer>()?;
    Ok(())
}
