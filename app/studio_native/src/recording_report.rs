//! Длинные записи без промежуточного создания объектов Segment для каждой реплики.
use crate::audio_jobs::{Recording, RecordingText, recording_turns};
use crate::minutes::minutes_plan;
use crate::text::trim;
use crate::transcript::minutes_outline;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Segment = (f64, f64, Option<String>, String);

#[pyclass]
pub(super) struct RecordingBatch {
    #[pyo3(get)]
    raw: Py<PyList>,
    rows: Vec<Segment>,
    minutes: bool,
}

#[pymethods]
impl RecordingBatch {
    #[new]
    pub(super) fn new(py: Python<'_>, minutes: bool) -> Self {
        Self {
            raw: PyList::empty(py).unbind(),
            rows: Vec::new(),
            minutes,
        }
    }

    pub(super) fn append(
        &mut self,
        segments: &Value<'_>,
        start: f64,
        marker: &str,
    ) -> PyResult<()> {
        let (turns, raw) = recording_turns(segments, start, marker, self.rows.len())?;
        let source = self.raw.bind(segments.py());
        for item in raw {
            source.append(item)?;
        }
        self.rows.extend(turns);
        Ok(())
    }

    pub(super) fn result<'py>(&self, py: Python<'py>) -> PyResult<Recording<'py>> {
        let rows = PyList::empty(py);
        let mut text = RecordingText::new(self.minutes);
        for (i, (start, end, speaker, line)) in self.rows.iter().enumerate() {
            text.push(i, speaker.as_deref().unwrap_or_default(), line);
            rows.append(
                obj!(py,"start"=>start,"end"=>end,"speaker"=>speaker.as_deref(),"text"=>line),
            )?;
        }
        Ok(text.finish(rows))
    }
}

fn watermark(label: &str) -> String {
    let mut escaped = String::new();
    for c in label.chars() {
        match c {
            '&' => escaped.push_str("&amp;"),
            '<' => escaped.push_str("&lt;"),
            '>' => escaped.push_str("&gt;"),
            '"' => escaped.push_str("&quot;"),
            '\n' => escaped.push_str("&#10;"),
            '\r' => escaped.push_str("&#13;"),
            '\t' => escaped.push_str("&#9;"),
            c => escaped.push(c),
        }
    }
    format!(
        r##"<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"><v:shape type="#_x0000_t136" style="position:absolute;width:420pt;height:64pt;rotation:315;z-index:-1;mso-position-horizontal:center;mso-position-vertical:center" fillcolor="#dddddd" stroked="f"><v:path textpathok="t"/><v:textpath on="t" style="font-family:Arial" string="{escaped}"/></v:shape></w:pict>"##
    )
}

#[pyfunction]
pub(super) fn minutes_document<'py>(
    text: &str,
    kind: &str,
    mark: &str,
    forms: &Dict<'py>,
    marks: &Dict<'py>,
    document: &Value<'py>,
    parse_xml: &Value<'py>,
) -> PyResult<Option<(Value<'py>, Vec<u8>)>> {
    if trim(text).is_empty() {
        return Ok(None);
    }
    let (Some(form), Some(label)) = (forms.get_item(kind)?, marks.get_item(mark)?) else {
        return Ok(None);
    };
    let py = forms.py();
    let title = form.get_item(0)?.extract::<String>()?;
    let headings = form
        .try_iter()?
        .skip(1)
        .map(|name| name?.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    let doc = document.call0()?;
    doc.call_method1("add_heading", (&title, 0))?;
    let (intro, groups, md) = minutes_plan(&title, headings, minutes_outline(py, text, kind));
    doc.call_method1("add_paragraph", (intro,))?;
    if label.is_truthy()? {
        let xml = watermark(label.extract()?);
        let header = doc.getattr("sections")?.get_item(0)?.getattr("header")?;
        let run = header
            .getattr("paragraphs")?
            .get_item(0)?
            .call_method0("add_run")?;
        run.getattr("_r")?
            .call_method1("append", (parse_xml.call1((xml,))?,))?;
    }
    let bullet = obj!(py,"style"=>"List Bullet");
    for (heading, quotes) in groups {
        doc.call_method1("add_heading", (heading, 1))?;
        for quote in quotes {
            doc.call_method("add_paragraph", (quote,), Some(&bullet))?;
        }
    }
    Ok(Some((doc, md.into_bytes())))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<RecordingBatch>()?;
    m.add_function(wrap_pyfunction!(minutes_document, m)?)?;
    Ok(())
}
