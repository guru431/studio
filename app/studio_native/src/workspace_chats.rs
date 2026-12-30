//! Запуск чата и ветки, проверка права на настройки и восстановление ленты.
use crate::{
    agent_commands::{agent_ack_options, agent_create_chat, agent_resume, agent_search_devices},
    agent_turns::agent_search_page,
    device_requests::{device_fork_slot, device_new_engine},
    sqlite::Obj,
    workspace_previews::denied,
    workspace_requests::{workspace_chat_known, workspace_chat_update, workspace_fork_chat},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Chat<'py> = (i64, Obj<'py>, Obj<'py>);

fn actor<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}

fn starts<'py>(records: &Dict<'py>, aid: i64) -> PyResult<Obj<'py>> {
    if let Some(recent) = records.get_item(aid)? {
        return Ok(recent);
    }
    let recent = records.py().import("collections")?.call_method0("deque")?;
    records.set_item(aid, &recent)?;
    Ok(recent)
}

#[pyfunction]
fn workspace_new_session<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    agent: &Obj<'py>,
    target: (i64, Obj<'py>),
    quota: (Dict<'py>, usize, &str),
    checks: (Dict<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
    services: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (aid, pid) = target;
    let (links, engine, require, refuse) = checks;
    let (uuid, clock, event) = services;
    let (records, maximum, too_many) = quota;
    let engine = device_new_engine(request, aid, &links, (engine, require, refuse.clone()))?;
    let chat = uuid.call0()?.str()?.into_any();
    let now = clock.call0()?;
    let recent = starts(&records, aid)?;
    let scope = (
        agent.get_item("user_id")?.extract()?,
        aid,
        pid,
        chat.clone(),
        engine.clone(),
    );
    if !agent_create_chat(db, scope, &recent, &now, maximum)? {
        return Err(denied(&refuse, 429, "too_many", too_many));
    }
    event.call1((request, agent, "session_start"))?;
    Ok(obj!(db.py(),"chat"=>chat,"engine"=>engine))
}

// Резерв создаётся до ожидания моста. Ошибка или отмена освобождает
// только эту отметку и только пока она не вышла из минутного окна.
#[pyclass(frozen)]
struct WorkspaceFork {
    recent: Py<PyAny>,
    now: Py<PyAny>,
    aid: i64,
    pid: String,
    chat: Py<PyAny>,
    engine: String,
}

#[pymethods]
impl WorkspaceFork {
    #[new]
    fn new<'py>(
        target: (i64, String, Obj<'py>),
        engine: String,
        quota: (Dict<'py>, usize, &str),
        clock: &Obj<'py>,
        refuse: &Obj<'py>,
    ) -> PyResult<Self> {
        let (aid, pid, chat) = target;
        let (records, maximum, too_many) = quota;
        let now = clock.call0()?;
        let recent = starts(&records, aid)?;
        if !device_fork_slot(&recent, &now, maximum)? {
            return Err(denied(refuse, 429, "too_many", too_many));
        }
        Ok(Self {
            recent: recent.unbind(),
            now: now.unbind(),
            aid,
            pid,
            chat: chat.unbind(),
            engine,
        })
    }

    fn release(&self, py: Python<'_>) -> PyResult<()> {
        let recent = self.recent.bind(py);
        let now = self.now.bind(py);
        if recent.contains(now)? {
            recent.call_method1("remove", (now,))?;
        }
        Ok(())
    }

    fn commit<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        agent: &Obj<'py>,
        data: &Dict<'py>,
        checks: Pair<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = db.py();
        let scope = (
            agent.get_item("user_id")?.extract()?,
            self.aid,
            self.pid.clone(),
            self.chat.bind(py).clone(),
            self.engine.clone(),
        );
        workspace_fork_chat(
            db,
            scope,
            data,
            self.now.bind(py),
            &actor(request)?,
            &checks.0,
            &checks.1,
        )
    }

    fn reply<'py>(&self, child: &Obj<'py>, data: &Dict<'py>, limit: isize) -> PyResult<Dict<'py>> {
        let py = data.py();
        let draft = data
            .call_method1("get", ("draft", ""))?
            .str()?
            .get_item(PySlice::new(py, 0, limit, 1))?;
        Ok(obj!(py,"chat"=>child,"engine"=>&self.engine,"draft"=>draft))
    }
}

#[pyfunction]
fn workspace_mark_session<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    agent: &Obj<'py>,
    target: (i64, String, String),
    state: &str,
    verified: Option<String>,
    checks: Four<'py>,
) -> PyResult<Option<String>> {
    let (aid, pid, chat) = target;
    let (check, choose, clock, refuse) = checks;
    let owner = agent.get_item("user_id")?.extract::<i64>()?;
    let create = verified.is_some();
    if !create {
        check.call1((actor(request)?,))?;
    }
    check.call1((owner,))?;
    let engine = match verified {
        Some(engine) => engine,
        None => choose.call1((request, aid, &chat))?.extract()?,
    };
    if workspace_chat_update(
        db,
        (owner, aid, pid, chat),
        state,
        &engine,
        &clock.call0()?,
        create,
    )? {
        return Ok(None);
    }
    if create {
        return Err(denied(&refuse, 404, "not_found", "чат не найден"));
    }
    // Нет локальной строки. Запись разрешена лишь после успешного history.
    Ok(Some(engine))
}

#[pyfunction]
fn workspace_state_query<'py>(
    request: &Obj<'py>,
    target: Chat<'py>,
    body: &Obj<'py>,
    access: &Obj<'py>,
    engine: &Obj<'py>,
    settings: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (aid, pid, chat) = target;
    // Отказ наблюдателю раньше проверки возможностей моста.
    if body.getattr("additional_directories")?.is_truthy()? {
        access.call_method1("editable", (request, aid, &pid))?;
    }
    let rights = body.getattr("access")?;
    if rights.eq("danger-full-access")? {
        access.call_method1("owner", (request, aid))?;
    }
    let selected = engine.call1((request, aid, &chat))?;
    let options = settings.call1((aid, selected, body))?;
    let args = obj!(body.py(),"project"=>pid,"chat"=>chat,"model"=>body.getattr("model")?,"effort"=>body.getattr("effort")?,"access"=>rights);
    args.call_method1("update", (options,))?;
    Ok(args)
}

#[pyfunction]
fn workspace_missing_session<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    target: Triple<'py>,
    error: &Obj<'py>,
    own: &Obj<'py>,
) -> PyResult<bool> {
    if error.getattr("detail")?.get_item("code")?.ne("not_found")? {
        return Ok(false);
    }
    let (aid, pid, chat) = target;
    let owner = own.call1((request, &aid))?.get_item("user_id")?;
    workspace_chat_known(db, &owner, &aid, &pid, &chat, false)
}

#[pyfunction]
fn workspace_search_skip<'py>(
    agent: &Obj<'py>,
    links: &Dict<'py>,
    engines: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let state = match links.get_item(agent.get_item("id")?)? {
        Some(link) if !link.is_none() => {
            if link
                .getattr("hello")?
                .call_method1("get", ("chat_search_all",))?
                .is_truthy()?
            {
                return Ok(None);
            }
            "unsupported"
        }
        _ => "offline",
    };
    agent_search_page(
        agent,
        None,
        PyString::new(agent.py(), state).as_any(),
        engines,
    )
    .map(Some)
}

// Результаты остаются в порядке компьютеров владельца, даже когда отвечают в другом порядке.
#[pyclass(module = "studio_native._core")]
struct WorkspaceSearch {
    #[pyo3(get)]
    query: Py<PyAny>,
    #[pyo3(get)]
    active: Py<PyList>,
    pages: Py<PyList>,
}

#[pymethods]
impl WorkspaceSearch {
    #[new]
    fn new(
        db: &Obj<'_>,
        request: &Obj<'_>,
        query: &Obj<'_>,
        links: &Dict<'_>,
        engines: &Dict<'_>,
        refuse: &Obj<'_>,
    ) -> PyResult<Self> {
        let query = query.call_method0("strip")?;
        if !query.is_truthy()? {
            return Err(denied(refuse, 422, "query", "пустой запрос"));
        }
        let py = db.py();
        let active = PyList::empty(py);
        let pages = PyList::empty(py);
        let devices = agent_search_devices(db, actor(request)?.extract()?)?;
        for agent in devices {
            let skip = workspace_search_skip(&agent, links, engines)?;
            if skip.is_none() {
                active.append((pages.len(), &agent))?;
            }
            pages.append(skip)?;
        }
        Ok(Self {
            query: query.unbind(),
            active: active.unbind(),
            pages: pages.unbind(),
        })
    }

    fn received<'py>(
        &self,
        index: usize,
        agent: &Obj<'py>,
        answer: &Obj<'py>,
        engines: &Dict<'py>,
    ) -> PyResult<()> {
        let py = agent.py();
        let data = answer.cast::<PyDict>().ok();
        let mut issue = py.None().into_bound(py);
        if data.is_none() {
            let detail = answer.getattr("detail")?;
            if detail.is_instance_of::<PyDict>() {
                issue = detail;
            }
        }
        // Сразу сокращаем до 60 результатов, пока остальные компьютеры ещё отвечают.
        self.pages
            .bind(py)
            .set_item(index, agent_search_page(agent, data, &issue, engines)?)
    }

    fn results<'py>(
        &self,
        request: &Obj<'py>,
        open: &Obj<'py>,
        refuse: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = request.py();
        if !open
            .call1((request.getattr("state")?.getattr("digest")?,))?
            .is_truthy()?
        {
            return Err(denied(refuse, 409, "closed", "Сеанс Студии закрыт"));
        }
        Ok(obj!(py,"items"=>self.pages.bind(py)))
    }
}

#[pyfunction]
fn workspace_offline_watch<'py>(
    request: &Obj<'py>,
    target: Chat<'py>,
    bridge: &Obj<'py>,
    window: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (aid, pid, chat) = target;
    let tag = bridge.call_method1("tag", (request.getattr("state")?.getattr("digest")?,))?;
    let q = bridge.call_method1(
        "watch",
        (
            aid,
            chat,
            tag,
            actor(request)?,
            window.call1((request,))?,
            pid,
        ),
    )?;
    // Канал мог вернуться между отказом и подпиской.
    if bridge.getattr("LINKS")?.contains(aid)? {
        q.call_method1("put_nowait", (("online", request.py().None()),))?;
    }
    Ok(q)
}

#[pyfunction]
fn workspace_watch_result<'py>(
    request: &Obj<'py>,
    target: Chat<'py>,
    queue: &Obj<'py>,
    body: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let py = request.py();
    let app = py.import("code_chats")?;
    let bridge = app.getattr("bridge")?;
    let (aid, pid, chat) = target;
    let data = if error.is_none() {
        body.clone().cast_into::<PyDict>()?
    } else {
        if error.getattr("detail")?.get_item("code")?.eq("offline")? {
            let waiting = workspace_offline_watch(
                request,
                (aid, pid, chat),
                &bridge,
                &app.getattr("_window")?,
            )?;
            let first = ("offline", obj!(py,"wait"=>true))
                .into_pyobject(py)?
                .into_any();
            return Ok((waiting, first));
        }
        if !app
            .call_method1("_new_chat", (request, aid, pid, &chat, error))?
            .is_truthy()?
        {
            app.call_method1("_warn", (request, aid, "watch", error))?;
            return Err(PyErr::from_value(error.clone()));
        }
        PyDict::new(py)
    };
    let (running, first) = agent_resume(&data, &actor(request)?)?;
    if running {
        return Ok((queue.clone(), first));
    }
    if !queue.is_none() {
        bridge.call_method1("unwatch", (aid, chat, queue))?;
    }
    Ok((py.None().into_bound(py), first))
}

#[pyfunction]
fn workspace_recovery_options<'py>(
    link: &Obj<'py>,
    body: &Obj<'py>,
    refuse: &Obj<'py>,
    invalid: &str,
) -> PyResult<Option<Dict<'py>>> {
    match agent_ack_options(link, body) {
        Err(e) if e.is_instance_of::<PyValueError>(body.py()) => {
            Err(denied(refuse, 422, "invalid", invalid))
        }
        result => result,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkspaceSearch>()?;
    m.add_function(wrap_pyfunction!(workspace_watch_result, m)?)?;
    m.add_class::<WorkspaceFork>()?;
    m.add_function(wrap_pyfunction!(workspace_new_session, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_mark_session, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_state_query, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_missing_session, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_search_skip, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_offline_watch, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_recovery_options, m)?)?;
    Ok(())
}
