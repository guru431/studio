//! Состояние канала и упорядоченная доставка событий. Сокеты и ожидание остаются на сервере.
use crate::{
    agent_exchange::phone_scope,
    bridge_inbox::reminder_targets,
    bridge_lifecycle::{
        bridge_close_targets, bridge_event_done, bridge_event_targets, bridge_prune_cards,
        bridge_reminders, bridge_unsubscribe, bridge_watchers,
    },
    bridge_requests::recovered_event,
    events::completion_batch,
    sqlite::{Db, Obj},
};
use pyo3::exceptions::PyAttributeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type WatchScope<'py> = (Option<(i64, Obj<'py>)>, bool);
type LiveCallbacks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type RecoveryCallbacks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn bridge_hello_record<'py>(
    db: &Obj<'py>,
    link: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<(&'static str, Option<Obj<'py>>)> {
    let aid = link.getattr("agent_id")?;
    let key = link.getattr("key_hash")?;
    let hello = link.getattr("hello")?;
    let prev = db.one(
        "SELECT platform FROM agents WHERE id=? AND key_hash=?",
        (&aid, &key),
    )?;
    if !prev.is_none() {
        let platform = prev.get_item(0)?;
        if platform.is_truthy()?
            && platform.eq("android")? != hello.call_method1("get", ("android_v1",))?.is_truthy()?
        {
            return Ok(("protocol", None));
        }
    }
    let row = db.one(
        "UPDATE agents SET has_pin = ?, cc_version = ?, projects_root = ?, last_seen = ?, platform = COALESCE(?, platform) \
        WHERE id = ? AND key_hash = ? AND user_id IN (SELECT id FROM users WHERE disabled = 0) \
        RETURNING name, (SELECT login FROM users WHERE users.id = agents.user_id) AS login",
        (u8::from(hello.get_item("has_pin")?.is_truthy()?), hello.get_item("cc_version")?,hello.get_item("projects_root")?,
            now.call0()?,hello.call_method1("get",("platform",))?,aid,&key))?;
    if !row.is_none() {
        return Ok(("online", Some(row)));
    }
    let owner = db.one("SELECT a.id, u.disabled FROM agents a JOIN users u ON u.id = a.user_id WHERE a.key_hash = ?", (key,))?;
    if owner.is_none() {
        Ok(("revoked", None))
    } else if owner.get_item("disabled")?.is_truthy()? {
        Ok(("disabled", None))
    } else {
        Ok(("moved", Some(owner)))
    }
}

#[pyfunction]
pub(super) fn bridge_announce(watchers: &Dict<'_>, aid: i64, kind: &str) -> PyResult<()> {
    for q in bridge_watchers(watchers, aid)?.iter() {
        q.call_method1("put_nowait", ((kind, watchers.py().None()),))?;
    }
    Ok(())
}

#[pyfunction]
fn bridge_remove_link<'py>(
    db: &Obj<'py>,
    links: &Dict<'py>,
    link: &Obj<'py>,
    watchers: &Dict<'py>,
    now: &Obj<'py>,
) -> PyResult<bool> {
    let aid = link.getattr("agent_id")?.extract::<i64>()?;
    if !links.get_item(aid)?.is_some_and(|active| active.is(link)) {
        return Ok(false);
    }
    links.del_item(aid)?;
    bridge_announce(watchers, aid, "offline")?;
    db.run(
        "UPDATE agents SET last_seen = ? WHERE id = ?",
        (now.call0()?, aid),
    )?;
    Ok(true)
}

#[pyfunction]
fn bridge_forget_session<'py>(
    links: &Dict<'py>,
    watchers: &Dict<'py>,
    hooks: &List<'py>,
    uid: i64,
    session: &Obj<'py>,
    computers: bool,
) -> PyResult<List<'py>> {
    for hook in hooks {
        hook.call1((uid, session))?;
    }
    for q in bridge_unsubscribe(watchers, session)?.iter() {
        q.call_method1("put_nowait", (("closed", links.py().None()),))?;
    }
    bridge_close_targets(links, uid, session, computers)
}

#[pyfunction]
pub(super) fn bridge_forget<'py>(
    uid: i64,
    session: &Obj<'py>,
    computers: bool,
    send: &Obj<'py>,
) -> PyResult<()> {
    let app = session.py().import("bridge")?;
    let targets = bridge_forget_session(
        app.getattr("LINKS")?.cast()?,
        app.getattr("WATCHERS")?.cast()?,
        app.getattr("FORGET_HOOKS")?.cast()?,
        uid,
        session,
        computers,
    )?;
    let schedule = app.getattr("_background")?;
    for pair in targets {
        schedule.call1((send.call1((pair.get_item(0)?, pair.get_item(1)?))?,))?;
    }
    Ok(())
}

#[pyfunction]
fn bridge_disconnect(db: &Obj<'_>, link: &Obj<'_>) -> PyResult<()> {
    let py = db.py();
    let app = py.import("bridge")?;
    app.call_method1("_fail_pending", (link,))?;
    // У старого канала тоже снимаем ожидания, но не закрываем поток уже подключённой замены.
    if bridge_remove_link(
        db,
        app.getattr("LINKS")?.cast()?,
        link,
        app.getattr("WATCHERS")?.cast()?,
        &app.getattr("clock")?.getattr("NOW")?,
    )? {
        let aid = link.getattr("agent_id")?;
        app.call_method(
            "record",
            (
                link.getattr("user_id")?,
                &aid,
                link.getattr("name")?,
                "offline",
            ),
            Some(&obj!(py,"ip"=>link.getattr("ip")?)),
        )?;
        app.getattr("log")?
            .call_method1("info", ("агент %d: связь потеряна", aid))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bridge_close_links(
    db: &Obj<'_>,
    targets: &Obj<'_>,
    code: u16,
    disabled: bool,
) -> PyResult<()> {
    let app = db.py().import("bridge")?;
    // Снимок ссылок получен до первого удаления. Сокеты закроются отдельными задачами.
    for link in targets.try_iter()? {
        let link = link?;
        if link.is_none() {
            continue;
        }
        let close = if disabled {
            app.call_method1("disabled_code", (&link,))?.extract()?
        } else {
            code
        };
        bridge_disconnect(db, &link)?;
        app.call_method1("_close_later", (link, close))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bridge_receive<'py>(
    message: &Obj<'py>,
    link: &Obj<'py>,
    parse: &Obj<'py>,
    deliver: &Obj<'py>,
    pending: usize,
) -> PyResult<Option<Obj<'py>>> {
    let frame = parse.call1((message, link))?;
    if frame.is_none() {
        return Ok(None);
    }
    deliver.call1((link, frame))?;
    // Кадр освобождён до возможного ожидания места в очереди Studio CLI.
    let replies = link.getattr("studio_api")?.getattr("replies")?;
    Ok((replies.len()? >= pending).then_some(replies))
}

#[pyfunction]
pub(super) fn bridge_live_event<'py>(
    link: &Obj<'py>,
    frame: &Dict<'py>,
    kinds: &Obj<'py>,
    watchers: &Dict<'py>,
    callbacks: LiveCallbacks<'py>,
) -> PyResult<bool> {
    let (phone, completed, put, push, after) = callbacks;
    let Some(done) = bridge_event_done(frame, kinds) else {
        return Ok(false);
    };
    if link
        .getattr("hello")?
        .call_method1("get", ("android_v1",))?
        .is_truthy()?
        && !phone.call1((link, frame, done))?.is_truthy()?
    {
        return Ok(true);
    }
    let aid = link.getattr("agent_id")?.extract::<i64>()?;
    let chat = frame.as_any().get_item("chat")?;
    let attention = if done {
        completed.call1((aid, frame.as_any().get_item("project")?, &chat))?
    } else {
        frame.py().None().into_bound(frame.py())
    };
    let (frame, targets) = bridge_event_targets(watchers, aid, frame, &attention)?;
    let event = frame.as_any().get_item("e")?;
    for q in targets.iter() {
        put.call1((aid, &chat, q, &event))?;
    }
    push.call1((link, &frame))?;
    if done {
        after.call1((link, frame))?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn bridge_phone_turn<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    item: &Dict<'py>,
) -> PyResult<Option<Tuple<'py>>> {
    let Some(found) = phone_scope(aid, item)? else {
        return Ok(None);
    };
    let turn = found.get_item(0)?;
    let scope = found.get_item(1)?.cast_into::<PyTuple>()?;
    let active = db.one(
        "SELECT turn FROM studio_cli_turns WHERE agent_id=? AND project=? AND chat=? \
                         ORDER BY rowid DESC LIMIT 1",
        &scope,
    )?;
    let matches = !active.is_none() && active.get_item(0)?.eq(&turn)?;
    (turn, scope.get_slice(1, 3), matches)
        .into_pyobject(item.py())
        .map(Some)
}

#[pyfunction]
pub(super) fn bridge_recover_batch<'py>(
    link: &Obj<'py>,
    items: &Obj<'py>,
    cards: &Dict<'py>,
    words: (Dict<'py>, Dict<'py>),
    callbacks: RecoveryCallbacks<'py>,
    now: &Obj<'py>,
    limits: (usize, f64),
) -> PyResult<bool> {
    let (maximum, age) = limits;
    let (phone, completed, push, after) = callbacks;
    if !completion_batch(items, maximum, &words.1, &words.0) {
        return Ok(false);
    }
    let aid = link.getattr("agent_id")?.extract::<i64>()?;
    let items = items.cast::<PyList>()?;
    for item in items {
        let item = item.cast::<PyDict>()?;
        let Some((card, notify, finished, turn)) =
            recovered_event(link, item, cards, words.clone(), &phone, now, age)?
        else {
            continue;
        };
        if let Some(when) = finished {
            completed.call1((
                aid,
                item.as_any().get_item("project")?,
                item.as_any().get_item("chat")?,
                when,
            ))?;
        }
        push.call((link, card), Some(&obj!(items.py(),"notify"=>notify)))?;
        if let Some(turn) = turn {
            after.call((link, turn), Some(&obj!(items.py(),"recovered"=>true)))?;
        }
    }
    // Полный кадр мог урезать карточки, только короткий подтверждает их отсутствие.
    bridge_prune_cards(
        cards,
        aid,
        link.getattr("hello")?.cast()?,
        items.len(),
        maximum,
    )?;
    Ok(true)
}

#[pyfunction]
pub(super) fn bridge_reminder_pass<'py>(
    cards: &Dict<'py>,
    links: &Dict<'py>,
    now: f64,
    interval: f64,
    limit: usize,
    callbacks: (Obj<'py>, Obj<'py>, Obj<'py>),
    settings: (Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (addressee, watching, notify) = callbacks;
    for row in bridge_reminders(cards, links, now, interval)?.iter() {
        let (key, card, link) = row.extract::<(Obj<'py>, Obj<'py>, Obj<'py>)>()?;
        let scope = obj!(cards.py(),"chat"=>key.get_item(2)?,"project"=>card.get_item("project")?);
        let uid = addressee.call1((link, scope))?;
        if let Some((href, tag, skip)) = reminder_targets(
            cards,
            &key,
            &card,
            &uid,
            &watching,
            settings.clone(),
            now,
            limit,
        )? {
            notify.call(
                (uid, card.get_item("body")?, href, tag),
                Some(&obj!(cards.py(),"kind"=>"ask","skip"=>skip)),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
fn bridge_watch_scope<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
    studio: bool,
) -> PyResult<WatchScope<'py>> {
    let owner = db.one(
        "SELECT a.user_id = s.user_id FROM agents a JOIN sessions s ON s.digest = ? WHERE a.id = ?",
        (digest, aid),
    )?;
    let shared = pid.is_truthy()? && (owner.is_none() || !owner.get_item(0)?.is_truthy()?);
    let studio = studio || !db.one("SELECT 1 FROM code_chats WHERE agent_id=? AND project=? AND session_id=? AND engine='studio'",
        (aid,pid,chat))?.is_none();
    Ok((shared.then(|| (aid, pid.clone())), studio))
}

#[pyfunction]
pub(super) fn bridge_can_reopen(agent: &Obj<'_>, uid: i64, error: &Obj<'_>) -> PyResult<bool> {
    if !error
        .getattr("detail")?
        .call_method1("get", ("code",))?
        .eq("closed")?
    {
        return Ok(false);
    }
    let aid = match error.getattr("agent_id") {
        Ok(value) => value,
        Err(e) if e.is_instance_of::<PyAttributeError>(error.py()) => return Ok(false),
        Err(e) => return Err(e),
    };
    Ok(aid.eq(agent.get_item("id")?)?
        && !agent.get_item("has_pin")?.is_truthy()?
        && agent.get_item("user_id")?.eq(uid)?)
}

#[pyfunction]
pub(super) fn bridge_refusal_http<'py>(
    statuses: &Dict<'py>,
    aid: i64,
    error: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let code = error.getattr("code")?;
    let issue = if let Some(status) = statuses.get_item(&code)?.filter(|s| !s.is_none()) {
        refuse.call(
            (status, code, error.getattr("message")?),
            Some(error.getattr("extra")?.cast()?),
        )?
    } else {
        refuse.call1((502, "bridge", "мост ответил непонятно"))?
    };
    issue.setattr("agent_id", aid)?;
    Ok(issue)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_disconnect, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_close_links, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_forget, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_receive, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_hello_record, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_announce, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_remove_link, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_forget_session, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_live_event, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_phone_turn, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_recover_batch, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_reminder_pass, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_watch_scope, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_can_reopen, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_refusal_http, m)?)?;
    Ok(())
}
