//! Сверка зеркал и привязка групп после проверки прав владельца на обеих сторонах.
use crate::{
    copies::{copy_computers, copy_groups},
    mirror_transfer::mirror_listing,
    mirror_view::mirror_peer,
    project_state::{mirror_candidates, mirror_compare, mirror_member},
    sqlite::{Db, Obj},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::collections::HashMap;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Attachment = ((i64, i64, Option<i64>), bool, i64, i64);

#[pyfunction]
pub(super) fn mirror_list_copies<'py>(
    db: &Obj<'py>,
    aid: i64,
    mine: &Obj<'py>,
    links: &Dict<'py>,
    jobs: &Dict<'py>,
    place: &Obj<'py>,
    policy: Option<(List<'py>, List<'py>)>,
) -> PyResult<Dict<'py>> {
    let items = PyList::empty(db.py());
    if mine.is_none() {
        let pending = db.one("SELECT 1 FROM mirror_copies WHERE agent=? AND (project IS NULL OR root IS NULL) LIMIT 1", (aid,))?;
        return mirror_listing(mine, &items, None, !pending.is_none());
    }
    let cid = mine.get_item("id")?;
    // Для списка нужны только времена пар, без чтения и распаковки состояний.
    let rows = db.run(
        "SELECT c.id, c.agent, c.root, c.location, a.name AS computer, p.synced FROM mirror_copies c \
         JOIN agents a ON a.id=c.agent LEFT JOIN mirror_pairs p ON p.a=min(c.id,?1) AND p.b=max(c.id,?1) \
         WHERE c.grp=?2 AND c.id<>?1 ORDER BY c.id", (&cid,mine.get_item("grp")?))?;
    for row in rows.try_iter()? {
        let row = row?;
        let online = links.contains(row.get_item("agent")?)?;
        let job = jobs.call_method1("get", ((&cid, row.get_item("id")?),))?;
        items.append(mirror_peer(
            &row,
            online,
            &place.call1((&row,))?,
            &row.get_item("synced")?,
            &job,
        )?)?;
    }
    mirror_listing(mine, &items, policy, false)
}

#[pyfunction]
pub(super) fn mirror_discovery<'py>(
    db: &Obj<'py>,
    uid: i64,
    aid: i64,
    pid: &Obj<'py>,
    destination: &Obj<'py>,
) -> PyResult<Tuple<'py>> {
    let mine = db.one(
        "SELECT grp FROM mirror_copies WHERE agent=? AND project=? ORDER BY id LIMIT 1",
        (aid, pid),
    )?;
    let own = if mine.is_none() {
        mine
    } else {
        mine.get_item(0)?
    };
    let copies = db.all("SELECT c.grp, c.agent, c.project, c.root, c.name_key, a.name AS computer FROM mirror_copies c \
        JOIN agents a ON a.id=c.agent WHERE a.user_id=? ORDER BY c.id", (uid,))?;
    let rows = db.run("SELECT id, name, user_id, has_pin FROM agents WHERE user_id=? AND id<>? AND (? IS NULL OR id=?) ORDER BY id",
        (uid, aid, destination, destination))?;
    let agents = mirror_candidates(&copies, &own, &rows)?;
    let groups = if agents.is_empty() {
        None
    } else {
        Some(copy_groups(&copies)?)
    };
    (agents, own, groups).into_pyobject(db.py())
}

#[pyfunction]
pub(super) fn mirror_forget_results(
    db: &Obj<'_>,
    jobs: &Dict<'_>,
    removed: Option<i64>,
) -> PyResult<()> {
    let mut present = HashMap::new();
    for pair in jobs.keys().iter() {
        if let Some(cid) = removed {
            if pair.contains(cid)? {
                jobs.del_item(pair)?;
            }
            continue;
        }
        for item in pair.try_iter()? {
            let cid = item?.extract::<i64>()?;
            let found = match present.get(&cid) {
                Some(seen) => *seen,
                None => {
                    let exists = !db
                        .one("SELECT 1 FROM mirror_copies WHERE id=?", (cid,))?
                        .is_none();
                    present.insert(cid, exists);
                    exists
                }
            };
            if !found {
                jobs.del_item(&pair)?;
                break;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_attach<'py>(
    groups: &Obj<'py>,
    source: (i64, Obj<'py>, Obj<'py>, Option<Dict<'py>>),
    target: Three<'py>,
    helpers: Three<'py>,
    transfers: &Dict<'py>,
    messages: (&str, &str),
) -> PyResult<Attachment> {
    let py = groups.py();
    let (uid, aid, pid, found) = source;
    let (body, project, folder) = target;
    let (at, named, refuse) = helpers;
    let (changed, busy) = messages;
    let failure = |code: &str, message: &str, data: Option<&Dict<'py>>| -> PyResult<Attachment> {
        Err(PyErr::from_value(refuse.call((409, code, message), data)?))
    };
    let get = |id: Obj<'py>| groups.call_method1("get", (id,));
    let members = |row: &Obj<'py>| groups.call_method1("members", (row.get_item("grp")?,));
    let mut current = groups.call_method1("find", (&aid, &pid))?;
    if let Some(addr) = &found {
        if current.is_none() {
            current = at.call1((
                &aid,
                addr.as_any().get_item("root")?,
                addr.as_any().get_item("name")?,
            ))?;
        }
        if !current.is_none() {
            let args = addr.copy()?;
            args.set_item("project", &pid)?;
            current = get(groups.call_method("place", (current.get_item("id")?,), Some(&args))?)?;
        }
    } else if current.is_none() {
        return failure("conflict", changed, None);
    }
    let dest = body.getattr("destination")?;
    let root = body.getattr("root")?;
    let name = body.getattr("name")?;
    let mut held = at.call1((&dest, &root, &name, &project))?;
    if !held.is_none() {
        let args =
            obj!(py, "project" => &project, "root" => &root, "name" => &name, "folder" => &folder);
        held = get(groups.call_method("place", (held.get_item("id")?,), Some(&args))?)?;
        // Дописывание адреса могло слить группы. Решение принимается по новой строке.
        if !current.is_none() {
            current = get(current.get_item("id")?)?;
        }
    }
    if held.is_none() {
        if current.is_none() {
            let group = groups.call_method1("create_group", (uid,))?;
            current = get(groups.call_method("add", (group, &aid, &pid), found.as_ref())?)?;
        } else if let Some(there) = mirror_member(&members(&current)?, &dest)? {
            let data = named.call1((there,))?;
            return failure(
                "exists",
                "на этом компьютере уже есть копия проекта",
                Some(data.cast()?),
            );
        }
        let grp = current.get_item("grp")?.extract::<i64>()?;
        let hid = groups
            .call_method1("add", (grp, dest, project, root, name, folder))?
            .extract::<i64>()?;
        return Ok((
            (hid, current.get_item("id")?.extract()?, None),
            false,
            hid,
            grp,
        ));
    }
    let hid = held.get_item("id")?.extract::<i64>()?;
    let grp = held.get_item("grp")?.extract::<i64>()?;
    if !current.is_none() && current.get_item("grp")?.eq(grp)? {
        return failure("exists", "эта папка уже зеркало этого проекта", None);
    }
    let group = members(&held)?;
    if !body.getattr("join")?.is_truthy()? {
        let computers = copy_computers(&group, held.get_item("agent")?.extract()?)?;
        return failure(
            "grouped",
            "папка уже входит в группу копий",
            Some(&obj!(py,"computers"=>computers)),
        );
    }
    if current.is_none() {
        let mut removed = None;
        if let Some(former) = mirror_member(&group, &aid)? {
            if !body.getattr("replace")?.is_truthy()? {
                let data = named.call1((former,))?;
                data.set_item("former", true)?;
                return failure(
                    "exists",
                    "в группе уже есть прежняя копия этого компьютера",
                    Some(data.cast()?),
                );
            }
            if transfers.contains(&aid)? {
                return failure("busy", busy, None);
            }
            let id = former.get_item("id")?.extract::<i64>()?;
            groups.call_method("remove", (id,), Some(&obj!(py,"prune"=>false)))?;
            removed = Some(id);
        }
        let cid = groups
            .call_method("add", (grp, aid, pid), found.as_ref())?
            .extract::<i64>()?;
        return Ok(((hid, cid, removed), false, cid, grp));
    }
    let other = current.get_item("grp")?.extract::<i64>()?;
    let clash = groups.call_method1("clashes", (grp, other))?;
    if clash.is_truthy()? {
        return failure(
            "conflict",
            "в обеих группах есть копии на одном компьютере — отвяжите лишнюю",
            Some(&obj!(py, "computers"=>clash)),
        );
    }
    groups.call_method1("merge", (grp, other))?;
    Ok((
        (hid, current.get_item("id")?.extract()?, None),
        true,
        other,
        grp,
    ))
}

#[pyfunction]
pub(super) fn mirror_tree_plan<'py>(
    scope: &Tuple<'py>,
    trees: (Obj<'py>, Obj<'py>),
    pair: &Obj<'py>,
    platforms: (Obj<'py>, Obj<'py>),
    history: (bool, Dict<'py>, Obj<'py>),
    handlers: Three<'py>,
) -> PyResult<Tuple<'py>> {
    let py = scope.py();
    let (source, target) = trees;
    let (platform, from) = platforms;
    let (collect, known, held) = history;
    let (parse, portable, held_from) = handlers;
    let reasons = PyDict::new(py);
    let args = obj!(py,"reasons"=>&reasons);
    let raw = parse.call((source,), Some(&args))?.cast_into::<PyDict>()?;
    let entries = portable
        .call1((raw.copy()?, &platform, from))?
        .cast_into::<PyDict>()?;
    let revisions = collect.then(|| PyDict::new(py));
    args.set_item("missing", true)?;
    args.set_item("revisions", revisions.as_ref())?;
    let current = parse
        .call((target,), Some(&args))?
        .extract::<Option<Dict<'py>>>()?;
    let versions = if held.is_none() {
        None
    } else {
        Some(held_from.call1((held,))?.cast_into::<PyDict>()?)
    };
    let (result, updates, remove) = mirror_compare(
        scope,
        &entries,
        current.clone(),
        pair,
        platform.eq("win32")?,
        versions,
        (revisions.clone(), known, reasons),
    )?;
    (result, raw, entries, current, updates, remove, revisions).into_pyobject(py)
}

#[pyfunction]
pub(super) fn mirror_checkpoint(
    mine: i64,
    comparison: &Obj<'_>,
    pair: &Obj<'_>,
) -> PyResult<Option<&'static str>> {
    if comparison.getattr("updates")?.is_truthy()? || comparison.getattr("remove")?.is_truthy()? {
        return Ok(None);
    }
    let previous = comparison.getattr("pair")?;
    let baseline = previous.getattr("state_y")?;
    let current = comparison.getattr("current")?;
    if baseline.is_none() && !current.is_none() {
        return Ok(Some("seal"));
    }
    if !comparison.getattr("revisions")?.is_none()
        && current.eq(&baseline)?
        && pair
            .call1((mine, comparison.getattr("copy")?))?
            .getattr("mark")?
            .eq(previous.getattr("mark")?)?
    {
        return Ok(Some("revisions"));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn mirror_check_policy<'py>(
    agents: &Obj<'py>,
    transfers: Option<&Dict<'py>>,
    values: (Obj<'py>, Obj<'py>),
    names: (Obj<'py>, Obj<'py>),
    require: &Obj<'py>,
) -> PyResult<bool> {
    let ids = PyDict::new(agents.py());
    for aid in agents.try_iter()? {
        let aid = aid?;
        if let Some(busy) = transfers {
            if busy.contains(&aid)? {
                return Ok(false);
            }
        }
        ids.set_item(aid, agents.py().None())?;
    }
    for (value, cap) in [(values.0, names.0), (values.1, names.1)] {
        if value.is_truthy()? {
            for (id, _) in &ids {
                require.call1((id, &cap))?;
            }
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mirror_copy_status<'py>(
    items: &List<'py>,
    inventories: &Obj<'py>,
    fetch: &Obj<'py>,
    status: &Obj<'py>,
) -> PyResult<()> {
    for item in items {
        let row = fetch.call1((item.get_item("id")?,))?;
        let (state, suggested) = status
            .call1((row, &item, inventories))?
            .extract::<(Obj<'py>, Obj<'py>)>()?;
        item.set_item("folder_state", state)?;
        item.set_item("suggested", suggested)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_inventory_error(reason: &Obj<'_>) -> &'static str {
    match reason.extract::<&str>() {
        Ok("closed" | "pin_needed" | "pin_locked") => "locked",
        Ok("offline") => "offline",
        _ => "unknown",
    }
}

#[pyfunction]
pub(super) fn mirror_reminder<'py>(
    words: &Dict<'py>,
    place: &Obj<'py>,
    agent: &Obj<'py>,
    mine: &Obj<'py>,
    other: &Obj<'py>,
) -> PyResult<(Dict<'py>, String, String)> {
    let body = PyDict::new(words.py());
    let name = agent.get_item("name")?;
    for (lang, text) in words {
        body.set_item(lang, text.call_method1("format", (place, &name))?)?;
    }
    Ok((
        body,
        format!(
            "code/{}/{}",
            mine.get_item("agent")?,
            mine.get_item("project")?
        ),
        format!("mirror-{}-{}", mine.get_item("id")?, other.get_item("id")?),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_list_copies, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_discovery, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_forget_results, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_attach, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_tree_plan, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_checkpoint, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_check_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_copy_status, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_inventory_error, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_reminder, m)?)?;
    Ok(())
}
