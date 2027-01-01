//! Отбор и повторная проверка MCP, передача вложений, переходы Cleaner и Open WebUI.
use crate::cleaner_context::cleaner_parent;
use crate::cleaner_store::cleaner_context_existing;
use crate::instructions::mcp_card;
use crate::mcp_attachments::mcp_file_consent;
use crate::mcp_catalogue::mcp_headers;
use crate::mcp_delivery::mcp_output;
use crate::mcp_exchange::{mcp_call_files, mcp_row_query, mcp_rows_query, mcp_session_current};
use crate::mcp_registry::mcp_catalog_rule;
use crate::mcp_work::{mcp_history_item_query, mcp_transfer_files, mcp_transfer_query};
use crate::owui_socket::{owui_draft_cleanup, owui_sent};
use crate::sqlite::{Db, Obj};
use crate::tool_policy::mcp_upload_refusal;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type UploadInputs<'py> = (List<'py>, Obj<'py>, Dict<'py>);
type UploadOutput<'py> = (List<'py>, List<'py>, Dict<'py>);
type Upload<'py> = (Obj<'py>, Obj<'py>, List<'py>, Obj<'py>, bool);
type Resolution<'py> = (Option<Obj<'py>>, Option<Obj<'py>>);

#[pyfunction]
pub(super) fn mcp_get_server<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    own: bool,
    gate: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let scope = if own {
        None
    } else {
        Some(gate.call1((uid,))?.extract()?)
    };
    let (sql, args) = mcp_row_query(uid, sid, scope)?;
    db.one(&sql, args)
}

#[pyfunction]
pub(super) fn mcp_list_servers<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    enabled: bool,
    gate: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let scope = gate.call1((uid,))?.extract()?;
    let (sql, args) = mcp_rows_query(uid, scope, enabled, &db.py().None().into_bound(db.py()))?;
    db.all(&sql, args)
}

#[pyfunction]
pub(super) fn mcp_server_card<'py>(
    db: &Obj<'py>,
    item: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let out = mcp_card(item, uid.is_none())?;
    if item.get_item("user_id")?.is_none() && uid.is_none() {
        let (mode, approved, observed) = mcp_catalog_rule(db, &item.get_item("id")?)?;
        out.set_item("default_new_tool_policy", mode)?;
        out.set_item("catalog_changed", approved.ne(observed)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mcp_current_headers<'py>(
    session: &Obj<'py>,
    item: &Obj<'py>,
    rpc: bool,
    forbidden: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if !mcp_session_current(session, item)? {
        return Ok(None);
    }
    let (secret, studio_user, headers) = handlers;
    let values = secret.call1((item,))?;
    let uid = session.getattr("uid")?;
    let user = if session.getattr("owner_id")?.is_none() && !uid.is_none() {
        studio_user.call1((uid, session.getattr("sid")?))?
    } else {
        item.py().None().into_bound(item.py())
    };
    mcp_headers(values.cast()?, forbidden, &user, session, rpc, &headers).map(Some)
}

#[pyfunction]
pub(super) fn mcp_invocation_ready<'py>(
    tools: &Obj<'py>,
    request: Four<'py>,
    args: &Obj<'py>,
    has_url: &Obj<'py>,
    reached: &Obj<'py>,
) -> PyResult<bool> {
    let (session, tool, spec, unified) = request;
    let (item, chat): Pair<'py> = tools
        .call_method1("_check_call", (&session, tool, spec, unified))?
        .extract()?;
    if chat.get_item("protected_used")?.is_truthy()? && has_url.call1((args,))?.is_truthy()? {
        return Ok(false);
    }
    let sid = session.getattr("sid")?;
    if item.get_item("protected")?.is_truthy()? {
        tools.getattr("protected")?.call_method1("add", (&sid,))?;
    }
    // Set reached only in the transport's final callback, never during the earlier preflight.
    if !reached.is_none() {
        tools.getattr("reached")?.call_method1("add", (&sid,))?;
        reached.set_item("sid", sid)?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_finish_call<'py>(
    result: &Dict<'py>,
    step: &Dict<'py>,
    source: Pair<'py>,
    formats: &Obj<'py>,
    limits: (usize, usize, usize),
    words: (&str, &str),
    handlers: Four<'py>,
) -> PyResult<()> {
    let (session, found) = source;
    let (json_head, sources, files, features) = handlers;
    let (unknown, text, images) =
        mcp_output(result, formats, limits, words.0, words.1, &json_head)?;
    if unknown {
        sources.call_method1("forget", (session.getattr("sid")?,))?;
    }
    let failed = result
        .get_item("isError")?
        .map(|v| v.is_truthy())
        .transpose()?
        .unwrap_or(false);
    let slice = PySlice::new(result.py(), 0, limits.0 as isize, 1);
    step.set_item(if failed { "error" } else { "text" }, text.get_item(slice)?)?;
    if !failed {
        let mut output = files.call_method1("result_files", (result,))?;
        if !output.is_truthy()? {
            output = mcp_call_files(&found, &session, step, &text, &files, &features)?.into_any();
        }
        if output.is_truthy()? {
            step.set_item(
                "stamp",
                sources.call_method1("stamp", (session.getattr("stamp")?,))?,
            )?;
            step.set_item("files", output)?;
        }
    }
    if !images.is_empty() {
        step.set_item("images", images)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_upload_issue<'py>(
    item: &Obj<'py>,
    tool: &Obj<'py>,
    row: &Obj<'py>,
    handlers: Triple<'py>,
    errors: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (sources, web_only, offered) = handlers;
    let rules = if item.get_item("user_id")?.is_none() {
        sources.call_method1("policy", (item.get_item("id")?,))?
    } else {
        PyDict::new(item.py()).into_any()
    };
    let selected = sources
        .call_method1("tool_state", (row.get_item("mcp_tools_off")?,))?
        .get_item(1)?;
    let restricted = web_only.call0()?.is_truthy()?;
    let web = row.get_item("web")?.is_truthy()?;
    let offer = offered
        .call1((item, tool, rules, web && !restricted))?
        .extract()?;
    mcp_upload_refusal(
        item,
        tool,
        selected.cast()?,
        offer,
        (web, restricted),
        errors,
    )
}

#[pyfunction]
pub(super) fn mcp_upload_target<'py>(
    uid: &Obj<'py>,
    item: &Obj<'py>,
    found: &Obj<'py>,
    inputs: UploadInputs<'py>,
    output: UploadOutput<'py>,
    checks: Four<'py>,
    handlers: Four<'py>,
) -> PyResult<Option<Upload<'py>>> {
    let (files, row, consent) = inputs;
    let (notes, steps, labels) = output;
    let (source_stamp, upload_tool, allowed, policy) = checks;
    let (artifact_transfer, blocked, clean, accepts_name) = handlers;
    let sid = item.get_item("id")?;
    let stamp = source_stamp.call1((item.get_item("secret_enc")?,))?;
    let upload = upload_tool.call1((found,))?;
    if !allowed
        .call1((uid, sid, upload.get_item("name")?))?
        .is_truthy()?
    {
        return Ok(None);
    }
    let trusted = policy
        .call_method1("mcp_model_trusted", (item,))?
        .is_truthy()?;
    let eligible = mcp_transfer_files(
        &files,
        trusted,
        &row.get_item("protected_used")?,
        uid,
        &policy.getattr("media_is_protected")?,
    )?;
    if eligible.is_empty() {
        return Ok(None);
    }
    let transfer = artifact_transfer.call1((found.getattr("tools")?,))?;
    let refusal = blocked.call1((item, &upload, row))?;
    let (note, step) =
        mcp_file_consent(item, &eligible, &refusal, &consent, &stamp, &clean, &labels)?;
    if let Some(note) = note {
        notes.append(note)?;
        if let Some(step) = step {
            steps.append(step)?;
        }
        return Ok(None);
    }
    let named = accepts_name
        .call1((PyList::new(item.py(), [&upload])?,))?
        .is_truthy()?;
    Ok(Some((stamp, upload, eligible, transfer, named)))
}

#[pyfunction]
pub(super) fn mcp_reuse_upload<'py>(
    db: &Obj<'py>,
    report: &Obj<'py>,
    file: &Obj<'py>,
    sid: &Obj<'py>,
    stamp: &Obj<'py>,
    timing: (Obj<'py>, f64),
) -> PyResult<bool> {
    if !report.call_method1("size_ok", (file,))?.is_truthy()? {
        return Ok(true);
    }
    let cutoff = timing.0.call0()?.extract::<f64>()? - timing.1;
    let py = db.py();
    let value = cutoff.into_pyobject(py)?.into_any();
    let query = mcp_transfer_query(file, sid, stamp, &value, &py.None().into_bound(py))?;
    let row = db
        .call_method1("execute", query.cast::<PyTuple>()?)?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok(false);
    }
    report.call_method1(
        "given_file",
        (file, row.get_item("path")?, row.get_item("artifact_id")?),
    )?;
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_save_upload<'py>(
    db: &Obj<'py>,
    report: &Obj<'py>,
    file: &Obj<'py>,
    sid: &Obj<'py>,
    stamp: &Obj<'py>,
    now: &Obj<'py>,
    done: &Obj<'py>,
) -> PyResult<()> {
    let query = mcp_transfer_query(file, sid, stamp, now, done)?;
    db.call_method1("execute", query.cast::<PyTuple>()?)?;
    report.call_method1(
        "given_file",
        (file, done.get_item("path")?, done.get_item("id")?),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_history_record<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
    id: &Obj<'py>,
    validate: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    validate.call1((section,))?;
    let (sql, args) = mcp_history_item_query(uid, section, id)?;
    db.one(&sql, args)
}

#[pyfunction]
pub(super) fn cleaner_route_owner<'py>(
    db: &Obj<'py>,
    resource: &str,
    item: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some(query) = cleaner_parent(resource, item, &db.py().None().into_bound(db.py()), true)?
    else {
        return Ok(None);
    };
    let row = db
        .call_method1("execute", query.cast::<PyTuple>()?)?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok(None);
    }
    let owner = row.get_item(0)?;
    Ok((!owner.is_none()).then_some(owner))
}

#[pyfunction]
pub(crate) fn cleaner_resolve_route<'py>(
    db: &Obj<'py>,
    key: Triple<'py>,
    config: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Resolution<'py>> {
    let owner = cleaner_route_owner(db, key.0.extract()?, &key.1)?;
    let remote = if owner.is_some() {
        cleaner_context_existing(
            db,
            key,
            &config.get_item("base_url")?,
            &config.get_item("key")?,
            decrypt,
            invalid,
        )?
    } else {
        None
    };
    Ok((owner, remote))
}

#[pyfunction]
fn owui_sent_files<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    items: &List<'py>,
    response: &Obj<'py>,
) -> PyResult<()> {
    let status = if response.is_none() {
        None
    } else {
        Some(response.getattr("status_code")?.extract()?)
    };
    if let Some((sql, args)) = owui_draft_cleanup(aid, items, status)? {
        db.run(&sql, args)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_delivery_state<'py>(
    body: &Dict<'py>,
    chat: &Obj<'py>,
    aid: &Obj<'py>,
    answer: &Obj<'py>,
    links: &Obj<'py>,
) -> PyResult<(bool, Option<Obj<'py>>)> {
    let (queued, found) = owui_sent(body, chat)?;
    if queued {
        links.call_method1("untrack", (aid, answer))?;
        let link = links.getattr("LINKS")?.call_method1("get", (aid,))?;
        if !link.is_none() {
            link.call_method1(
                "publish",
                (obj!(chat.py(),"type"=>"queued","chat_id"=>chat),),
            )?;
        }
    }
    Ok((queued, found))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_get_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_list_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_card, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_current_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_invocation_ready, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_finish_call, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_issue, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_target, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_reuse_upload, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_save_upload, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_record, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_route_owner, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_resolve_route, m)?)?;
    m.add_function(wrap_pyfunction!(owui_sent_files, m)?)?;
    m.add_function(wrap_pyfunction!(owui_delivery_state, m)?)?;
    Ok(())
}
