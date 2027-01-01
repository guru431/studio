//! Параметры источника и эмбеддинги. Элементы ответа упаковываются внутри ядра
//! в исходном порядке по индексу без вызова обработчика Python для каждого вектора.
use crate::knowledge_context::knowledge_verify_bases;
use crate::knowledge_index::{knowledge_over_quota, knowledge_retry_index};
use crate::knowledge_ingest::knowledge_unit_vector;
use crate::knowledge_queries::lookup_finish;
use crate::knowledge_search::knowledge_mark_deadline;
use crate::knowledge_store::{knowledge_check_index, knowledge_store_document};
use crate::knowledge_tasks::knowledge_embeds;
use crate::knowledge_tasks::{deadline_keys, fill_uploads, lookup_name, lookup_period};
use crate::knowledge_view::knowledge_settings;
use crate::retrieval::{pack_batch, rerank_scores};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn refused<'py>(
    error: &Obj<'py>,
    status: u16,
    code: &str,
    message: impl IntoPyObject<'py>,
) -> PyResult<PyErr> {
    let detail = obj!(error.py(),"code"=>code,"message"=>message);
    Ok(PyErr::from_value(error.call1((status, detail))?))
}

#[pyfunction]
pub(super) fn knowledge_configure<'py>(
    before: &Obj<'py>,
    body: &Obj<'py>,
    shared: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Option<Dict<'py>>, bool)> {
    let id = body.getattr("connection_id")?;
    let conn = if id.is_none() {
        id
    } else {
        let item = shared.call1((id,))?;
        if item.is_none()
            || !item.getattr("proxied")?.is_truthy()?
            || item.getattr("cleaner")?.is_truthy()?
        {
            return Err(refused(
                error,
                422,
                "connection",
                "нужно общее подключение через сервер (адрес — в списке разрешённых)",
            )?);
        }
        item.getattr("id")?
    };
    let py = body.py();
    match knowledge_settings(
        before,
        &conn,
        body.getattr("embed_model")?.extract()?,
        body.getattr("rerank_model")?.extract()?,
    ) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            Err(refused(error, 422, "model", err.value(py).str()?)?)
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn knowledge_provider_reply<'py>(
    response: &Obj<'py>,
    decode: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let code = response.getattr("status_code")?;
    if !code.eq(200)? {
        return Err(PyErr::from_value(error.call1((code,))?));
    }
    let data = decode.call1((response,))?;
    if !data.is_truthy()? {
        return Err(PyErr::from_value(error.call1(("shape",))?));
    }
    Ok(data)
}

#[pyfunction]
pub(super) fn knowledge_embedding_requests<'py>(
    found: &Obj<'py>,
    texts: &List<'py>,
    batch: usize,
    error: &Obj<'py>,
) -> PyResult<(Obj<'py>, List<'py>)> {
    if found.is_none() {
        return Err(PyErr::from_value(error.call1(("none",))?));
    }
    let (src, conn): Pair<'py> = found.extract()?;
    Ok((
        conn,
        knowledge_embeds(texts, &src.get_item("embed_model")?, batch)?,
    ))
}

#[pyfunction]
pub(super) fn knowledge_embedding_reply<'py>(
    output: &List<'py>,
    payload: &Obj<'py>,
    reply: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    let py = output.py();
    let data = reply.call_method1("get", ("data",))?;
    let expected = payload.get_item("input")?.len()?;
    let packed = pack_batch(&data, expected, |value| {
        let values = value
            .cast::<PyList>()
            .map_err(|_| PyTypeError::new_err("shape"))?;
        Ok(knowledge_unit_vector(values)?.into_any())
    });
    let items = match packed {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyTypeError>(py)
                || err.is_instance_of::<PyOverflowError>(py) =>
        {
            return Err(PyErr::from_value(error.call1(("shape",))?));
        }
        result => result?,
    };
    // Только полностью проверенная пачка изменяет результат.
    for item in items {
        output.append(item)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn knowledge_rerank_request<'py>(
    found: &Obj<'py>,
    query: &Obj<'py>,
    documents: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Obj<'py>, Dict<'py>)> {
    if !found.is_none() {
        let (source, conn): Pair<'py> = found.extract()?;
        let model = source.call_method1("get", ("rerank_model",))?;
        if model.is_truthy()? {
            return Ok((
                conn,
                obj!(found.py(),"model"=>model,"query"=>query,"documents"=>documents),
            ));
        }
    }
    Err(PyErr::from_value(error.call1(("none",))?))
}

#[pyfunction]
pub(super) fn knowledge_rerank_reply(
    response: &Obj<'_>,
    count: usize,
    error: &Obj<'_>,
) -> PyResult<Vec<f64>> {
    match rerank_scores(&response.call_method1("get", ("results",))?, count) {
        Err(err) if err.is_instance_of::<PyValueError>(response.py()) => {
            Err(PyErr::from_value(error.call1(("shape",))?))
        }
        result => result,
    }
}

#[pyfunction]
pub(crate) fn knowledge_add_checked<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    kb: &Obj<'py>,
    file: Pair<'py>,
    content: Triple<'py>,
    limits: (u64, u64, u64),
    handlers: Triple<'py>,
) -> PyResult<Pair<'py>> {
    let (name, size) = file;
    let (text, original, secrets) = content;
    let (uuid, clock, index) = handlers;
    let app = db.py().import("knowledge")?;
    app.call_method1("_base", (owner, kb))?;
    if !owner.is_none() {
        app.getattr("operations")?.call_method1("check", (owner,))?;
        if knowledge_over_quota(db, owner, limits, &text, &original, &secrets)? {
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (409, app.getattr("QUOTA")?))?,
            ));
        }
    }
    let id = uuid.call0()?.getattr("hex")?;
    let fields = (name, text, clock.call0()?, true);
    let queued = knowledge_store_document(
        db,
        &id,
        kb,
        owner,
        fields,
        Some((original, secrets, size)),
        &index,
    )?;
    Ok((id, queued))
}

#[pyfunction]
pub(super) fn knowledge_retry_checked<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    kb: &Obj<'py>,
    id: &Obj<'py>,
    layout: (usize, usize),
    handlers: Triple<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    let (document, source, kick) = handlers;
    document.call1((owner, kb, id))?;
    if !knowledge_check_index(db, id, layout.0, layout.1)? {
        return Err(refused(
            error,
            409,
            "document",
            "Текст документа неполный. Загрузите файл заново.",
        )?);
    }
    if source.call0()?.is_none() {
        return Err(refused(
            error,
            409,
            "source",
            "Источник эмбеддингов недоступен",
        )?);
    }
    if knowledge_retry_index(db, id)? != 0 {
        kick.call0()?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn knowledge_query_start<'py>(
    uid: &Obj<'py>,
    body: &Obj<'py>,
    zone_of: &Obj<'py>,
    clock: &Obj<'py>,
    bases: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(List<'py>, Obj<'py>)> {
    if let Some(issue) = lookup_name(
        body.getattr("mode")?.extract()?,
        body.getattr("query")?.extract()?,
    ) {
        return Err(refused(error, 422, "name", issue)?);
    }
    let py = uid.py();
    let zone = zone_of.call1((uid,))?;
    let convert = py
        .import("datetime")?
        .getattr("datetime")?
        .getattr("fromtimestamp")?;
    let date_of = |at: Obj<'py>| convert.call1((at, &zone))?.call_method0("date");
    let today = date_of(clock.call0()?)?;
    if !lookup_period(body, &today)? {
        return Err(refused(
            error,
            422,
            "period",
            "проверьте начало и конец периода",
        )?);
    }
    let bases = bases.call1((uid,))?.cast_into::<PyList>()?;
    fill_uploads(&bases, date_of)?;
    Ok((bases, today.call_method0("isoformat")?))
}

#[pyfunction]
pub(crate) fn knowledge_query_finish<'py>(
    uid: &Obj<'py>,
    bases: &Obj<'py>,
    result: &Obj<'py>,
    mode: &str,
    request: &Obj<'py>,
    deadlines: &Dict<'py>,
    checks: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (recheck, visible, error) = checks;
    recheck.call1((request,))?;
    if !knowledge_verify_bases(uid, bases, &visible)? {
        return Err(refused(
            &error,
            409,
            "changed",
            "Доступ к базе знаний изменился",
        )?);
    }
    let admin = request
        .getattr("state")?
        .getattr("user")?
        .getattr("is_admin")?
        .is_truthy()?;
    lookup_finish(result, mode, admin, deadlines, 1024)
}

#[pyfunction]
pub(super) fn knowledge_deadline_commit<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
    doc: &Obj<'py>,
    body: &Obj<'py>,
    request: &Obj<'py>,
    verified: Option<bool>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let app = py.import("knowledge_records")?;
    let auth = app.getattr("auth")?;
    let kb = doc.get_item("kb_id")?;
    let gone = || -> PyResult<PyErr> {
        Ok(PyErr::from_value(app.call_method1(
            "HTTPException",
            (404, app.getattr("knowledge")?.getattr("DOC_GONE")?),
        )?))
    };
    if let Some(found) = verified {
        auth.call_method1("recheck", (request,))?;
        app.getattr("operations")?.call_method1("check", (uid,))?;
        if !found
            || !app
                .call_method1("document", (uid, id))?
                .get_item("kb_id")?
                .eq(&kb)?
        {
            return Err(gone()?);
        }
        let pairs = PyList::new(py, [(id, body.getattr("key")?)])?;
        deadline_keys(app.getattr("_DEADLINES")?.cast()?, &pairs, 1024)?;
    }
    if body.getattr("shared")?.is_truthy()? {
        auth.call_method1("require_admin", (request,))?;
    }
    match knowledge_mark_deadline(db, uid.extract()?, id.extract()?, &kb, body)? {
        Some(value) => Ok(value),
        None => Err(gone()?),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_query_start, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_query_finish, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_deadline_commit, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_configure, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_provider_reply, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_embedding_requests, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_embedding_reply, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_rerank_request, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_rerank_reply, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_add_checked, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_retry_checked, m)?)?;
    Ok(())
}
