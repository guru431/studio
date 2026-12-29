//! Один курсор переводов для текстовых узлов Office, прямоугольников PDF и субтитров.
use crate::{
    pdf_render::pdf_translation_rect,
    templates::template_edits,
    text::trim,
    translation::{layout_srt, layout_unit, run_edits},
};
use pyo3::exceptions::{PyStopIteration, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

fn apply(nodes: &List<'_>, edits: Vec<(usize, usize, String)>) -> PyResult<()> {
    if edits.is_empty() {
        return Ok(());
    }
    let texts = nodes
        .iter()
        .map(|node| {
            Ok(node
                .getattr("text")?
                .extract::<Option<String>>()?
                .unwrap_or_default())
        })
        .collect::<PyResult<_>>()?;
    for (index, value) in run_edits(texts, edits)? {
        let node = nodes.get_item(index)?;
        node.setattr("text", value)?;
        node.call_method1(
            "set",
            ("{http://www.w3.org/XML/1998/namespace}space", "preserve"),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn fill_nodes(
    nodes: &List<'_>,
    text: &str,
    fields: &Bound<'_, PyDict>,
    found: &Bound<'_, PySet>,
    preview: bool,
) -> PyResult<()> {
    apply(nodes, template_edits(text, fields, found, preview)?)
}

#[pyfunction]
pub(crate) fn filled_document<'py>(
    found: &Bound<'py, PySet>,
    fields: &Bound<'py, PyDict>,
    preview: bool,
    body: &Value<'py>,
) -> PyResult<Value<'py>> {
    if found.is_empty() {
        return Err(PyValueError::new_err("в шаблоне нужны поля вида {{Дата}}"));
    }
    let mut keys = Vec::new();
    for key in found {
        if preview || !fields.contains(&key)? {
            keys.push(key.extract::<String>()?);
        }
    }
    keys.sort_unstable();
    if preview {
        return Ok(PyList::new(body.py(), keys)?.into_any());
    }
    if !keys.is_empty() {
        return Err(PyValueError::new_err(format!(
            "нет значений для полей шаблона: {}",
            keys.join(", ")
        )));
    }
    Ok(body.clone())
}

#[pyclass]
pub(crate) struct LayoutEditor {
    suffix: String,
    blocks: Py<PyList>,
    pending: Py<PyAny>,
}

#[pymethods]
impl LayoutEditor {
    #[new]
    pub(crate) fn new(suffix: String, translations: &Value<'_>) -> PyResult<Self> {
        let py = translations.py();
        let pending = if translations.is_none() {
            py.None()
        } else {
            translations.try_iter()?.into_any().unbind()
        };
        Ok(Self {
            suffix,
            blocks: PyList::empty(py).unbind(),
            pending,
        })
    }

    fn __call__(&self, nodes: &List<'_>, text: &str) -> PyResult<()> {
        let py = nodes.py();
        let value = layout_unit(
            text,
            &self.suffix,
            self.blocks.bind(py),
            self.pending.bind(py),
        )?;
        if !self.pending.is_none(py) {
            apply(nodes, vec![(0, text.chars().count(), value)])?;
        }
        Ok(())
    }

    pub(crate) fn subtitles(
        &self,
        text: &str,
        bilingual: bool,
        unescape: &Value<'_>,
    ) -> PyResult<Vec<u8>> {
        let py = unescape.py();
        layout_srt(
            text,
            self.blocks.bind(py),
            self.pending.bind(py),
            bilingual,
            unescape,
        )
    }

    fn page(&self, layer: &Value<'_>, canvas: &Value<'_>, measure: &Value<'_>) -> PyResult<()> {
        let py = layer.py();
        let opts = obj!(py,"fill"=>1,"stroke"=>0);
        let count = layer.call_method0("count_rects")?.extract::<i32>()?;
        for i in 0..count {
            let rect: (f64, f64, f64, f64) = layer.call_method1("get_rect", (i,))?.extract()?;
            let text = layer.call_method1("get_text_bounded", rect)?;
            let text = trim(text.extract()?);
            if text.is_empty() || rect.2 <= rect.0 || rect.3 <= rect.1 {
                continue;
            }
            let replacement = layout_unit(
                text,
                &self.suffix,
                self.blocks.bind(py),
                self.pending.bind(py),
            )?;
            if !self.pending.is_none(py) {
                let (x, y, w, h, size, baseline, value) =
                    pdf_translation_rect(rect, &replacement, measure)?;
                canvas.call_method1("setFillColorRGB", (1, 1, 1))?;
                canvas.call_method("rect", (x, y, w, h), Some(&opts))?;
                canvas.call_method1("setFillColorRGB", (0, 0, 0))?;
                canvas.call_method1("setFont", ("Studio", size))?;
                canvas.call_method1("drawString", (x, baseline, value))?;
            }
        }
        Ok(())
    }

    pub(crate) fn finish<'py>(&self, result: &Value<'py>) -> PyResult<Value<'py>> {
        let py = result.py();
        if self.pending.is_none(py) {
            let blocks = self.blocks.bind(py);
            if blocks.is_empty() {
                return Err(PyValueError::new_err("нет текста для перевода"));
            }
            return Ok(blocks.clone().into_any());
        }
        match self.pending.bind(py).call_method0("__next__") {
            Err(e) if !e.is_instance_of::<PyStopIteration>(py) => Err(e),
            Ok(value) if !value.is_none() => Err(PyValueError::new_err(())),
            _ => Ok(result.clone()),
        }
    }
}

#[pyfunction]
pub(super) fn translation_layer(layer: Vec<(String, bool)>) -> (usize, String) {
    let wanted = layer.iter().filter(|(_, scan)| *scan).count();
    let mut text = String::new();
    if wanted == 0 {
        for (page, _) in layer {
            if !page.is_empty() {
                if !text.is_empty() {
                    text.push_str("\n\n");
                }
                text.push_str(&page);
            }
        }
    }
    (wanted, text)
}

#[pyfunction]
pub(crate) fn translation_sources(blocks: &Value<'_>) -> PyResult<String> {
    let mut out = String::new();
    for (i, b) in blocks.try_iter()?.enumerate() {
        if i != 0 {
            out.push('\n');
        }
        out.push_str(b?.get_item("source")?.extract()?);
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn translation_batch(
    batch: &List<'_>,
    parts: usize,
) -> PyResult<(usize, usize, String, Vec<String>)> {
    let first = batch.get_item(0)?.get_item("n")?.extract::<usize>()?;
    let last = batch
        .get_item(batch.len() - 1)?
        .get_item("n")?
        .extract::<usize>()?;
    let sources = batch
        .iter()
        .map(|p| p.get_item("source")?.extract())
        .collect::<PyResult<_>>()?;
    Ok((
        first,
        last,
        format!("перевожу · {first}–{last} из {parts}"),
        sources,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(fill_nodes, m)?)?;
    m.add_function(wrap_pyfunction!(filled_document, m)?)?;
    m.add_class::<LayoutEditor>()?;
    m.add_function(wrap_pyfunction!(translation_layer, m)?)?;
    m.add_function(wrap_pyfunction!(translation_sources, m)?)?;
    m.add_function(wrap_pyfunction!(translation_batch, m)?)?;
    Ok(())
}
