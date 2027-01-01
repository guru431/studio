//! Read one archive page on the server connection. The writer rechecks access
//! after compression and before handing out the actual bytes.
use crate::export_state::filtered_project;
use crate::record_pages::{archive_parts, archive_protected, archive_sources};
use crate::sqlite::{Db, Obj};
use crate::takeout::{self, filtered_chat};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn archive_settings<'py>(
    db: &Obj<'py>,
    user_id: i64,
    list_memory: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let owner = (user_id,);
    let user = db.one(
        "SELECT login, name, theme, views, screen_lock, memory_on, translate_tone FROM users \
                     WHERE id = ?",
        owner,
    )?;
    if user.is_none() {
        return Ok(None);
    }
    let data = PyDict::new(db.py());
    for (name, sql) in [
        (
            "connections",
            "SELECT id, name, kind, base_url FROM connections WHERE user_id = ? ORDER BY id",
        ),
        (
            "links",
            "SELECT section, connection_id, models FROM section_links WHERE user_id = ? ORDER BY section, connection_id",
        ),
        (
            "defaults",
            "SELECT section, connection_id, model FROM section_defaults WHERE user_id = ? ORDER BY section",
        ),
        (
            "presets",
            "SELECT * FROM presets WHERE user_id = ? ORDER BY created, id",
        ),
        (
            "roles",
            "SELECT * FROM chat_roles WHERE user_id = ? ORDER BY position, created, id",
        ),
        (
            "skills",
            "SELECT * FROM skills WHERE user_id = ? ORDER BY position, id",
        ),
        (
            "glossary",
            "SELECT term, translation FROM translate_glossary WHERE user_id = ? ORDER BY n",
        ),
    ] {
        data.set_item(name, db.run(sql, owner)?)?;
    }
    Ok(Some(takeout::takeout_settings(
        &user,
        data.as_any(),
        &list_memory.call1(owner)?,
    )?))
}

#[pyfunction]
pub(super) fn archive_chat<'py>(
    db: &Obj<'py>,
    user_id: i64,
    chat_id: &Obj<'py>,
    files: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let chat = db.one(
        "SELECT id, title, model, created, updated, protected_used, project_id FROM chats \
                     WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat_id, user_id),
    )?;
    if chat.is_none() {
        return Ok(None);
    }
    if chat.get_item("protected_used")?.is_truthy()? {
        let empty = PyTuple::empty(db.py()).into_any();
        return Ok(Some(takeout::takeout_chat(
            &chat, files, &empty, &empty, &empty,
        )?));
    }
    let attachments=db.run("SELECT id, message_id, kind, name, chars, text, media_id FROM attachments WHERE user_id = ? \
        AND message_id IN (SELECT id FROM messages WHERE unchosen = 0 AND chat_id = ?) ORDER BY created, rowid",
        (user_id,chat_id))?;
    let messages=db.run("SELECT id, role, content, status, model, created, tools, reasoning, reasoning_sec, todo, skill \
        FROM messages WHERE chat_id = ? AND unchosen = 0 ORDER BY created, rowid",(chat_id,))?;
    let media = db.run(
        "SELECT id, name, mime, size, created, media_id FROM chat_media \
        WHERE chat_id = ? AND user_id = ? AND deleted IS NULL ORDER BY created, rowid",
        (chat_id, user_id),
    )?;
    Ok(Some(filtered_chat(
        &chat,
        files,
        &attachments,
        &messages,
        &media,
        Some((user_id, protected)),
    )?))
}

#[pyfunction]
pub(super) fn archive_project<'py>(
    db: &Obj<'py>,
    user_id: i64,
    project: &Obj<'py>,
    files: &Obj<'py>,
    protected: &Obj<'py>,
    enabled: &Obj<'py>,
    list_memory: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let pid = project.get_item("id")?;
    let own = project.get_item("user_id")?.eq(user_id)?;
    let entries=db.run("WITH RECURSIVE tree(id) AS (SELECT id FROM chat_project_files WHERE project_id=? AND user_id=? \
        UNION SELECT f.parent_id FROM chat_project_files f JOIN tree ON f.id=tree.id WHERE f.parent_id IS NOT NULL) \
        SELECT id,parent_id,name,media_id,source_section,user_id FROM chat_project_files \
        WHERE project_id=? AND id IN tree ORDER BY created,id",(&pid,user_id,&pid))?;
    let scope = if project.get_item("inbox")?.is_truthy()? {
        None
    } else {
        Some(pid)
    };
    let active = own && enabled.call1((user_id, scope.as_ref()))?.is_truthy()?;
    let memory = if own && scope.is_some() {
        list_memory.call1((user_id, scope))?
    } else {
        PyList::empty(db.py()).into_any()
    };
    filtered_project(
        user_id,
        project,
        &entries,
        files,
        active,
        &memory,
        Some(protected),
    )
}

fn ids<'py>(rows: &Obj<'py>) -> PyResult<Obj<'py>> {
    let ids = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        ids.append(row?.get_item("id")?)?;
    }
    crate::agent_json::default_json(ids.as_any())
}

#[pyfunction]
pub(super) fn archive_knowledge<'py>(
    db: &Obj<'py>,
    user_id: i64,
    rows: &Obj<'py>,
    overlap: i64,
) -> PyResult<List<'py>> {
    if !rows.is_truthy()? {
        return Ok(PyList::empty(db.py()));
    }
    let documents = db.all(
        "SELECT id, kb_id, name, chars, state, created FROM kb_documents \
        WHERE user_id = ? AND deleted IS NULL AND kb_id IN (SELECT value FROM json_each(?)) \
        ORDER BY created, id",
        (user_id, ids(rows)?),
    )?;
    let chunks = db.run(
        "SELECT doc_id, n, text FROM kb_chunks WHERE doc_id IN (SELECT value FROM json_each(?)) \
        ORDER BY doc_id, n",
        (ids(&documents)?,),
    )?;
    takeout::takeout_knowledge(rows, &documents, &chunks, overlap)
}

#[pyfunction]
pub(super) fn archive_related<'py>(
    db: &Obj<'py>,
    kind: &str,
    uid: &Obj<'py>,
    rows: &Obj<'py>,
    files: &Obj<'py>,
    live: &str,
) -> PyResult<List<'py>> {
    let related = if rows.is_truthy()? {
        let (sql, args) = archive_parts(kind, uid, rows, live)?;
        db.run(&sql, args)?
    } else {
        PyTuple::empty(db.py()).into_any()
    };
    match kind {
        "voices" => takeout::takeout_voices(rows, files, &related),
        "transcripts" => takeout::takeout_transcripts(rows, files, &related),
        "scans" => takeout::takeout_scans(rows, files, &related),
        "translations" => takeout::takeout_translations(rows, files, &related),
        _ => Err(pyo3::exceptions::PyKeyError::new_err(kind.to_string())),
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn archive_readable<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    files: &Obj<'py>,
    value: &Obj<'py>,
    ids: &Obj<'py>,
    chat: &Obj<'py>,
    table: &Obj<'py>,
    policy: &Obj<'py>,
) -> PyResult<bool> {
    if !files.call_method0("readable")?.is_truthy()? {
        return Ok(false);
    }
    if ids.is_truthy()? {
        let (sql, args) = archive_sources(ids)?;
        if db.one(&sql, args)?.get_item(0)?.ne(ids.len()?)? {
            return Ok(false);
        }
    }
    if chat.is_truthy()?
        && !value.call_method1("get", ("protected",))?.is_truthy()?
        && db
            .one(
                "SELECT 1 FROM chats WHERE id = ? AND protected_used = 1",
                (chat,),
            )?
            .is_truthy()?
    {
        return Ok(false);
    }
    if table.is_truthy()? && value.is_truthy()? {
        let filter = policy.call1((table,))?;
        let (sql, args) = archive_protected(table.extract()?, uid, value, filter.extract()?)?;
        if db.one(&sql, args)?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(archive_settings, m)?)?;
    m.add_function(wrap_pyfunction!(archive_chat, m)?)?;
    m.add_function(wrap_pyfunction!(archive_project, m)?)?;
    m.add_function(wrap_pyfunction!(archive_knowledge, m)?)?;
    m.add_function(wrap_pyfunction!(archive_related, m)?)?;
    m.add_function(wrap_pyfunction!(archive_readable, m)?)?;
    Ok(())
}
