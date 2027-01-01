//! Хранение рабочей сессии, учёт параллельных ответов и наблюдателей Open WebUI.
use crate::agent_json::default_json;
use crate::owui_events::owui_event_stream;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(crate) fn owui_duplicate(
    rows: &Value<'_>,
    account: &Value<'_>,
    skip: &Value<'_>,
    who: &Value<'_>,
) -> PyResult<bool> {
    for row in rows.try_iter()? {
        let row = row?;
        if !row.get_item("id")?.eq(skip)?
            && who
                .call1((row,))?
                .call_method1("get", ("owui_user_id",))?
                .eq(account)?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn owui_attempt_finished(
    fails: &Dict<'_>,
    uid: &Value<'_>,
    now: &Value<'_>,
    failed: bool,
) -> PyResult<()> {
    if !failed {
        if let Some(times) = fails.get_item(uid)? {
            if times.contains(now)? {
                times.call_method1("remove", (now,))?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn owui_secret<'py>(secret: &Value<'py>) -> PyResult<Value<'py>> {
    let data = PyDict::new(secret.py());
    for name in ["session_id", "refresh_token", "pending_request_id"] {
        data.set_item(name, secret.getattr(name)?)?;
    }
    default_json(&data)
}

#[pyfunction]
pub(crate) fn owui_refresh<'py>(
    secret: &Value<'py>,
    new_id: &Value<'py>,
) -> PyResult<(bool, Dict<'py>)> {
    let new = secret.getattr("pending_request_id")?.is_none();
    if new {
        secret.setattr("pending_request_id", new_id.call0()?.getattr("hex")?)?;
    }
    Ok((
        new,
        obj!(secret.py(),"refresh_token"=>secret.getattr("refresh_token")?,"request_id"=>secret.getattr("pending_request_id")?),
    ))
}

#[pyfunction]
pub(crate) fn owui_token_put<'py>(
    tokens: &Dict<'py>,
    aid: &Value<'py>,
    issue: &Value<'py>,
    now: f64,
    duration: f64,
) -> PyResult<Value<'py>> {
    let token = issue.get_item("token")?;
    tokens.set_item(aid, (&token, now + duration))?;
    Ok(token)
}

#[pyfunction]
pub(crate) fn owui_registration<'py>(
    target: &Value<'py>,
    who: &Value<'py>,
    encrypted: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Value<'py>> {
    let args = (
        target.getattr("user_id")?,
        target.getattr("label")?,
        target.getattr("base_url")?,
        who,
        encrypted,
        target.getattr("cert_pem")?,
        target.getattr("version")?,
        now,
        now,
    );
    Ok(("INSERT INTO owui_accounts(user_id, label, base_url, who_enc, secret_enc, cert_pem, state, version, created, used) \
        VALUES (?, ?, ?, ?, ?, ?, 'ok', ?, ?, ?)",args).into_pyobject(target.py())?.into_any())
}

#[pyfunction]
pub(crate) fn owui_file_current(row: &Value<'_>, acc: &Value<'_>) -> PyResult<bool> {
    if row.is_none() || row.len()? != 3 {
        return Ok(false);
    }
    for (index, key) in ["base_url", "cert_pem", "state"].into_iter().enumerate() {
        if !row.get_item(index)?.eq(acc.getattr(key)?)? {
            return Ok(false);
        }
    }
    Ok(true)
}

type SessionKeys<'py> = (Value<'py>, Value<'py>, Value<'py>);
#[pyfunction]
pub(crate) fn owui_watch_query<'py>(
    digest: Value<'py>,
    uid: Value<'py>,
    aid: Value<'py>,
) -> (&'static str, SessionKeys<'py>) {
    (
        "SELECT u.disabled, s.expires FROM sessions s JOIN users u ON u.id = s.user_id \
      JOIN owui_accounts a ON a.user_id = u.id WHERE s.digest = ? AND s.user_id = ? AND a.id = ?",
        (digest, uid, aid),
    )
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct OwuiFeed {
    checked: f64,
    interval: f64,
}

#[pymethods]
impl OwuiFeed {
    #[new]
    pub(crate) fn new(checked: f64, interval: f64) -> Self {
        Self { checked, interval }
    }

    fn due(&mut self, event: &Value<'_>, now: f64) -> bool {
        if event.is_none() || now - self.checked >= self.interval {
            self.checked = now;
            return true;
        }
        false
    }

    fn frame(&self, event: &Value<'_>) -> PyResult<(String, bool)> {
        if event.is_none() {
            return Ok((": ping\n\n".to_owned(), false));
        }
        owui_event_stream(event.cast()?)
    }

    pub(crate) fn step<'py>(
        &mut self,
        event: &Value<'py>,
        now: f64,
        stopped: (Value<'py>, String),
        session: (Value<'py>, i64, i64),
        watching: &Value<'py>,
    ) -> PyResult<Option<(String, bool)>> {
        if event.is(&stopped.0) || self.due(event, now) && !watching.call1(session)?.is_truthy()? {
            return Ok(Some((stopped.1, true)));
        }
        match self.frame(event) {
            Err(e)
                if e.is_instance_of::<PyValueError>(event.py())
                    || e.is_instance_of::<PyRecursionError>(event.py()) =>
            {
                Ok(None)
            }
            result => result.map(Some),
        }
    }
}

#[pyfunction]
fn owui_detach(watches: &Dict<'_>, watch: &Value<'_>) -> PyResult<()> {
    let key = watch.getattr("session")?;
    if let Some(group) = watches.get_item(&key)? {
        let group = group.cast::<PySet>()?;
        group.discard(watch)?;
        if group.is_empty() {
            watches.del_item(key)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn owui_link_for<'py>(
    links: &Dict<'py>,
    acc: &Value<'py>,
    create: &Value<'py>,
) -> PyResult<Value<'py>> {
    let aid = acc.getattr("id")?;
    if let Some(link) = links.get_item(&aid)? {
        if !link.is_none() && !link.getattr("task")?.call_method0("done")?.is_truthy()? {
            link.setattr("acc", acc)?;
            return Ok(link);
        }
    }
    let link = create.call1((acc,))?;
    links.set_item(aid, &link)?;
    Ok(link)
}

#[pyfunction]
pub(crate) fn owui_link_closed(links: &Dict<'_>, link: &Value<'_>) -> PyResult<()> {
    if !link.getattr("state")?.eq("relogin")? {
        link.setattr("state", "closed")?;
    }
    let aid = link.getattr("acc")?.getattr("id")?;
    if links.get_item(&aid)?.is_some_and(|active| active.is(link)) {
        links.del_item(aid)?;
    }
    link.getattr("settled")?.call_method0("set")?;
    Ok(())
}

#[pyfunction]
fn owui_publish(watchers: &List<'_>, event: &Value<'_>, full: &Value<'_>) -> PyResult<()> {
    for q in watchers.get_slice(0, watchers.len()) {
        if let Err(e) = q.call_method1("put_nowait", (event,)) {
            if !e.matches(q.py(), full)? {
                return Err(e);
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_listen(link: &Value<'_>, queue: &Value<'_>) -> PyResult<()> {
    link.getattr("watchers")?.cast::<PyList>()?.append(queue)?;
    let shown = link.getattr("shown")?;
    if shown.is_truthy()? {
        let event = obj!(link.py(),"type"=>"link","state"=>shown);
        queue.call_method1("put_nowait", (event,))?;
    }
    link.call_method0("hurry")?;
    Ok(())
}

#[pyfunction]
fn owui_unlisten(links: &Dict<'_>, aid: &Value<'_>, queue: &Value<'_>) -> PyResult<()> {
    if let Some(link) = links.get_item(aid)? {
        let watchers = link.getattr("watchers")?;
        if watchers.contains(queue)? {
            watchers.call_method1("remove", (queue,))?;
            link.call_method0("_released")?;
        }
    }
    Ok(())
}

#[pyfunction]
fn owui_track(
    link: &Value<'_>,
    chat: &Value<'_>,
    mid: &Value<'_>,
    now: &Value<'_>,
) -> PyResult<()> {
    link.getattr("turns")?.set_item(mid, chat)?;
    link.getattr("started")?.set_item(mid, now)
}

#[pyfunction]
pub(super) fn owui_untrack(link: &Value<'_>, mid: &Value<'_>) -> PyResult<()> {
    let py = link.py();
    if !link.is_none()
        && !link
            .getattr("turns")?
            .call_method1("pop", (mid, py.None()))?
            .is_none()
    {
        link.getattr("started")?
            .call_method1("pop", (mid, py.None()))?;
        link.call_method0("_released")?;
    }
    Ok(())
}

#[pyfunction]
fn owui_forget_chat(
    links: &Dict<'_>,
    waiting: &Dict<'_>,
    aid: &Value<'_>,
    chat: &Value<'_>,
) -> PyResult<()> {
    let py = links.py();
    waiting.call_method1("pop", ((aid, chat), py.None()))?;
    if let Some(link) = links.get_item(aid)? {
        link.getattr("inactive")?
            .call_method1("pop", (chat, py.None()))?;
        let turns = link.getattr("turns")?;
        let mut pending = Vec::new();
        for (mid, active) in turns.cast::<PyDict>()? {
            if active.eq(chat)? {
                pending.push(mid);
            }
        }
        for mid in pending {
            owui_untrack(&link, &mid)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_resolve_body<'py>(body: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    let action = body.getattr("action")?;
    if action.eq("answer")? == body.getattr("answers")?.is_none() {
        return Ok(None);
    }
    Ok(Some(
        obj!(body.py(),"call_id"=>body.getattr("call_id")?,"action"=>action),
    ))
}

#[pyfunction]
pub(super) fn owui_submitted<'py>(answers: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(answers.py());
    for (key, value) in answers {
        out.set_item(key, value.call_method0("model_dump")?)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<OwuiFeed>()?;
    m.add_function(wrap_pyfunction!(owui_duplicate, m)?)?;
    m.add_function(wrap_pyfunction!(owui_attempt_finished, m)?)?;
    m.add_function(wrap_pyfunction!(owui_secret, m)?)?;
    m.add_function(wrap_pyfunction!(owui_refresh, m)?)?;
    m.add_function(wrap_pyfunction!(owui_token_put, m)?)?;
    m.add_function(wrap_pyfunction!(owui_registration, m)?)?;
    m.add_function(wrap_pyfunction!(owui_file_current, m)?)?;
    m.add_function(wrap_pyfunction!(owui_watch_query, m)?)?;
    m.add_function(wrap_pyfunction!(owui_detach, m)?)?;
    m.add_function(wrap_pyfunction!(owui_link_for, m)?)?;
    m.add_function(wrap_pyfunction!(owui_link_closed, m)?)?;
    m.add_function(wrap_pyfunction!(owui_publish, m)?)?;
    m.add_function(wrap_pyfunction!(owui_listen, m)?)?;
    m.add_function(wrap_pyfunction!(owui_unlisten, m)?)?;
    m.add_function(wrap_pyfunction!(owui_track, m)?)?;
    m.add_function(wrap_pyfunction!(owui_untrack, m)?)?;
    m.add_function(wrap_pyfunction!(owui_forget_chat, m)?)?;
    m.add_function(wrap_pyfunction!(owui_resolve_body, m)?)?;
    m.add_function(wrap_pyfunction!(owui_submitted, m)?)?;
    Ok(())
}
