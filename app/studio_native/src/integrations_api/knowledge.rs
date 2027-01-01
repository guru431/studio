//! Знания и рабочие записи. Чтение векторов, сроков и совпадений выполняется
//! в рабочем потоке на отдельном соединении, кроме базы в памяти.
use super::{Dict, List, Obj, Task, Value, db};
use crate::agent_json::json_encode;
use crate::dialog_access_rules::{dialog_visible_connection, knowledge_disabled_source};
use crate::digests::sha256_hex;
use crate::knowledge::{chunks, fts_query};
use crate::knowledge_context::knowledge_vector_access;
use crate::knowledge_index::{
    knowledge_adopt, knowledge_attachment_heads, knowledge_attachment_index,
    knowledge_attachment_private, knowledge_document_start, knowledge_purge_base,
    knowledge_purge_doc, knowledge_release_docs, knowledge_replace_bases, knowledge_setting,
    knowledge_shared_catalog,
};
use crate::knowledge_ingest::{knowledge_active_source, knowledge_unit_vector};
use crate::knowledge_material::{
    knowledge_deadline_present, knowledge_read_full, knowledge_read_text,
    knowledge_visible_document,
};
use crate::knowledge_provider::knowledge_retry_checked;
use crate::knowledge_search::{
    knowledge_available, knowledge_document_views, knowledge_owner_bases, knowledge_queue_missing,
    knowledge_record_page, knowledge_vector_matches, knowledge_visible_ids,
};
use crate::knowledge_store::{
    knowledge_check_index, knowledge_citations, knowledge_linked_bases, knowledge_load_scope,
    knowledge_read_chunk, knowledge_store_index,
};
use crate::knowledge_tasks::knowledge_title;
use crate::work_brief::work_lookup;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList};

fn layout(py: Python<'_>) -> PyResult<(usize, usize)> {
    let app = py.import("knowledge")?;
    Ok((
        app.getattr("CHUNK_CHARS")?.extract()?,
        app.getattr("OVERLAP")?.extract()?,
    ))
}

fn short(id: &str) -> String {
    id.chars().take(8).collect()
}

fn visible(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("knowledge")?.getattr("visible_ids")
}

fn admin(py: Python<'_>, uid: i64) -> PyResult<bool> {
    py.import("access")?
        .call_method1("is_admin", (uid,))?
        .extract()
}

fn reader_call<'py, T>(
    reader: &Obj<'py>,
    run: impl FnOnce(&Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = reader.py();
    let guard = reader.call0()?;
    let conn = guard.call_method0("__enter__")?;
    let result = run(&conn);
    match &result {
        Ok(_) => guard.call_method1("__exit__", (py.None(), py.None(), py.None()))?,
        Err(err) => guard.call_method1(
            "__exit__",
            (err.get_type(py), err.value(py), err.traceback(py)),
        )?,
    };
    result
}

#[pyfunction]
fn knowledge_split_text<'a>(py: Python<'_>, text: &'a str) -> PyResult<Vec<&'a str>> {
    let (size, overlap) = layout(py)?;
    chunks(py, text, size, overlap)
}

#[pyfunction]
fn knowledge_current_source(py: Python<'_>) -> PyResult<Option<Obj<'_>>> {
    knowledge_setting(&db(py)?, &py.import("knowledge")?.getattr("SOURCE_KEY")?)
}

#[pyfunction]
fn knowledge_shared_source<'py>(conn_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = conn_id.py();
    dialog_visible_connection(
        &py.None().into_bound(py),
        conn_id,
        &py.import("connections")?.getattr("get")?,
        &py.import("knowledge")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn knowledge_blocked_source(conn: &Obj<'_>) -> PyResult<bool> {
    if conn.getattr("routed")?.is_truthy()? {
        return Ok(true);
    }
    let cleaner = conn.py().import("cleaner_route")?;
    Ok(cleaner.call_method0("forced")?.is_truthy()?
        && cleaner.call_method1("is_external", (conn,))?.is_truthy()?)
}

#[pyfunction]
#[pyo3(signature=(*,internal=false))]
fn knowledge_connection(py: Python<'_>, internal: bool) -> PyResult<Option<(Obj<'_>, Obj<'_>)>> {
    let app = py.import("knowledge")?;
    knowledge_active_source(
        &app.call_method0("source")?,
        &internal.into_bound_py_any(py)?,
        &app.getattr("_shared")?,
        &app.getattr("_source_blocked")?,
        &py.import("protected_policy")?
            .getattr("api_model_trusted")?,
    )
}

#[pyfunction]
fn knowledge_source_off(py: Python<'_>) -> PyResult<bool> {
    let app = py.import("knowledge")?;
    knowledge_disabled_source(
        &app.call_method0("source")?,
        &app.getattr("_shared")?,
        &app.getattr("_source_blocked")?,
    )
}

#[pyfunction]
#[pyo3(signature=(conn, *, protected=false))]
fn knowledge_vectors_allowed(conn: &Obj<'_>, protected: bool) -> PyResult<bool> {
    let py = conn.py();
    knowledge_vector_access(
        conn,
        &protected.into_bound_py_any(py)?,
        &py.import("knowledge")?.getattr("_source_conn")?,
        &py.import("protected_policy")?
            .getattr("api_model_trusted")?,
    )
}

#[pyfunction]
fn knowledge_private_attachment(doc_id: &Obj<'_>) -> PyResult<bool> {
    let py = doc_id.py();
    knowledge_attachment_private(
        &db(py)?,
        doc_id,
        &py.import("cleaner_route")?.getattr("attachment_routed")?,
        &py.import("protected_policy")?
            .getattr("media_is_protected")?,
    )
}

#[pyfunction]
fn knowledge_pack_vector<'py>(values: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let py = values.py();
    match values
        .cast::<PyList>()
        .map_err(PyErr::from)
        .and_then(knowledge_unit_vector)
    {
        Err(err)
            if err.is_instance_of::<PyTypeError>(py)
                || err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyOverflowError>(py) =>
        {
            Err(PyErr::from_value(
                py.import("knowledge")?
                    .call_method1("SourceError", ("shape",))?,
            ))
        }
        result => result,
    }
}

#[pyfunction]
#[pyo3(signature=(doc_id,text,vectors=true))]
fn knowledge_index_text(py: Python<'_>, doc_id: &str, text: &str, vectors: bool) -> PyResult<bool> {
    let app = py.import("knowledge")?;
    let (count, queued) = knowledge_store_index(
        &db(py)?,
        doc_id,
        text,
        layout(py)?,
        vectors,
        &app.getattr("_source_conn")?,
    )?;
    app.getattr("log")?.call_method1(
        "info",
        ("знания: документ %s — кусков %d", short(doc_id), count),
    )?;
    Ok(queued)
}

fn connection<'py>(py: Python<'py>, conn: Option<Obj<'py>>) -> PyResult<Obj<'py>> {
    if let Some(conn) = conn {
        if conn.is_truthy()? {
            return Ok(conn);
        }
    }
    db(py)
}

#[pyfunction]
#[pyo3(signature=(doc_id,conn=None))]
fn knowledge_complete_text<'py>(doc_id: &Obj<'py>, conn: Option<Obj<'py>>) -> PyResult<bool> {
    let py = doc_id.py();
    let (size, overlap) = layout(py)?;
    knowledge_check_index(&connection(py, conn)?, doc_id, size, overlap)
}

#[pyfunction]
fn knowledge_queue_vectors(py: Python<'_>) -> PyResult<()> {
    let app = py.import("knowledge")?;
    knowledge_queue_missing(
        &db(py)?,
        &app.getattr("_source_conn")?,
        &app.getattr("kick")?,
    )
}

#[pyfunction]
fn knowledge_visible_bases<'py>(uid: i64, kb_ids: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    let py = kb_ids.py();
    knowledge_visible_ids(&db(py)?, uid, admin(py, uid)?, kb_ids)
}

#[pyfunction]
fn knowledge_documents_for<'py>(ident: &Obj<'py>) -> PyResult<Vec<Dict<'py>>> {
    knowledge_document_views(&db(ident.py())?, ident)
}

#[pyfunction]
fn knowledge_list_bases(py: Python<'_>, uid: i64) -> PyResult<List<'_>> {
    knowledge_owner_bases(&db(py)?, uid, admin(py, uid)?)
}

#[pyfunction]
fn knowledge_list_shared(py: Python<'_>) -> PyResult<List<'_>> {
    knowledge_shared_catalog(&db(py)?)
}

#[pyfunction]
fn knowledge_chat_sources<'py>(uid: &Obj<'py>, chat_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    knowledge_linked_bases(&db(uid.py())?, uid, chat_id, &visible(uid.py())?)
}

#[pyfunction]
fn knowledge_big_attachments<'py>(chat_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    knowledge_attachment_index(&db(chat_id.py())?, chat_id)
}

#[pyfunction]
fn knowledge_can_search(uid: i64, chat_id: &Obj<'_>) -> PyResult<bool> {
    let py = chat_id.py();
    knowledge_available(&db(py)?, uid, admin(py, uid)?, chat_id)
}

#[pyfunction]
fn knowledge_document_scope<'py>(
    uid: i64,
    kb_ids: &Obj<'py>,
    attachment_ids: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = kb_ids.py();
    knowledge_load_scope(&db(py)?, uid, kb_ids, attachment_ids, &visible(py)?)
}

#[pyfunction]
fn knowledge_match(query: &Obj<'_>) -> PyResult<String> {
    let py = query.py();
    let text = py
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", query))?;
    Ok(fts_query(
        text.extract()?,
        py.import("knowledge")?.getattr("QUERY_WORDS")?.extract()?,
        true,
    ))
}

#[pyfunction]
fn knowledge_nearest<'py>(
    reader: &Obj<'py>,
    vector: &[u8],
    queries: (String, String, List<'py>),
) -> PyResult<Vec<i64>> {
    let count = reader
        .py()
        .import("knowledge")?
        .getattr("CANDIDATES")?
        .extract()?;
    reader_call(reader, |conn| {
        knowledge_vector_matches(conn, vector, queries, count)
    })
}

#[pyfunction]
fn knowledge_chunk_hash(text: &Obj<'_>) -> PyResult<String> {
    sha256_hex(&text.call_method1("encode", ("utf-8",))?)
}

#[pyfunction]
fn knowledge_hits_view<'py>(hits: &Obj<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = hits.py();
    knowledge_citations(
        &db(py)?,
        hits,
        &py.import("knowledge")?.getattr("_chunk_hash")?,
    )
}

#[pyfunction]
fn knowledge_chunk<'py>(
    uid: &Obj<'py>,
    chat_id: &Obj<'py>,
    doc_id: &str,
    n: &Bound<'py, PyInt>,
) -> PyResult<Option<Dict<'py>>> {
    let py = uid.py();
    knowledge_read_chunk(
        &db(py)?,
        uid,
        chat_id,
        doc_id,
        n,
        &visible(py)?,
        layout(py)?,
    )
}

#[pyfunction]
fn knowledge_doc_head<'py>(doc_id: &str, name: &Obj<'py>, k: i64) -> PyResult<List<'py>> {
    let py = name.py();
    knowledge_document_start(
        &db(py)?,
        doc_id,
        name,
        k,
        &py.import("knowledge")?.getattr("Hit")?,
    )
}

fn as_list<'py>(values: &Obj<'py>) -> PyResult<List<'py>> {
    let list = PyList::empty(values.py());
    list.call_method1("extend", (values,))?;
    Ok(list)
}

#[pyfunction]
fn knowledge_heads<'py>(att_ids: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = att_ids.py();
    knowledge_attachment_heads(
        &db(py)?,
        &as_list(att_ids)?,
        py.import("knowledge")?.getattr("TOP_K")?.extract()?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,att_id,name,text,vectors=true))]
fn knowledge_adopt_attachment<'py>(
    uid: &Obj<'py>,
    att_id: &Obj<'py>,
    name: Obj<'py>,
    text: Obj<'py>,
    vectors: bool,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("knowledge")?;
    let handlers = (
        py.import("uuid")?.getattr("uuid4")?,
        py.import("clock")?.getattr("NOW")?,
        app.getattr("index")?,
        app.getattr("kick")?,
    );
    let (doc, added) = knowledge_adopt(&db(py)?, uid, att_id, (name, text, vectors), handlers)?;
    if added {
        app.getattr("log")?.call_method1(
            "info",
            (
                "знания: вложение %s — документ %s",
                short(att_id.extract()?),
                short(doc.extract()?),
            ),
        )?;
    }
    Ok(doc)
}

#[pyfunction]
fn knowledge_release_attachments(att_ids: &Obj<'_>) -> PyResult<()> {
    let py = att_ids.py();
    let ids = json_encode(as_list(att_ids)?.as_any(), true, true, false, None, None)?;
    let count = knowledge_release_docs(&db(py)?, &ids)?;
    if count != 0 {
        py.import("knowledge")?
            .getattr("log")?
            .call_method1("info", ("знания: документов вложений целиком — %d", count))?;
    }
    Ok(())
}

#[pyfunction]
fn knowledge_base_name(py: Python<'_>, text: &str) -> PyResult<String> {
    let clean = knowledge_title(text);
    if clean.is_empty() {
        let app = py.import("knowledge")?;
        let issue = obj!(py, "code"=>"name","message"=>app.getattr("NAME_WORDS")?);
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (422, issue))?,
        ));
    }
    Ok(clean)
}

#[pyfunction]
fn knowledge_retry_document<'py>(
    owner: &Obj<'py>,
    kb_id: &Obj<'py>,
    doc_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = owner.py();
    let app = py.import("knowledge")?;
    let handlers = (
        app.getattr("_doc")?,
        app.getattr("_source_conn")?,
        app.getattr("kick")?,
    );
    knowledge_retry_checked(
        &db(py)?,
        owner,
        kb_id,
        doc_id,
        layout(py)?,
        handlers,
        &app.getattr("HTTPException")?,
    )?;
    app.call_method1("_documents", (doc_id,))?.get_item(0)
}

#[pyfunction]
fn knowledge_purge(user_id: &Obj<'_>, id: &Obj<'_>, document: bool) -> PyResult<()> {
    let py = user_id.py();
    let (count, message) = if document {
        (
            knowledge_purge_doc(&db(py)?, id, user_id)?,
            "знания: документ %s удалён окончательно",
        )
    } else {
        (
            knowledge_purge_base(&db(py)?, id, user_id)?,
            "знания: база %s удалена окончательно",
        )
    };
    if count != 0 {
        py.import("knowledge")?
            .getattr("log")?
            .call_method1("info", (message, short(id.extract()?)))?;
    }
    Ok(())
}

#[pyfunction]
fn knowledge_assign_bases<'py>(
    uid: &Obj<'py>,
    chat_id: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("knowledge")?;
    let wanted = knowledge_replace_bases(
        &db(py)?,
        uid,
        chat_id,
        ids,
        &visible(py)?,
        &app.getattr("HTTPException")?,
        &app.getattr("GONE")?,
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: баз знаний %d",
            short(chat_id.extract()?),
            wanted.len(),
        ),
    )?;
    Ok(obj!(py,"kb_ids"=>wanted))
}

#[pyfunction]
fn knowledge_require_document<'py>(uid: i64, doc_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = doc_id.py();
    if let Some(row) = knowledge_visible_document(&db(py)?, uid, doc_id, &visible(py)?)? {
        return Ok(row);
    }
    let app = py.import("knowledge")?;
    Err(PyErr::from_value(app.call_method1(
        "HTTPException",
        (404, app.getattr("DOC_GONE")?),
    )?))
}

#[pyfunction]
#[pyo3(signature=(doc_id,conn=None))]
fn knowledge_contents<'py>(doc_id: &Obj<'py>, conn: Option<Obj<'py>>) -> PyResult<Obj<'py>> {
    let py = doc_id.py();
    knowledge_read_text(&connection(py, conn)?, doc_id, layout(py)?.1 as isize)
}

#[pyfunction]
fn knowledge_whole_document<'py>(uid: i64, doc_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = doc_id.py();
    let doc = py
        .import("knowledge_records")?
        .call_method1("document", (uid, doc_id))?;
    knowledge_read_full(
        &db(py)?,
        doc_id,
        &doc.get_item("name")?,
        layout(py)?.1 as isize,
    )
}

#[pyfunction]
fn knowledge_check_sheet(uid: i64, doc_id: &Obj<'_>) -> PyResult<()> {
    let py = doc_id.py();
    let app = py.import("knowledge_records")?;
    let doc = app.call_method1("document", (uid, doc_id))?;
    let name = doc.get_item("name")?;
    if !name.extract::<&str>()?.to_lowercase().ends_with(".xlsx") {
        let detail = obj!(py,"code"=>"format","message"=>"выберите книгу XLSX");
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (422, detail))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn knowledge_lookup_page<'py>(
    conn: &Obj<'py>,
    uid: i64,
    bases: &Obj<'py>,
    body: &Obj<'py>,
    today: &str,
) -> PyResult<Dict<'py>> {
    let py = conn.py();
    let app = py.import("knowledge_records")?;
    let limit = app.getattr("MAX_MATCHES")?.extract()?;
    match knowledge_record_page(conn, uid, bases, body, today, layout(py)?, limit) {
        Err(err) if err.is_instance_of::<PyOverflowError>(py) => {
            let detail = obj!(py,"code"=>"too_large","message"=>err.value(py).str()?);
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (413, detail))?,
            ))
        }
        result => result,
    }
}

#[pyfunction]
fn knowledge_read_records<'py>(
    reader: &Obj<'py>,
    uid: i64,
    bases: &Obj<'py>,
    body: &Obj<'py>,
    today: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    reader_call(reader, |conn| {
        conn.py()
            .import("knowledge_records")?
            .call_method1("_lookup", (conn, uid, bases, body, today))
    })
}

#[pyfunction]
fn knowledge_verify_deadline(reader: &Obj<'_>, doc: &Obj<'_>, key: &str) -> PyResult<bool> {
    let overlap = layout(reader.py())?.1 as isize;
    reader_call(reader, |conn| {
        knowledge_deadline_present(conn, doc, key, overlap)
    })
}

#[pyfunction]
fn work_read_records(
    reader: &Obj<'_>,
    uid: i64,
    bases: &Obj<'_>,
    queries: &Obj<'_>,
    today: &Obj<'_>,
) -> PyResult<Py<PyDict>> {
    reader_call(reader, |conn| work_lookup(conn, uid, bases, queries, today))
}

#[pyfunction]
fn knowledge_download_original(request: Value, doc_id: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let uid = request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?;
                py.import("knowledge_records")?
                    .call_method1("read_original", (uid, doc_id))
            })
            .await?;
        Python::attach(|py| {
            let pair = result.bind(py);
            py.import("auth")?.call_method1("recheck", (request,))?;
            let name = pair.get_item(0)?.get_item("name")?;
            let headers = obj!(py,"Content-Disposition"=>py.import("media")?.call_method1("disposition",(name,))?,"Cache-Control"=>"no-store");
            py.import("knowledge_records")?
                .call_method(
                    "Response",
                    (pair.get_item(1)?,),
                    Some(&obj!(py,
                "media_type"=>"application/octet-stream","headers"=>headers)),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn knowledge_excel_request(request: Value, doc_id: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = py.import("knowledge_records")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()?;
            knowledge_check_sheet(uid, doc_id.bind(py))?;
            // Только маскированный индекс. Оригинал может содержать закрытые поля.
            let table = m.getattr("table_analysis")?.unbind();
            let operation =
                crate::integration_flows::knowledge_sheet(uid, doc_id, body, request, table);
            let adapter = py.import("studio_native")?;
            adapter.call_method1(
                "scoped",
                (
                    m.getattr("SEARCH_SLOTS")?,
                    adapter.getattr("execute")?,
                    operation,
                ),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_download_original, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_excel_request, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_split_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_current_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_shared_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_blocked_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_connection, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_source_off, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_vectors_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_private_attachment, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_pack_vector, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_index_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_complete_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_queue_vectors, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_visible_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_documents_for, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_list_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_list_shared, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_chat_sources, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_big_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_can_search, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_document_scope, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_match, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_nearest, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_chunk_hash, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_hits_view, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_doc_head, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_heads, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_adopt_attachment, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_release_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_base_name, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_retry_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_purge, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_assign_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_require_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_contents, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_whole_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_check_sheet, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_lookup_page, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_read_records, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_verify_deadline, m)?)?;
    m.add_function(wrap_pyfunction!(work_read_records, m)?)
}
