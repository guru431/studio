//! Выбор источника перевода, OCR и доступ при повторном распознавании.
use crate::{
    document_flows::translation_repeat_params,
    document_jobs::translation_scan_failure,
    history_sources::chain_visible_server,
    layout_editor::{translation_layer, translation_sources},
    scan_intake::document_stem,
    scan_pipeline::photo_reader,
    sqlite::Obj as V,
    translation_delivery::translation_body_kind,
    translation_io::translation_metadata,
    translation_jobs::translation_parts,
    translation_pieces::translation_export,
    translation_updates::{
        translation_first_box, translation_repeat_source, translation_source_boxes,
    },
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type D<'py> = Bound<'py, PyDict>;
type Download<'py> = (V<'py>, String, String, String, bool, (bool, bool));

pub(super) fn fail<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
pub(super) fn translation_lane(kind: &str) -> &'static str {
    if kind == "text" { "text" } else { "file" }
}

#[pyfunction]
pub(super) fn translation_track(
    jobs: &V<'_>,
    job: &V<'_>,
    tid: &V<'_>,
    uid: i64,
    engine: (V<'_>, V<'_>, V<'_>),
    ocr: (V<'_>, V<'_>),
    now: &V<'_>,
) -> PyResult<()> {
    let fields = obj!(jobs.py(),"id"=>tid,"user_id"=>uid,"conn"=>engine.0,"model"=>engine.1,"ocr_conn"=>ocr.0,"ocr_model"=>ocr.1,"stage_at"=>now,"mcp_source"=>engine.2);
    jobs.set_item(tid, job.call((), Some(&fields))?)
}

#[pyfunction]
pub(super) fn translation_has_layout(db: &V<'_>, tid: &V<'_>) -> PyResult<bool> {
    let part = translation_first_box(db, tid)?;
    if !part.is_truthy()? {
        return Ok(false);
    }
    let value = part.get_item(0)?;
    Ok(value.is_truthy()? && value.contains("\"layout\"")?)
}

#[pyfunction]
fn translation_mcp_fields<'py>(
    db: &V<'py>,
    args: &D<'py>,
    sid: &V<'py>,
    settings: &V<'py>,
) -> PyResult<Option<D<'py>>> {
    let auto = settings.getattr("AUTO")?.extract::<String>()?;
    let meta = translation_metadata(
        args,
        &auto,
        &settings.getattr("LANGS")?,
        settings.getattr("TEXT_MAX")?.extract()?,
        &settings.getattr("normalize")?,
    )?;
    if meta.is_some() && chain_visible_server(db, sid)?.is_truthy()? {
        Ok(meta)
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn translation_read_plan<'py>(
    uid: i64,
    name: &V<'py>,
    suffixes: &V<'py>,
    default: &V<'py>,
    error: &V<'py>,
    message: &str,
) -> PyResult<(&'static str, String, Option<V<'py>>)> {
    let Some((suffix, name)) = translation_body_kind(name, suffixes)? else {
        return fail(error, 415, "format", message);
    };
    if suffix != ".pdf" {
        return Ok(("document", name, None));
    }
    let reader = default.call1((uid, "ocr"))?;
    let scan = !reader.is_none() && reader.get_item(0)?.getattr("proxied")?.is_truthy()?;
    Ok((if scan { "scan" } else { "layer" }, name, Some(reader)))
}

#[pyfunction]
pub(super) fn translation_read_layer(
    layer: Vec<(String, bool)>,
    reader: &V<'_>,
    unlisted: &V<'_>,
    messages: (&str, V<'_>),
    error: &V<'_>,
) -> PyResult<String> {
    let total = layer.len();
    let (wanted, text) = translation_layer(layer);
    if wanted > 0 {
        let listed = if reader.is_none() {
            None
        } else {
            unlisted
                .call1((reader.get_item(0)?,))?
                .extract::<Option<String>>()?
        };
        let words =
            translation_scan_failure(wanted, total, messages.0, listed.as_deref(), &messages.1)?;
        return fail(error, 422, "scan", &words);
    }
    Ok(text)
}

#[pyfunction]
pub(super) fn translation_is_photo(data: &V<'_>, render: &V<'_>, error: &V<'_>) -> PyResult<bool> {
    let py = data.py();
    match render.call_method1("check_photo", (data,)) {
        Ok(_) => Ok(true),
        Err(e) if e.is_instance(py, &render.getattr("ScanError")?) => {
            let status = e.value(py).getattr("status")?.extract()?;
            if status == 415 {
                Ok(false)
            } else {
                fail(error, status, "photo", &e.value(py).str()?.to_string())
            }
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn translation_photo_reader<'py>(
    uid: i64,
    gate: bool,
    sections: &V<'py>,
    messages: (&str, &str),
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = sections.py();
    let links = sections.call_method("links", (uid, "ocr"), Some(&obj!(py,"gate"=>gate)))?;
    let reader = sections
        .call_method1("default", (uid, "ocr", &links))
        .and_then(|r| photo_reader(&links, &r));
    let reader = match reader {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return fail(error, 409, "no_ocr", messages.0);
        }
        result => result?,
    };
    if reader.is_none() {
        return fail(error, 409, "no_ocr", messages.1);
    }
    let conn = reader.get_item(0)?;
    if !conn.getattr("proxied")?.is_truthy()? {
        let words = sections
            .call_method1("unlisted", (conn,))?
            .extract::<String>()?;
        return fail(error, 409, "no_ocr", &words);
    }
    Ok(reader)
}

#[pyfunction]
pub(super) fn translation_layout_mime(suffix: &str, types: &V<'_>) -> PyResult<String> {
    if suffix == ".xlsm" {
        Ok("application/vnd.ms-excel.sheet.macroEnabled.12".into())
    } else {
        types.get_item(suffix)?.extract()
    }
}

#[pyfunction]
pub(super) fn translation_source_text<'py>(
    source: &V<'py>,
    blocks: &V<'py>,
    maximum: usize,
    error: &V<'py>,
    too_long: &str,
) -> PyResult<V<'py>> {
    let source = if blocks.is_none() {
        source.clone()
    } else {
        translation_sources(blocks)?
            .into_pyobject(source.py())?
            .into_any()
    };
    if source.len()? > maximum {
        return fail(error, 422, "too_long", too_long);
    }
    Ok(source)
}

#[pyfunction]
pub(super) fn translation_prior_input<'py>(
    db: &V<'py>,
    tid: &V<'py>,
    row: &V<'py>,
    body: &V<'py>,
    mcp: &V<'py>,
    scanned: bool,
    limits: (V<'py>, usize, V<'py>, &str),
) -> PyResult<Option<D<'py>>> {
    let py = db.py();
    let (source, blocks) = if scanned {
        let (read, maximum, error, too_long) = limits;
        let source = read.call1((row.get_item("scan_id")?,))?;
        let none = py.None().into_bound(py);
        (
            translation_source_text(&source, &none, maximum, &error, too_long)?,
            none,
        )
    } else if row.get_item("has_source")?.is_truthy()? {
        let source = translation_repeat_source(db, tid)?;
        let rows = translation_source_boxes(db, tid)?;
        let parts = translation_parts(&rows, true)?;
        (source, PyList::new(py, parts)?.into_any())
    } else {
        return Ok(None);
    };
    Ok(Some(translation_repeat_params(
        row, body, mcp, &source, &blocks,
    )?))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn translation_reader_access(
    uid: i64,
    tid: &V<'_>,
    row: &V<'_>,
    conn: &V<'_>,
    reader: &V<'_>,
    policy: &V<'_>,
    cleaner: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    let ocr = reader.get_item(0)?;
    let trusted = policy
        .call_method1("api_model_trusted", (&ocr,))?
        .is_truthy()?;
    if !trusted
        && policy
            .call_method1("record", ("translations", uid, tid))?
            .is_truthy()?
    {
        return fail(error, 409, "protected", "Защищённый источник MCP");
    }
    policy.call_method1(
        "require_media",
        (uid, trusted, row.get_item("source_media_id")?),
    )?;
    let routed = !conn.is_none()
        && (conn.getattr("routed")?.is_truthy()?
            || cleaner
                .call_method1("dialog_routed", (uid, conn.getattr("id")?))?
                .is_truthy()?);
    cleaner.call_method1(
        "refuse_ocr",
        (ocr, row.get_item("cleaner_used")?.is_truthy()? || routed),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn translation_download<'py>(
    row: &V<'py>,
    fmt: &str,
    terminal: &V<'py>,
    joined: &V<'py>,
    caption: String,
    settings: &V<'py>,
    error: &V<'py>,
) -> PyResult<Download<'py>> {
    let py = row.py();
    if !terminal.contains(row.get_item("state")?)? {
        return fail(error, 409, "running", "перевода ещё нет");
    }
    let text = joined.call1((row.get_item("id")?,))?;
    if !text.is_truthy()? {
        return fail(error, 409, "running", "перевода ещё нет");
    }
    let original = row.get_item("name")?;
    let stem = if row.get_item("kind")?.eq("text")? {
        caption
    } else {
        document_stem(&original.extract::<String>()?).to_owned()
    };
    let suffix = py
        .import("pathlib")?
        .call_method1("PurePosixPath", (original.call_method0("lower")?,))?
        .getattr("suffix")?
        .extract::<String>()?;
    let auto = settings.getattr("AUTO")?.extract::<String>()?;
    match translation_export(row, &stem, fmt, &suffix, &auto, &settings.getattr("RTL")?) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let (status, words): (u16, String) = e.value(py).getattr("args")?.extract()?;
            fail(error, status, "layout", &words)
        }
        other => {
            let (name, markdown, rtl) = other?;
            Ok((text, stem, suffix, name, markdown, rtl))
        }
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_lane, m)?)?;
    m.add_function(wrap_pyfunction!(translation_track, m)?)?;
    m.add_function(wrap_pyfunction!(translation_has_layout, m)?)?;
    m.add_function(wrap_pyfunction!(translation_mcp_fields, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_plan, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_layer, m)?)?;
    m.add_function(wrap_pyfunction!(translation_is_photo, m)?)?;
    m.add_function(wrap_pyfunction!(translation_photo_reader, m)?)?;
    m.add_function(wrap_pyfunction!(translation_layout_mime, m)?)?;
    m.add_function(wrap_pyfunction!(translation_source_text, m)?)?;
    m.add_function(wrap_pyfunction!(translation_prior_input, m)?)?;
    m.add_function(wrap_pyfunction!(translation_reader_access, m)?)?;
    m.add_function(wrap_pyfunction!(translation_download, m)?)?;
    Ok(())
}
