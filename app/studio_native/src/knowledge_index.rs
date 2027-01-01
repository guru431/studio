//! Базы знаний, жизненный цикл индекса и выдержки для пересказа.
use crate::agent_json::{default_json, json_decode};
use crate::instructions::knowledge_text;
use crate::knowledge_context::{knowledge_linked, knowledge_private, knowledge_quota_query};
use crate::knowledge_queries::{knowledge_chat_bases, knowledge_quota};
use crate::knowledge_store::{knowledge_catalog, knowledge_store_document};
use crate::knowledge_tasks::knowledge_head;
use crate::project_content::content_chat_bases;
use crate::sqlite::{Db, Obj, write_nested};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn knowledge_setting<'py>(db: &Obj<'py>, key: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let row = db.one("SELECT value FROM settings WHERE key = ?", (key,))?;
    if row.is_none() {
        return Ok(None);
    }
    let value = row.get_item(0)?;
    if value.is_truthy()? {
        json_decode(&value).map(Some)
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn knowledge_attachment_private<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    routed: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<bool> {
    let row = db.one(
        "SELECT d.attachment_id, c.protected_used, a.user_id, a.media_id FROM kb_documents d \
        LEFT JOIN attachments a ON a.id = d.attachment_id \
        LEFT JOIN messages m ON m.id = a.message_id LEFT JOIN chats c ON c.id = m.chat_id \
        WHERE d.id = ?",
        (doc,),
    )?;
    knowledge_private(&row, routed, protected)
}

#[pyfunction]
pub(super) fn knowledge_shared_catalog<'py>(db: &Obj<'py>) -> PyResult<List<'py>> {
    let rows=db.run("SELECT * FROM knowledge_bases WHERE user_id IS NULL AND deleted IS NULL ORDER BY created, rowid",())?;
    knowledge_catalog(db, &rows, true)
}

#[pyfunction]
pub(crate) fn knowledge_attachment_index<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let rows=db.run("SELECT d.id, d.attachment_id FROM kb_documents d JOIN attachments a ON a.id = d.attachment_id \
        WHERE d.deleted IS NULL AND a.message_id IN (SELECT id FROM messages WHERE chat_id = ?)",(chat,))?;
    knowledge_linked(&rows)
}

#[pyfunction]
pub(super) fn knowledge_document_start<'py>(
    db: &Obj<'py>,
    doc: &str,
    name: &Obj<'py>,
    k: i64,
    hit: &Obj<'py>,
) -> PyResult<List<'py>> {
    let rows = db.run(
        "SELECT n, text FROM kb_chunks WHERE doc_id = ? ORDER BY n LIMIT ?",
        (doc, k),
    )?;
    knowledge_head(&rows, doc, name, hit)
}

#[pyfunction]
pub(super) fn knowledge_attachment_heads<'py>(
    db: &Obj<'py>,
    ids: &List<'py>,
    k: i64,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(db.py());
    if ids.is_empty() {
        return Ok(out);
    }
    // One statement for the entire history. Seek by (doc_id, n) and stop at k
    // without ranking or loading the remaining chunks of very large documents.
    let rows=db.run(
        "SELECT a.key, a.value, c.n, c.text FROM json_each(?) a \
         JOIN kb_documents d ON d.id = (SELECT id FROM kb_documents WHERE attachment_id = a.value \
             AND deleted IS NULL ORDER BY rowid LIMIT 1) \
         LEFT JOIN kb_chunks c ON c.id IN (SELECT id FROM kb_chunks WHERE doc_id = d.id ORDER BY n LIMIT ?) \
         ORDER BY a.key, c.n",
         (default_json(ids)?,k))?;
    let mut group: Option<(usize, Obj<'py>)> = None;
    let mut chunks = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let key = row.get_item(0)?.extract::<usize>()?;
        if group.as_ref().is_none_or(|(index, _)| *index != key) {
            if let Some((_, id)) = group.take() {
                out.set_item(id, knowledge_text(std::mem::take(&mut chunks), true))?;
            }
            group = Some((key, row.get_item(1)?));
        }
        let number = row.get_item(2)?;
        if !number.is_none() {
            chunks.push((
                String::new(),
                number.extract()?,
                row.get_item(3)?.extract()?,
            ));
        }
    }
    if let Some((_, id)) = group {
        out.set_item(id, knowledge_text(chunks, true))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn knowledge_over_quota<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    limits: (u64, u64, u64),
    text: &Obj<'py>,
    original: &Obj<'py>,
    secrets: &Obj<'py>,
) -> PyResult<bool> {
    let (sql, args) = knowledge_quota_query(owner.clone());
    let row = db.one(sql, args)?;
    let usage = (
        row.get_item(0)?.extract()?,
        row.get_item(1)?.extract()?,
        row.get_item(2)?.extract()?,
    );
    knowledge_quota(usage, limits, text, original, secrets)
}

#[pyfunction]
pub(super) fn knowledge_index_state<'py>(
    db: &Obj<'py>,
    status: &Obj<'py>,
    doc: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE kb_documents SET state = ? WHERE id = ?",
        (status, doc),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn knowledge_has_queue<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM kb_documents WHERE state = 'queued' LIMIT 1",
        (),
    )
}

#[pyfunction]
pub(super) fn knowledge_attachment_doc<'py>(
    db: &Obj<'py>,
    attachment: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id, name FROM kb_documents WHERE attachment_id = ? AND deleted IS NULL",
        (attachment,),
    )
}

#[pyfunction]
pub(super) fn knowledge_adopt<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    attachment: &Obj<'py>,
    fields: (Obj<'py>, Obj<'py>, bool),
    handlers: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<(Obj<'py>, bool)> {
    let row = knowledge_attachment_doc(db, attachment)?;
    if !row.is_none() {
        return Ok((row.get_item("id")?, false));
    }
    let (uuid, clock, index, kick) = handlers;
    let (name, text, vectors) = fields;
    let id = uuid.call0()?.getattr("hex")?;
    let queued = write_nested(db, || {
        let fields = (name, text, clock.call0()?, vectors);
        knowledge_store_document(db, &id, attachment, uid, fields, None, &index)
    })?;
    if queued.is_truthy()? {
        kick.call0()?;
    }
    Ok((id, true))
}

#[pyfunction]
pub(super) fn knowledge_release_docs<'py>(db: &Obj<'py>, ids: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM kb_documents WHERE attachment_id IN (SELECT value FROM json_each(?))",
        (ids,),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn knowledge_owned_base<'py>(
    db: &Obj<'py>,
    kb: &Obj<'py>,
    owner: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM knowledge_bases WHERE id = ? AND user_id IS ? AND deleted IS NULL",
        (kb, owner),
    )
}

#[pyfunction]
pub(super) fn knowledge_live_doc<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    kb: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM kb_documents WHERE id = ? AND kb_id = ? AND deleted IS NULL",
        (doc, kb),
    )
}

#[pyfunction]
pub(super) fn knowledge_retry_index<'py>(db: &Obj<'py>, doc: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "UPDATE kb_documents SET state = 'queued' WHERE id = ? AND state = 'error'",
        (doc,),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn knowledge_purge_base<'py>(
    db: &Obj<'py>,
    kb: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "DELETE FROM knowledge_bases WHERE id = ? AND user_id IS ?",
        (kb, uid),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn knowledge_purge_doc<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "DELETE FROM kb_documents WHERE id = ? AND user_id IS ?",
        (doc, uid),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn knowledge_recycle_base<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    kb: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE knowledge_bases SET deleted = ? WHERE id = ?",
        (now, kb),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn knowledge_recycle_doc<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    doc: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE kb_documents SET deleted = ? WHERE id = ?",
        (now, doc),
    )?;
    Ok(())
}

#[pyfunction]
fn knowledge_active_chat<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid),
    )
}

#[pyfunction]
pub(super) fn knowledge_replace_bases<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    ids: &Obj<'py>,
    visible: &Obj<'py>,
    error: &Obj<'py>,
    gone: &Obj<'py>,
) -> PyResult<List<'py>> {
    if knowledge_active_chat(db, chat, uid)?.is_none() {
        let detail = obj!(db.py(), "code" => "gone", "message" => "такого диалога нет");
        return Err(PyErr::from_value(error.call1((404, detail))?));
    }
    let (wanted, rows) = knowledge_chat_bases(chat, ids)?;
    if visible.call1((uid, &wanted))?.len()? != wanted.len() {
        return Err(PyErr::from_value(error.call1((404, gone))?));
    }
    let pairs = PyList::new(db.py(), rows)?;
    write_nested(db, || content_chat_bases(db, chat, &pairs))?;
    Ok(wanted)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_adopt, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_replace_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_setting, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_attachment_private, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_shared_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_attachment_index, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_document_start, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_attachment_heads, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_over_quota, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_index_state, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_has_queue, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_attachment_doc, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_release_docs, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_owned_base, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_live_doc, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_retry_index, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_purge_base, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_purge_doc, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_recycle_base, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_recycle_doc, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_active_chat, m)?)?;
    Ok(())
}
