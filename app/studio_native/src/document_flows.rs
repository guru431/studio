//! Прочитать и воспроизвести единицы макета, проверить ответ OCR и подготовить повтор перевода.
use crate::contracts::clean;
use crate::layout_editor::{LayoutEditor, translation_sources};
use crate::translation_io::scan_response;
use crate::translation_jobs::translation_rows;
use crate::translation_pieces::translation_blocks;
use crate::workbook::table_catalog;
use pyo3::exceptions::{PyStopIteration, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn document_layout<'py>(
    suffix: &str,
    data: &Value<'py>,
    translations: &Value<'py>,
    bilingual: bool,
    rich: bool,
    handlers: (Value<'py>, Value<'py>, Value<'py>),
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = data.py();
    let (plain, pdf, office) = handlers;
    let mut rich = rich;
    loop {
        let editor = Bound::new(py, LayoutEditor::new(suffix.to_owned(), translations)?)?;
        let apply = || -> PyResult<Value<'py>> {
            let result = match suffix {
                ".srt" => {
                    let unescape = py.import("html")?.getattr("unescape")?;
                    let text = plain.call1((data,))?;
                    let bytes = editor
                        .borrow()
                        .subtitles(text.extract()?, bilingual, &unescape)?;
                    PyBytes::new(py, &bytes).into_any()
                }
                ".pdf" => pdf.call1((data, !translations.is_none(), &editor))?,
                ".docx" | ".xlsx" | ".xlsm" | ".pptx" => {
                    office.call((data, suffix, &editor), Some(&obj!(py,"rich"=>rich)))?
                }
                _ => return Err(PyValueError::new_err(())),
            };
            editor.borrow().finish(&result)
        };
        match apply() {
            Err(e)
                if e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyStopIteration>(py) =>
            {
                // Ранние документы Word переводились целыми абзацами.
                if rich && suffix == ".docx" && !translations.is_none() {
                    rich = false;
                    continue;
                }
                if e.is_instance_of::<PyValueError>(py) && !e.value(py).is_instance(error)? {
                    let why = e.value(py).str()?;
                    if why.is_truthy()? {
                        return Err(PyErr::from_value(error.call1((why,))?));
                    }
                }
                return Err(e);
            }
            result => return result,
        }
    }
}

#[pyfunction]
pub(super) fn scan_gateway_mode(
    prompt: &str,
    compact: bool,
    prompts: (&str, &str),
    timeouts: (u64, u64),
    error: &Value<'_>,
) -> PyResult<(bool, u64)> {
    let markdown = prompt == prompts.0 || prompt == prompts.1;
    if compact && !markdown {
        return Err(PyErr::from_value(error.call1((
            "этот шлюз распознаёт сканы без координат; для перевода снимка выберите другую модель",
        ))?));
    }
    Ok((markdown, if compact { timeouts.1 } else { timeouts.0 }))
}

#[pyfunction]
pub(super) fn scan_gateway_answer<'py>(
    data: &Value<'py>,
    compact: bool,
    markdown: bool,
    empty: &str,
    repeat: &str,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let (content, failure) = scan_response(data, compact, markdown, empty, repeat)?;
    let py = data.py();
    let text = py
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", content))?;
    if let Some(reason) = failure.filter(|s| !s.is_empty()) {
        return Err(PyErr::from_value(
            error.call((reason,), Some(&obj!(py,"partial"=>text)))?,
        ));
    }
    Ok(text)
}

#[pyfunction]
fn scan_detail<'py>(card: &Dict<'py>, pages: &List<'py>) -> PyResult<Dict<'py>> {
    let result = card.copy()?;
    result.set_item("pages", pages)?;
    result.set_item("tables", table_catalog(pages)?.len())?;
    Ok(result)
}

#[pyfunction]
pub(super) fn scan_retry_engine(body: &Value<'_>, error: &Value<'_>) -> PyResult<bool> {
    let selected = !body.getattr("connection_id")?.is_none()
        || body.getattr("model")?.is_truthy()?
        || body.getattr("mcp")?.is_truthy()?;
    if selected && !body.getattr("page")?.is_none() {
        let detail = obj!(body.py(),"code"=>"input","message"=>"страницу повторяют тем же движком");
        return Err(PyErr::from_value(error.call1((422, detail))?));
    }
    Ok(selected)
}

#[pyfunction]
pub(super) fn document_mcp_model<'py>(source: &Value<'py>) -> PyResult<Value<'py>> {
    let requested = source
        .get_item("arguments")?
        .call_method1("get", ("model",))?;
    let model = clean(Some(requested), 200)?;
    if model.is_empty() {
        source.get_item("tool")
    } else {
        Ok(PyString::new(source.py(), &model).into_any())
    }
}

#[pyfunction]
pub(super) fn translation_photo_parts<'py>(
    tid: &Value<'py>,
    content: &str,
    dimensions: (u32, f64, f64),
    maximum: usize,
) -> PyResult<(Option<String>, List<'py>)> {
    let py = tid.py();
    let blocks = translation_blocks(py, content, dimensions.0, dimensions.1, dimensions.2)?;
    if blocks.is_empty() {
        return Ok((None, PyList::empty(py)));
    }
    let blocks = PyList::new(py, blocks)?;
    let source = translation_sources(&blocks)?;
    let rows = translation_rows(tid, &py.None().into_bound(py), &blocks, maximum)?;
    Ok((Some(source), PyList::new(py, rows)?))
}

#[pyfunction]
pub(super) fn translation_repeat_params<'py>(
    row: &Value<'py>,
    body: &Value<'py>,
    mcp: &Value<'py>,
    source: &Value<'py>,
    blocks: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let data = obj!(row.py(),
        "kind"=>row.get_item("kind")?,"name"=>row.get_item("name")?,
        "source"=>source,"source_media_id"=>row.get_item("source_media_id")?,
        "scan_id"=>row.get_item("scan_id")?, "mcp_source"=>mcp,
        "source_lang"=>body.getattr("source_lang")?,"target_lang"=>body.getattr("target_lang")?
    );
    if blocks.is_truthy()? {
        data.set_item("blocks", blocks)?
    }
    Ok(data)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_layout, m)?)?;
    m.add_function(wrap_pyfunction!(scan_gateway_mode, m)?)?;
    m.add_function(wrap_pyfunction!(scan_gateway_answer, m)?)?;
    m.add_function(wrap_pyfunction!(scan_detail, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retry_engine, m)?)?;
    m.add_function(wrap_pyfunction!(document_mcp_model, m)?)?;
    m.add_function(wrap_pyfunction!(translation_photo_parts, m)?)?;
    m.add_function(wrap_pyfunction!(translation_repeat_params, m)?)?;
    Ok(())
}
