//! Допустимость передачи файлов MCP. Получатель, согласие и политика читаются заново при каждом обращении.
use crate::agent_json::json_decode;
use crate::attachments::{chat_previews, consent_view, document_result};
use crate::dialog_rules::mcp_file_delivery;
use crate::discovery::mcp_candidates;
use crate::mcp_attachments::{mcp_result_entry, mcp_result_servers};
use crate::mcp_source_rules::{mcp_media_tool, mcp_upload_limit};
use crate::mcp_work::{mcp_transfer_candidates, transfer_tools};
use crate::sqlite::{Db, Obj};
use crate::tool_policy::mcp_copy_allowed;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type ResultChecks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type UploadChecks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type TransferChecks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Delivery<'py> = (&'static str, Obj<'py>, Dict<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn mcp_dialog_consent<'py>(row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let raw = row.get_item("mcp_file_consent")?;
    if raw.is_truthy()? {
        if let Ok(data) = json_decode(&raw)?.cast_into::<PyDict>() {
            return Ok(data);
        }
    }
    Ok(PyDict::new(row.py()))
}

#[pyfunction]
pub(super) fn mcp_media_targets<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    connection: &Obj<'py>,
    upload: &Obj<'py>,
    checks: UploadChecks<'py>,
) -> PyResult<List<'py>> {
    let conn = connection.call1((uid, row.get_item("connection_id")?))?;
    if conn.is_none()
        || !conn.getattr("proxied")?.is_truthy()?
        || conn.getattr("cleaner")?.is_truthy()?
        || conn.getattr("routed")?.is_truthy()?
    {
        return Ok(PyList::empty(uid.py()));
    }
    mcp_upload_servers(uid, row, &conn, upload, &mcp_dialog_consent(row)?, checks)
}

#[pyfunction]
pub(crate) fn mcp_media_limit<'py>(
    found: &Obj<'py>,
    item: &Obj<'py>,
    row: &Obj<'py>,
    upload: &Obj<'py>,
    maximum: &Obj<'py>,
    blocked: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some(limit) = mcp_upload_limit(found, maximum)? else {
        return Ok(None);
    };
    let tool = mcp_media_tool(found, upload)?;
    Ok(blocked.call1((item, tool, row))?.is_none().then_some(limit))
}

#[pyfunction]
pub(super) fn mcp_file_permissions<'py>(
    uid: &Obj<'py>,
    data: &Dict<'py>,
    refused: &str,
    servers: &Obj<'py>,
    stamp: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if data.is_empty() {
        return Ok(PyDict::new(uid.py()));
    }
    let stamps = PyList::empty(uid.py());
    for row in servers.call1((uid,))?.try_iter()? {
        let row = row?;
        stamps.append((
            row.get_item("id")?,
            stamp.call1((row.get_item("secret_enc")?,))?,
        ))?;
    }
    consent_view(data, &stamps, refused)
}

#[pyfunction]
pub(super) fn mcp_file_candidates<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    limit: usize,
    messages: &Obj<'py>,
    refused_turns: &Obj<'py>,
) -> PyResult<List<'py>> {
    let chat = task.getattr("chat_id")?;
    let excluded = refused_turns.call1((messages.call1((&chat,))?, task.getattr("model")?))?;
    let refused = excluded.sub(PySet::new(db.py(), [task.getattr("user_message_id")?])?)?;
    let count = limit.into_pyobject(db.py())?;
    let queries = mcp_transfer_candidates(&chat, &task.getattr("user_id")?, &count)?;
    let attachments = db.call_method1("execute", queries.get_item(0)?.cast_into::<PyTuple>()?)?;
    let media = db.call_method1("execute", queries.get_item(1)?.cast_into::<PyTuple>()?)?;
    mcp_candidates(&attachments, &media, &refused, limit)
}

#[pyfunction]
pub(super) fn mcp_file_allowed<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    sid: &Obj<'py>,
    stamp: &Obj<'py>,
    item: &Obj<'py>,
    transfer: Pair<'py>,
    checks: TransferChecks<'py>,
) -> PyResult<bool> {
    let (tools, file) = transfer;
    let (cleaner, policy, sources, consent, allowed, blocked) = checks;
    let uid = task.getattr("user_id")?;
    let row = db.one(
        "SELECT * FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (task.getattr("chat_id")?, &uid),
    )?;
    if row.is_none()
        || !item.get_item("enabled")?.is_truthy()?
        || !sources
            .call_method1("stamp", (item.get_item("secret_enc")?,))?
            .eq(stamp)?
    {
        return Ok(false);
    }
    if cleaner
        .call_method1("dialog_routed", (&uid, row.get_item("connection_id")?))?
        .is_truthy()?
    {
        return Ok(false);
    }
    let has_file = file.is_truthy()?;
    let protected = row.get_item("protected_used")?.is_truthy()?
        || has_file
            && policy
                .call_method1("media_is_protected", (&uid, file.get_item("media_id")?))?
                .is_truthy()?;
    if protected
        && !policy
            .call_method1("mcp_model_trusted", (item,))?
            .is_truthy()?
    {
        return Ok(false);
    }
    if has_file {
        if file.get_item("key")?.eq("attachment_id")?
            && cleaner
                .call_method1("attachment_routed", (file.get_item("id")?,))?
                .is_truthy()?
        {
            return Ok(false);
        }
        if !db.one("SELECT 1 FROM attachments WHERE user_id=? AND media_id=? AND cleaner_used=1 LIMIT 1",(&uid,file.get_item("media_id")?))?.is_none(){return Ok(false);}
    }
    let off = sources
        .call_method1("tool_state", (row.get_item("mcp_tools_off")?,))?
        .get_item(0)?;
    if !sources
        .call_method1("dialog_servers", (&uid, &row, task.getattr("conn")?))?
        .contains(sid)?
        || !consent
            .call1((&row,))?
            .call_method1("get", (sid.str()?,))?
            .eq(stamp)?
    {
        return Ok(false);
    }
    transfer_tools(&uid, sid, &tools, off.cast::<PyDict>()?, &allowed, |tool| {
        Ok(!blocked.call1((item, tool, &row))?.is_none())
    })
}

#[pyfunction]
fn mcp_upload_servers<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    upload: &Obj<'py>,
    consent: &Dict<'py>,
    checks: UploadChecks<'py>,
) -> PyResult<List<'py>> {
    let (sources, lookup, invalid, trusted, allowed) = checks;
    let off = sources
        .call_method1("tool_state", (row.get_item("mcp_tools_off")?,))?
        .get_item(0)?;
    let found = PyList::empty(uid.py());
    for sid in sources
        .call_method1("dialog_servers", (uid, row, conn))?
        .try_iter()?
    {
        let sid = sid?;
        let item = match lookup.call1((uid, &sid)) {
            Ok(v) => v,
            Err(e) if e.matches(uid.py(), &invalid)? => continue,
            Err(e) => return Err(e),
        };
        if item.get_item("enabled")?.is_truthy()?
            && (!row.get_item("protected_used")?.is_truthy()?
                || trusted.call1((&item,))?.is_truthy()?)
            && consent
                .call_method1("get", (sid.str()?,))?
                .eq(sources.call_method1("stamp", (item.get_item("secret_enc")?,))?)?
            && !off
                .call_method1("get", (&sid, PyTuple::empty(uid.py())))?
                .contains(upload)?
            && allowed.call1((uid, &sid, upload))?.is_truthy()?
        {
            found.append(item)?;
        }
    }
    Ok(found)
}

#[pyfunction]
pub(super) fn mcp_step_files<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    step: &Dict<'py>,
    servers: &Obj<'py>,
    preview: &Obj<'py>,
    tools: &Dict<'py>,
    handlers: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (available, allowed, stamp) = handlers;
    if step.call_method1("get", ("files",))?.is_truthy()? {
        if !preview.is_none() && !row.get_item("protected_used")?.is_truthy()? {
            return chat_previews(step, preview);
        }
        return Ok(step.clone());
    }
    if !step.call_method1("get", ("kind",))?.eq("mcp")? || step.contains("error")? {
        return Ok(step.clone());
    }
    let tool = step.call_method1("get", ("tool",))?;
    let text = step.call_method1("get", ("text", ""))?;
    let Some(entry) = document_result(&tool, text.extract()?, tools)? else {
        return Ok(step.clone());
    };
    let servers = if servers.is_none() {
        available.call1((uid, row))?
    } else {
        servers.clone()
    };
    let matches = servers.call_method1(
        "get",
        (
            step.call_method1("get", ("server",))?,
            PyTuple::empty(uid.py()),
        ),
    )?;
    if matches.len()? != 1 {
        return Ok(step.clone());
    }
    let server = matches.get_item(0)?;
    let sid = server.get_item("id")?;
    if !allowed.call1((uid, &sid, tool))?.is_truthy()? {
        return Ok(step.clone());
    }
    let result = step.copy()?;
    result.set_item("sid", sid)?;
    result.set_item("stamp", stamp.call1((server.get_item("secret_enc")?,))?)?;
    result.set_item("files", PyList::new(uid.py(), [entry])?)?;
    Ok(result)
}

#[pyfunction]
pub(super) fn mcp_chat_servers<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    connection: &Obj<'py>,
    sources: &Obj<'py>,
    servers: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let conn = connection.call1((uid, row.get_item("connection_id")?))?;
    let ids = PySet::empty(uid.py())?;
    for sid in sources.call1((uid, row, conn))?.try_iter()? {
        ids.add(sid?)?;
    }
    if ids.is_empty() {
        return Ok(PyDict::new(uid.py()));
    }
    let options = obj!(uid.py(),"enabled_only"=>true);
    mcp_result_servers(&ids, &servers.call((uid,), Some(&options))?)
}

#[pyfunction]
pub(super) fn mcp_copy_source<'py>(
    task: &Obj<'py>,
    step: &Obj<'py>,
    allowed: &Obj<'py>,
    chat_row: &Obj<'py>,
    lookup: &Obj<'py>,
    stamp: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if task.getattr("protected")?.is_truthy()? {
        return Ok(None);
    }
    let uid = task.getattr("user_id")?;
    let sid = step.get_item("sid")?;
    if !allowed
        .call1((&uid, &sid, step.get_item("tool")?))?
        .is_truthy()?
    {
        return Ok(None);
    }
    let row = chat_row.call1((&uid, task.getattr("chat_id")?))?;
    if row.get_item("protected_used")?.is_truthy()? {
        return Ok(None);
    }
    let server = lookup.call1((uid, sid))?;
    Ok(mcp_copy_allowed(&server, step, stamp)?.then_some(server))
}

#[pyfunction]
pub(crate) fn mcp_copy_title<'py>(
    entry: &Dict<'py>,
    paths: &Dict<'py>,
    extensions: &Dict<'py>,
    normalize: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let mut mime = entry.as_any().get_item("mime")?;
    if let Some(path) = entry.get_item("path")? {
        let raw = path.extract::<&str>()?;
        let suffix = raw.rfind('.').map_or(raw, |i| &raw[i..]).to_lowercase();
        if let Some(value) = paths.get_item(suffix)? {
            mime = value;
        }
    }
    let mut name = entry.call_method1("get", ("name",))?;
    if !name.is_truthy()? {
        let extension = extensions.call_method1("get", (&mime, ".bin"))?;
        name = PyString::new(entry.py(), "result").add(extension)?;
    }
    Ok((mime, normalize.call1((name,))?))
}

#[pyfunction]
pub(crate) fn mcp_locate_result<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    position: Triple<'py>,
    preview: bool,
    inline: &Obj<'py>,
    checks: ResultChecks<'py>,
) -> PyResult<Option<Delivery<'py>>> {
    let (message, step, index) = position;
    let (resolve, lookup, stamp, allowed) = checks;
    let found = db.one(
        "SELECT tools FROM messages WHERE id = ? AND chat_id = ?",
        (message, row.get_item("id")?),
    )?;
    if found.is_none() {
        return Ok(None);
    }
    let raw = found.get_item("tools")?;
    if !raw.is_truthy()? {
        return Ok(None);
    }
    let steps = json_decode(&raw)?;
    if step.lt(0)? || step.ge(steps.len()?)? {
        return Ok(None);
    }
    let selected = steps.get_item(step)?;
    if !selected.is_instance_of::<PyDict>() {
        return Ok(None);
    }
    let item = resolve.call1((uid, row, selected))?.cast_into::<PyDict>()?;
    let Some(entry) = mcp_result_entry(&item, &index)? else {
        return Ok(None);
    };
    let server = lookup.call1((uid, item.as_any().get_item("sid")?))?;
    if !server.get_item("enabled")?.is_truthy()?
        || !stamp
            .call1((server.get_item("secret_enc")?,))?
            .eq(item.call_method1("get", ("stamp",))?)?
    {
        return Ok(None);
    }
    let tool = item.call_method1("get", ("tool", ""))?;
    if !allowed
        .call1((uid, server.get_item("id")?, tool))?
        .is_truthy()?
    {
        return Ok(None);
    }
    let local = entry.call_method1("get", ("local_media",))?;
    let current = local.is_truthy()?
        && !db
            .one(
                "SELECT 1 FROM media WHERE id=? AND user_id=?",
                (&local, uid),
            )?
            .is_none();
    let protected = row.get_item("protected_used")?.is_truthy()?
        || server.get_item("protected")?.is_truthy()?;
    let mode = mcp_file_delivery(
        current,
        protected,
        preview,
        &entry.call_method1("get", ("mime",))?,
        inline,
    )?;
    if mode == "gone" {
        return Ok(None);
    }
    Ok(Some((
        mode,
        local,
        entry,
        server,
        item.call_method1("get", ("tool",))?,
    )))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_dialog_consent, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_targets, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_limit, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_permissions, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_step_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_copy_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_copy_title, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_locate_result, m)?)?;
    Ok(())
}
