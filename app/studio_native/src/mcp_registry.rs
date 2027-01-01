//! Настройки и каталог MCP. Проверка актуальных допусков повторяется перед отправкой инструмента.
use crate::agent_json::{default_json, json_decode};
use crate::dialog_rules::mcp_search_allowed;
use crate::discovery::{mcp_defaults, mcp_offers};
use crate::mcp_catalogue::mcp_record_offers;
use crate::mcp_exchange::{
    mcp_discovered, mcp_policy_rows, mcp_present_ids, mcp_rows_query, mcp_visible_tools,
};
use crate::mcp_session::{mcp_catalog_tools, mcp_chat_tools};
use crate::sqlite::{Db, Obj};
use crate::tool_policy::{mcp_keep_fields, mcp_same_server, mcp_updated_fields};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Hints<'py> = (Obj<'py>, usize, usize);
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Rule<'py> = (String, Dict<'py>, Dict<'py>);
type Catalog<'py> = (Dict<'py>, (String, Dict<'py>), List<'py>);
type Selection<'py> = (Dict<'py>, Dict<'py>, Obj<'py>, bool);
type Limits = (usize, isize, usize, usize);
type Offers<'py> = (Obj<'py>, Hints<'py>, usize, Obj<'py>);

#[pyfunction]
pub(super) fn mcp_saved_fields<'py>(
    body: &Obj<'py>,
    old: &Obj<'py>,
    forbidden: &Obj<'py>,
    handlers: Handlers<'py>,
) -> PyResult<Obj<'py>> {
    let py = body.py();
    let (secret, address, encrypt, invalid) = handlers;
    let keep = mcp_keep_fields(body)?;
    let mut previous = if !old.is_none() && keep {
        secret.call1((old,))?.cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    let url = body.getattr("url")?;
    let moved = !previous.is_empty()
        && !address
            .call1((&url,))?
            .eq(address.call1((old.get_item("url")?,))?)?;
    let (token, headers) = mcp_updated_fields(body, &previous, moved, forbidden)?;
    let mut encrypted = None;
    if mcp_same_server(body, old)? {
        if !keep {
            previous = match secret.call1((old,)) {
                Ok(data) => data.cast_into::<PyDict>()?,
                Err(e) if e.matches(py, &invalid)? => PyDict::new(py),
                Err(e) => return Err(e),
            };
        }
        if token.eq(previous.call_method1("get", ("token",))?)?
            && headers.eq(previous.call_method1("get", ("headers", PyDict::new(py)))?)?
        {
            encrypted = Some(old.get_item("secret_enc")?);
        }
    }
    let raw = match encrypted {
        Some(value) if !value.is_none() => value,
        _ => {
            let value = obj!(py,"token"=>token,"headers"=>headers);
            encrypt.call1((default_json(&value)?,))?
        }
    };
    Ok((
        body.getattr("name")?.call_method0("strip")?,
        url,
        raw,
        u8::from(body.getattr("enabled")?.is_truthy()?),
    )
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
pub(super) fn mcp_add_server<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    values: &Bound<'py, PyTuple>,
    maximum: usize,
) -> PyResult<Option<Obj<'py>>> {
    let args = values.to_list();
    args.append(uid)?;
    args.append(uid)?;
    args.append(maximum)?;
    let cursor = db.run(
        "INSERT INTO mcp_servers(name,url,secret_enc,enabled,protected,dialog_default,\
                       default_new_tool_policy,user_id) SELECT ?,?,?,?,?,?,?,? \
                       WHERE (SELECT count(*) FROM mcp_servers WHERE user_id IS ?) < ?",
        args,
    )?;
    if cursor.getattr("rowcount")?.is_truthy()? {
        Ok(Some(cursor.getattr("lastrowid")?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn mcp_change_server<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    prior: &Obj<'py>,
    values: &Bound<'py, PyTuple>,
    protected: bool,
    protect: &Obj<'py>,
) -> PyResult<()> {
    let args = values.to_list();
    args.append(sid)?;
    args.append(uid)?;
    db.run("SAVEPOINT protect_mcp_source", ())?;
    let update = || -> PyResult<()> {
        db.run("UPDATE mcp_servers SET name=?,url=?,secret_enc=?,enabled=?,protected=?,dialog_default=?,\
                default_new_tool_policy=? WHERE id=? AND user_id IS ?",args)?;
        if !values.get_item(1)?.eq(prior.get_item("url")?)? {
            db.run(
                "DELETE FROM mcp_catalog_reviews WHERE server_id = ?",
                (sid,),
            )?;
        }
        if protected && !prior.get_item("protected")?.is_truthy()? {
            protect.call1((sid,))?;
        }
        Ok(())
    };
    let result = update().or_else(|error| {
        db.run("ROLLBACK TO protect_mcp_source", ())?;
        Err(error)
    });
    db.run("RELEASE protect_mcp_source", ())?;
    result
}

#[pyfunction]
pub(crate) fn mcp_catalog_rule<'py>(db: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Rule<'py>> {
    let row = db.one(
        "SELECT s.default_new_tool_policy, r.approved, r.observed FROM mcp_servers s \
                    LEFT JOIN mcp_catalog_reviews r ON r.server_id = s.id \
                    WHERE s.id = ? AND s.user_id IS NULL",
        (sid,),
    )?;
    let py = db.py();
    if row.is_none() || row.get_item("default_new_tool_policy")?.eq("inherit")? {
        return Ok(("inherit".to_owned(), PyDict::new(py), PyDict::new(py)));
    }
    let read = |field: &str| -> PyResult<Dict<'py>> {
        let raw = row.get_item(field)?;
        if raw.is_truthy()? {
            Ok(json_decode(&raw)?.cast_into::<PyDict>()?)
        } else {
            Ok(PyDict::new(py))
        }
    };
    Ok((
        row.get_item("default_new_tool_policy")?.extract()?,
        read("approved")?,
        read("observed")?,
    ))
}

#[pyfunction]
pub(super) fn mcp_load_selection<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    raw: &Obj<'py>,
    gate: &Obj<'py>,
) -> PyResult<List<'py>> {
    let ids = json_decode(raw)?;
    if !ids.is_truthy()? {
        return Ok(PyList::empty(db.py()));
    }
    let (sql, args) = mcp_rows_query(uid, gate.call1((uid,))?.extract()?, false, &ids)?;
    mcp_present_ids(&ids, &db.run(&sql, args)?)
}

#[pyfunction]
pub(super) fn mcp_dialog_set<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    maximum: usize,
    gate: &Obj<'py>,
) -> PyResult<List<'py>> {
    let explicit = mcp_load_selection(db, uid, &row.get_item("mcp_ids")?, gate)?;
    if row.get_item("mcp_model_sid")?.is_none()
        && (conn.is_none()
            || !conn.getattr("proxied")?.is_truthy()?
            || conn.getattr("cleaner")?.is_truthy()?)
    {
        return Ok(explicit);
    }
    let off = PySet::empty(db.py())?;
    for id in json_decode(&row.get_item("mcp_off")?)?.try_iter()? {
        off.add(id?)?;
    }
    let none = db.py().None().into_bound(db.py());
    let (sql, args) = mcp_rows_query(uid, gate.call1((uid,))?.extract()?, true, &none)?;
    mcp_defaults(&explicit, &db.run(&sql, args)?, &off, maximum)
}

fn catalog<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    item: &Obj<'py>,
    found: &Obj<'py>,
    allowed: &Obj<'py>,
) -> PyResult<Catalog<'py>> {
    let sid = item.get_item("id")?;
    let rules = if item.get_item("user_id")?.is_none() {
        mcp_policy_rows(&db.run(
            "SELECT tool, open_world, confirm FROM mcp_tool_policy WHERE server_id = ?",
            (&sid,),
        )?)?
    } else {
        PyDict::new(db.py())
    };
    let (mode, approved, _) = mcp_catalog_rule(db, &sid)?;
    let visible = mcp_visible_tools(&found.getattr("tools")?, uid, &sid, allowed)?;
    Ok((rules, (mode, approved), visible))
}

#[pyfunction]
pub(super) fn mcp_catalog_selection<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    item: &Obj<'py>,
    found: &Obj<'py>,
    allowed: &Obj<'py>,
    hints: Hints<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let (rules, policy, visible) = catalog(db, uid, item, found, allowed)?;
    let tools = mcp_catalog_tools(&visible, &rules, policy, hints)?;
    Ok((rules, tools))
}

#[pyfunction]
pub(super) fn mcp_install_offers<'py>(
    db: &Obj<'py>,
    state: &Obj<'py>,
    items: &Obj<'py>,
    found: &Obj<'py>,
    selection: Selection<'py>,
    limits: Limits,
    handlers: Offers<'py>,
) -> PyResult<()> {
    let (off, on, upload, web) = selection;
    let (allowed, hints, maximum, note) = handlers;
    let sessions = state.getattr("sessions")?;
    let empty = PyTuple::empty(db.py());
    let uid = state.getattr("uid")?;
    for ((item, session), reply) in items
        .try_iter()?
        .zip(sessions.try_iter()?)
        .zip(found.try_iter()?)
    {
        let (item, session, reply) = (item?, session?, reply?);
        if !mcp_discovered(state, &item, &session, &reply)? {
            continue;
        }
        let (rules, policy, visible) = catalog(db, &uid, &item, &reply, &allowed)?;
        let sid = item.get_item("id")?;
        let selected = (
            off.call_method1("get", (&sid, &empty))?,
            on.call_method1("get", (&sid, &empty))?,
            upload.clone(),
        );
        let automatic =
            item.get_item("user_id")?.is_none() && !item.get_item("protected")?.is_truthy()?;
        let candidates = mcp_chat_tools(
            &visible,
            &rules,
            policy,
            hints.clone(),
            selected,
            web,
            automatic,
        )?;
        let server = item.get_item("name")?;
        let (offers, trimmed) = mcp_offers(
            server.cast::<PyString>()?,
            &candidates,
            &state.getattr("calls")?,
            limits,
        )?;
        mcp_record_offers(
            state,
            &server,
            &session,
            &reply,
            &offers,
            trimmed,
            (limits.0, maximum, note.clone()),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_permitted_source<'py>(
    uid: &Obj<'py>,
    conn: &Obj<'py>,
    item: &Obj<'py>,
    chat: &Obj<'py>,
    handlers: Handlers<'py>,
) -> PyResult<bool> {
    let (mcp_trusted, api_trusted, lookup, http_error) = handlers;
    if chat.get_item("protected_used")?.is_truthy()? && !mcp_trusted.call1((item,))?.is_truthy()? {
        return Ok(false);
    }
    if !item.get_item("protected")?.is_truthy()? {
        return Ok(true);
    }
    if !conn.is_none() {
        return api_trusted.call1((conn,))?.is_truthy();
    }
    let sid = chat.get_item("mcp_model_sid")?;
    if sid.is_none() {
        return Ok(false);
    }
    let py = uid.py();
    match lookup
        .call1((uid, sid))
        .and_then(|row| mcp_trusted.call1((row,)))
    {
        Ok(trusted) => trusted.is_truthy(),
        Err(e) if e.matches(py, &http_error)? && e.value(py).getattr("status_code")?.eq(404)? => {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn mcp_call_access<'py>(
    state: &Obj<'py>,
    session: &Obj<'py>,
    tool: &Obj<'py>,
    spec: &Obj<'py>,
    unified: bool,
    handlers: Handlers<'py>,
) -> PyResult<Obj<'py>> {
    let (sources, allowed, lookup, web_allowed) = handlers;
    let uid = state.getattr("uid")?;
    let conn = state.getattr("conn")?;
    let sid = session.getattr("sid")?;
    let issue = |reason: &str| PyString::new(state.py(), reason).into_any();
    let chat = state.call_method0("_chat")?;
    if chat.is_none()
        || !sources
            .call_method1("dialog_servers", (&uid, &chat, &conn))?
            .contains(&sid)?
    {
        return Ok(issue("server"));
    }
    let off = sources
        .call_method1("tool_state", (chat.get_item("mcp_tools_off")?,))?
        .get_item(0)?;
    if off
        .call_method1("get", (&sid, PyTuple::empty(state.py())))?
        .contains(tool)?
    {
        return Ok(issue("off"));
    }
    if !allowed.call1((&uid, &sid, tool))?.is_truthy()? {
        return Ok(issue("denied"));
    }
    let item = lookup.call1((&uid, &sid))?;
    if !item.get_item("enabled")?.is_truthy()?
        || !state
            .call_method1("_allowed_source", (&item, &chat))?
            .is_truthy()?
    {
        return Ok(issue("protected"));
    }
    let rules = if session.getattr("owner_id")?.is_none() {
        sources.call_method1("policy", (&sid,))?
    } else {
        PyDict::new(state.py()).into_any()
    };
    let web = chat.get_item("web")?.is_truthy()?
        && !chat.get_item("protected_used")?.is_truthy()?
        && web_allowed.call1((conn,))?.is_truthy()?;
    let offer = state.call_method1("_offered", (&item, spec, rules, web))?;
    if !offer.get_item(1)?.is_none() {
        return Ok(issue("web"));
    }
    if !mcp_search_allowed(unified, &offer.get_item(0)?, &item.get_item("protected")?)? {
        return Ok(issue("search"));
    }
    Ok((item, chat).into_pyobject(state.py())?.into_any())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_saved_fields, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_add_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_change_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_rule, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_load_selection, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_dialog_set, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_selection, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_install_offers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_permitted_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_call_access, m)?)?;
    Ok(())
}
