//! Доступные вложения страницы, создание документов и проверка права на файлы ответа.
use crate::assistant_tools::{reply_documents, reply_markdown};
use crate::dialog_assets::dialog_attachment_views;
use crate::dialog_inputs::dialog_artifact_request;
use crate::dialog_messages::dialog_document_titles;
use crate::dialog_queries_live::{dialog_message_files, dialog_messages_in_order};
use crate::reply_export::reply_remaining_formats;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn dialog_page_files<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    bounds: Triple<'py>,
    loaders: (Obj<'py>, Obj<'py>),
    handlers: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (limit, before, since) = bounds;
    let (read, prior) = loaders;
    let chat = row.get_item("id")?;
    let page = PyDict::new(py);
    let rows = if limit.is_none() {
        dialog_messages_in_order(db, &chat, true)?.into_any()
    } else {
        let result = read.call1((&chat, &limit, &before, since))?;
        let rows = result.get_item(0)?;
        let cursor = result.get_item(1)?;
        page.set_item("before", &cursor)?;
        if before.is_none() && cursor.is_truthy()? {
            page.set_item("prior", prior.call1((&chat, rows.get_item(0)?))?)?;
        }
        rows
    };
    let filter = if limit.is_none() {
        py.None().into_bound(py)
    } else {
        rows.clone()
    };
    let atts = dialog_message_files(db, &chat, &filter)?;
    let views = dialog_attachment_views(
        db,
        uid,
        &chat,
        &atts,
        row.get_item("protected_used")?.is_truthy()?,
        handlers,
    )?;
    (page, rows, atts, views).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn dialog_document_plan<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    body: &Obj<'py>,
    maximum: usize,
    checks: Triple<'py>,
    labels: (Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (request, web, count) = checks;
    let (protected, required) = labels;
    let markdown = reply_markdown(body.getattr("markdown")?.cast()?)?;
    if markdown.is_empty() {
        return Err(PyValueError::new_err("empty"));
    }
    if task.getattr("protected")?.is_truthy()? {
        return Ok(protected);
    }
    let filename = body.getattr("filename")?;
    if web.call_method1("search", (&filename,))?.is_truthy()? {
        return "Для HTML и SVG верни полный исходник в именованном блоке кода. Studio сохранит файл.".into_bound_py_any(py);
    }
    let (formats, missing) = reply_documents(
        request.call1((task,))?.extract()?,
        filename.extract()?,
        body.getattr("formats")?.extract()?,
    );
    if formats.is_empty() {
        return Ok(required);
    }
    let uid = task.getattr("user_id")?;
    let mid = task.getattr("message_id")?;
    let missing = if missing.is_empty() {
        missing.into_bound_py_any(py)?
    } else {
        let existing = dialog_document_titles(db, &uid, &mid)?;
        reply_remaining_formats(&missing.into_bound_py_any(py)?, &existing)?
    };
    let used = count
        .call1((uid, task.getattr("chat_id")?, mid))?
        .extract::<usize>()?;
    if used.saturating_add(formats.len()) > maximum {
        return "Достигнут предел файлов для одного ответа.".into_bound_py_any(py);
    }
    (markdown, formats, missing).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn dialog_artifact_source<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    answer: (Obj<'py>, Obj<'py>),
    get: &Obj<'py>,
    denied: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = db.py();
    let (status, content) = answer;
    if !status.eq("done")? {
        return Ok(None);
    }
    let row = match get.call1((uid, chat)) {
        Ok(row) => row,
        Err(e)
            if e.matches(py, denied)?
                && matches!(
                    e.value(py).getattr("status_code")?.extract::<i64>()?,
                    403 | 404
                ) =>
        {
            return Ok(None);
        }
        Err(e) => return Err(e),
    };
    if row.get_item("protected_used")?.is_truthy()? || row.get_item("project_id")?.is_none() {
        return Ok(None);
    }
    Ok(Some(dialog_artifact_request(
        db,
        chat,
        message,
        content.extract()?,
    )?))
}

#[pyfunction]
pub(super) fn dialog_artifact_limit<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    rendered: &Obj<'py>,
    maximum: usize,
    count: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    if !rendered.is_truthy()? {
        return Ok(PyList::empty(py).into_any());
    }
    let used = count.call1((uid, chat, message))?.extract::<usize>()?;
    let remaining = maximum.saturating_sub(used);
    rendered.get_item(PySlice::new(py, 0, remaining as isize, 1))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_page_files, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_document_plan, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_artifact_source, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_artifact_limit, m)?)?;

    Ok(())
}
