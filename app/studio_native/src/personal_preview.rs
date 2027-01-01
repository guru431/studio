//! Публичные поля каталога MCP, границы предпросмотра и подготовка снимка ссылки.
use crate::{
    link_delivery::file_link_matches,
    media_ledger::file_link_find,
    personal_delivery::{personal_open_cookie, personal_preview_file, personal_take_snapshot},
    schema::at,
    sqlite::Obj,
    storage::storage_size,
    url_fields::url64,
};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};
use std::path::PathBuf;

type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Preview<'py> = (Obj<'py>, String, D<'py>, Obj<'py>, bool);

#[pyfunction]
pub(super) fn personal_storage_entry<'py>(item: &Obj<'py>, reply: &Obj<'py>) -> PyResult<D<'py>> {
    // Для сводки не строим до 10 000 карточек файлов из того же ответа.
    let py = reply.py();
    let total = at(reply, &["total_bytes"]).unwrap_or_else(|| py.None().into_bound(py));
    Ok(
        obj!(py,"sid"=>item.get_item("id")?,"name"=>item.get_item("name")?,"bytes"=>storage_size(&total)?),
    )
}

#[pyfunction]
pub(super) fn personal_available<'py>(found: &Bound<'py, PyList>) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(found.py());
    for row in found {
        if !row.is_none() {
            out.append(row)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn personal_preview_source<'py>(
    path: &str,
    request: &Obj<'py>,
    kind_of: &Obj<'py>,
    namespace: &Obj<'py>,
) -> PyResult<Option<Preview<'py>>> {
    let py = request.py();
    let kind = kind_of.call1((path,))?;
    if !kind.is_truthy()? {
        return Ok(None);
    }
    let name = path.rsplit('/').next().unwrap_or_default().to_owned();
    let headers = obj!(py,"X-Studio-Path"=>url64(path.as_bytes()));
    let document = kind.eq("pdf")? || kind.eq("text")?;
    let context = if document {
        // PDF и документы разбираются целиком. Range запроса не должен обрезать источник.
        let state = request.getattr("state").or_else(|e| {
            if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) {
                Ok(py.None().into_bound(py))
            } else {
                Err(e)
            }
        })?;
        namespace.call(
            (),
            Some(&obj!(py,"headers"=>PyDict::new(py),"state"=>state)),
        )?
    } else {
        request.clone()
    };
    Ok(Some((kind, name, headers, context, document)))
}

#[pyfunction]
fn personal_read_preview<'py>(
    py: Python<'py>,
    path: PathBuf,
    limit: u64,
    missing: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    match personal_preview_file(py, path, limit) {
        Ok(Some(content)) => Ok(content),
        Ok(None) => Err(PyErr::from_value(refused.call1((
            "Файл слишком велик для предпросмотра",
            "too_large",
            413,
        ))?)),
        Err(err) if err.is_instance_of::<PyFileNotFoundError>(py) => {
            Err(PyErr::from_value(missing.call0()?))
        }
        Err(err) if err.is_instance_of::<PyOSError>(py) => Err(PyErr::from_value(
            refused.call1(("хранилище недоступно", "storage", 503))?,
        )),
        Err(err) => Err(err),
    }
}

#[pyfunction]
fn personal_preview_page<'py>(
    content: &Obj<'py>,
    page: &Obj<'py>,
    renderer: &Obj<'py>,
    errors: Pair<'py>,
) -> PyResult<(Obj<'py>, D<'py>)> {
    let py = content.py();
    let render = || -> PyResult<(Obj<'py>, D<'py>)> {
        let pages = renderer.call_method1("pdf_page_count", (content,))?;
        if page.lt(1)? || page.gt(&pages)? {
            return Err(PyErr::from_value(errors.0.call0()?));
        }
        let png = renderer.call_method1("render_page", (content, page.sub(1)?))?;
        let headers = obj!(py,"X-Studio-Pages"=>pages.str()?,"Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff");
        Ok((png, headers))
    };
    match render() {
        Err(err) if err.is_instance(py, &renderer.getattr("ScanError")?) => Err(PyErr::from_value(
            errors
                .1
                .call1(("Не удалось открыть предпросмотр файла", "invalid", 422))?,
        )),
        result => result,
    }
}

#[pyfunction]
pub(super) fn personal_content_headers<'py>(session: &Obj<'py>, path: &str) -> PyResult<D<'py>> {
    let py = session.py();
    let headers = session
        .call_method("headers", (), Some(&obj!(py,"rpc"=>false)))?
        .cast::<PyDict>()?
        .copy()?;
    headers.set_item("X-Studio-Path", url64(path.as_bytes()))?;
    headers.set_item("Accept-Encoding", "identity")?;
    Ok(headers)
}

#[pyfunction]
pub(super) fn personal_verify_entry(
    entry: &Obj<'_>,
    row: &Obj<'_>,
    session: &Obj<'_>,
    live: &Obj<'_>,
    gone: &Obj<'_>,
) -> PyResult<()> {
    if !file_link_matches(entry, row)? {
        return Err(PyErr::from_value(gone.call0()?));
    }
    live.call1((row.get_item("id")?, session))?;
    Ok(())
}

#[pyfunction]
pub(super) fn personal_close_snapshots(cache: &D<'_>) -> PyResult<()> {
    for key in cache.keys() {
        personal_take_snapshot(cache, &key, true)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn personal_open_request<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<(bool, Bound<'py, PyTuple>)> {
    let py = db.py();
    let app = py.import("my_files")?;
    let cookie = app.getattr("COOKIE")?;
    let opened = request
        .getattr("cookies")?
        .call_method1("get", (&cookie, ""))?;
    let now = app.getattr("clock")?.getattr("NOW")?;
    let token = personal_open_cookie(
        &opened,
        &cookie,
        &now,
        &app.getattr("OPEN_SEC")?,
        &app.getattr("security")?.getattr("decrypt")?,
    );
    let (lid, issued, selection) = match token {
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance(py, &app.getattr("InvalidToken")?) =>
        {
            return Err(PyErr::from_value(app.call_method0("_gone")?));
        }
        result => result?,
    };
    if selection.is_truthy()? {
        let token = if selection.len()? == 2 {
            Some(selection.get_item(1)?)
        } else {
            None
        };
        return Ok((
            true,
            (lid, selection.get_item(0)?, token).into_pyobject(py)?,
        ));
    }
    // Для каждой попытки Range перепроверяем срок, источник и доступ владельца.
    let row = file_link_find(db, false, &lid, &now.call0()?)?;
    let details = app.call_method1("_resolve", (&row,))?;
    Ok((
        false,
        (opened, lid, issued, row, details).into_pyobject(py)?,
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_storage_entry, m)?)?;
    m.add_function(wrap_pyfunction!(personal_available, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_source, m)?)?;
    m.add_function(wrap_pyfunction!(personal_read_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_page, m)?)?;
    m.add_function(wrap_pyfunction!(personal_content_headers, m)?)?;
    m.add_function(wrap_pyfunction!(personal_verify_entry, m)?)?;
    m.add_function(wrap_pyfunction!(personal_close_snapshots, m)?)?;
    m.add_function(wrap_pyfunction!(personal_open_request, m)?)?;
    Ok(())
}
