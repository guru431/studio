//! Запуск чата и ветки, проверка права на настройки и восстановление ленты.
use crate::{
    agent_commands::{agent_ack_options, agent_create_chat, agent_resume, agent_search_devices},
    agent_turns::agent_search_page,
    agent_turns::studio_session,
    async_task::{Task, Value},
    device_requests::{device_fork_slot, device_new_engine},
    project_records::agent_forget_chat,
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
pub(super) fn workspace_new_session<'py>(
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
pub(super) fn workspace_state_query<'py>(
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
pub(super) fn workspace_recovery_options<'py>(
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

#[pyfunction]
fn workspace_branch(request: Value, aid: i64, pid: String, chat: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (agent, slot) = Python::attach(|py| -> PyResult<_> {
            let c = py.import("code_chats")?;
            let agent = c.call_method1("_starting_chat", (&request, aid, &pid, &chat))?;
            let engine = c.call_method1("_branch_engine", (&request, aid, &chat, &body))?;
            let quota = (
                c.getattr("NEW_CHATS")?.cast_into()?,
                c.getattr("NEW_CHATS_PER_MIN")?.extract()?,
                c.getattr("TOO_MANY")?,
            );
            let slot = WorkspaceFork::new(
                (aid, pid, chat.into_bound(py)),
                engine.extract()?,
                (quota.0, quota.1, quota.2.extract()?),
                &py.import("clock")?.getattr("NOW")?,
                &c.getattr("_refuse")?,
            )?;
            Ok((agent.unbind(), slot))
        })?;
        let reply=io.wait(|py|py.import("code_transport")?.call_method("ask",(&request,aid,"chat_fork"),
            Some(&obj!(py,"project"=>&slot.pid,"chat"=>&slot.chat,"message_id"=>body.getattr(py,"message_id")?)))).await;
        Python::attach(|py| {
            let c = py.import("code_chats")?;
            let data = reply.and_then(|data| {
                let data = data.into_bound(py).cast_into::<PyDict>()?;
                let child = slot.commit(
                    &py.import("state")?.getattr("DB")?,
                    request.bind(py),
                    agent.bind(py),
                    &data,
                    (
                        c.getattr("operations")?.getattr("check")?,
                        c.getattr("_refuse")?,
                    ),
                )?;
                Ok((data, child))
            });
            let (data, child) = match data {
                Ok(result) => result,
                Err(e) => {
                    slot.release(py)?;
                    return Err(e);
                }
            };
            c.call_method1("_event", (request, agent, "session_start"))?;
            Ok(slot
                .reply(&child, &data, c.getattr("TEXT_MAX")?.extract()?)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn workspace_set_chat(request: Value, aid: i64, pid: String, chat: String, state: String) -> Task {
    Task::new(move |io| async move {
        let agent = Python::attach(|py| {
            py.import("code_transport")?
                .call_method(
                    "project_request",
                    (&request, aid, &pid, &chat),
                    Some(&obj!(py,"edit"=>true)),
                )
                .map(Bound::unbind)
        })?;
        let mark = |verified| {
            Python::attach(|py| {
                let c = py.import("code_chats")?;
                workspace_mark_session(
                    &py.import("state")?.getattr("DB")?,
                    request.bind(py),
                    agent.bind(py),
                    (aid, pid.clone(), chat.clone()),
                    &state,
                    verified,
                    (
                        c.getattr("operations")?.getattr("check")?,
                        c.getattr("chat_engine")?,
                        py.import("clock")?.getattr("NOW")?,
                        c.getattr("_refuse")?,
                    ),
                )
            })
        };
        if let Some(engine) = mark(None)? {
            io.wait(|py| {
                py.import("code_transport")?.call_method(
                    "ask",
                    (&request, aid, "history"),
                    Some(&obj!(py,"project"=>&pid,"chat"=>&chat,"before"=>py.None(),"limit"=>1)),
                )
            })
            .await?;
            mark(Some(engine))?;
        }
        Python::attach(|py| Ok(obj!(py,"state"=>state).into_any().unbind()))
    })
}

#[pyfunction]
fn workspace_remove_chat(request: Value, aid: i64, pid: Value, chat: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, known) = Python::attach(|py| -> PyResult<_> {
            py.import("code_transport")?.call_method(
                "project_request",
                (&request, aid, &pid, &chat),
                Some(&obj!(py,"owner"=>true)),
            )?;
            let uid = actor(request.bind(py))?;
            let known = workspace_chat_known(
                &py.import("state")?.getattr("DB")?,
                &uid,
                aid.into_pyobject(py)?.as_any(),
                pid.bind(py),
                chat.bind(py),
                true,
            )?;
            py.import("code_chats")?
                .call_method1("require_capability", (aid, "chat_manage"))?;
            Ok((uid.extract()?, known))
        })?;
        if !known {
            let reply = io
                .wait(|py| {
                    py.import("code_transport")?.call_method(
                        "ask",
                        (&request, aid, "chats"),
                        Some(&obj!(py,"project"=>&pid)),
                    )
                })
                .await?;
            Python::attach(|py| {
                let listed = reply.bind(py).call_method1("get", ("items",))?;
                if !studio_session(&listed, chat.bind(py).extract()?) {
                    return Err(denied(
                        &py.import("code_chats")?.getattr("_refuse")?,
                        409,
                        "not_studio",
                        "удалить можно только сессию, начатую в Студии",
                    ));
                }
                Ok(())
            })?;
        }
        let deleted = io
            .wait(|py| {
                py.import("code_transport")?.call_method(
                    "ask",
                    (&request, aid, "chat_delete"),
                    Some(&obj!(py,"quiet"=>true,"project"=>&pid,"chat"=>&chat)),
                )
            })
            .await;
        Python::attach(|py| {
            let c = py.import("code_chats")?;
            if let Err(e) = deleted {
                if !e.is_instance(py, &c.getattr("HTTPException")?) {
                    return Err(e);
                }
                if e.value(py)
                    .getattr("detail")?
                    .get_item("code")?
                    .ne("not_found")?
                {
                    c.call_method1("_warn", (&request, aid, "chat_delete", e.value(py)))?;
                    return Err(e);
                }
            }
            agent_forget_chat(
                &py.import("state")?.getattr("DB")?,
                uid,
                aid,
                pid.bind(py).extract()?,
                chat.bind(py).extract()?,
                &py.import("workspace")?.getattr("drop_chat")?,
                &c.getattr("code_attention")?.getattr("forget")?,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn workspace_history(request: Value, aid: i64, pid: Value, chat: Value, before: Value) -> Task {
    Task::new(move |io| async move {
        let (attention, limit) = Python::attach(|py| -> PyResult<_> {
            py.import("code_transport")?
                .call_method1("project_request", (&request, aid, &pid, &chat))?;
            let c = py.import("code_chats")?;
            if before.is_none(py) {
                Ok((
                    c.getattr("code_attention")?
                        .call_method1("revision", (aid, &pid, &chat))?
                        .unbind(),
                    c.getattr("HISTORY_TAIL")?.unbind(),
                ))
            } else {
                Ok((py.None(), c.getattr("HISTORY_PAGE")?.unbind()))
            }
        })?;
        let response=io.wait(|py|py.import("code_transport")?.call_method("ask",(&request,aid,"history"),
            Some(&obj!(py,"quiet"=>true,"project"=>&pid,"chat"=>&chat,"before"=>before,"limit"=>limit)))).await;
        Python::attach(|py| {
            let c = py.import("code_chats")?;
            let result = response.and_then(|data| {
                let page = data.bind(py).cast::<PyDict>()?.copy()?;
                if attention.is_truthy(py)? {
                    page.set_item("attention", attention)?;
                }
                c.call_method1("_relay", (page,)).map(Bound::unbind)
            });
            match result {
                Err(e) if e.is_instance(py, &c.getattr("HTTPException")?) => {
                    if c.call_method1("_new_chat", (&request, aid, pid, chat, e.value(py)))?
                        .is_truthy()?
                    {
                        return Ok(obj!(py,"items"=>PyList::empty(py),"start"=>0,"total"=>0)
                            .into_any()
                            .unbind());
                    }
                    c.call_method1("_warn", (request, aid, "history", e.value(py)))?;
                    Err(e)
                }
                other => other,
            }
        })
    })
}

#[pyfunction]
fn workspace_live(request: Value, aid: i64, pid: Value, chat: Value) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| {
            py.import("code_transport")?
                .call_method1("project_request", (&request, aid, &pid, &chat))
                .map(drop)
        })?;
        let mut studio = false;
        let watched = io
            .wait(|py| {
                let c = py.import("code_chats")?;
                studio = c
                    .call_method1("chat_engine", (&request, aid, &chat))?
                    .eq("studio")?;
                c.call_method(
                    "_watched",
                    (&request, aid, &chat, "watch"),
                    Some(&obj!(py,"quiet"=>true,"project"=>&pid)),
                )
            })
            .await;
        Python::attach(|py| {
            let c = py.import("code_chats")?;
            let (queue, body, error) = match watched {
                Ok(pair) => {
                    let (q, data): (Value, Value) = pair.extract(py)?;
                    (q, data, py.None())
                }
                Err(e) if e.is_instance(py, &c.getattr("HTTPException")?) => {
                    (py.None(), py.None(), e.into_value(py).into_any())
                }
                Err(e) => return Err(e),
            };
            let (queue, first) = workspace_watch_result(
                request.bind(py),
                (aid, pid.bind(py).clone(), chat.bind(py).clone()),
                queue.bind(py),
                body.bind(py),
                error.bind(py),
            )?;
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            if queue.is_none() {
                let idle = c.call_method(
                    "_idle",
                    (first, digest, (aid, pid)),
                    Some(&obj!(py,"studio"=>studio)),
                )?;
                c.call_method("StreamingResponse",(idle,),Some(&obj!(py,"media_type"=>"text/event-stream","headers"=>c.getattr("SSE_HEADERS")?))).map(Bound::unbind)
            } else {
                c.call_method(
                    "_Watch",
                    (aid, chat, queue, digest),
                    Some(&obj!(py,"first"=>first,"live"=>true,"pid"=>pid,"studio"=>studio)),
                )
                .map(Bound::unbind)
            }
        })
    })
}

fn search_agent(
    plan: std::sync::Arc<WorkspaceSearch>,
    request: Value,
    index: usize,
    agent: Value,
) -> Task {
    Task::new(move |io| async move {
        let answer=io.wait(|py|{
            let m=py.import("code_chats")?;
            let aid=agent.bind(py).get_item("id")?;
            let options=obj!(py,"quiet"=>true,"reply_timeout"=>m.getattr("SEARCH_WAIT")?,"query"=>&plan.query);
            let invoke=py.import("functools")?.call_method("partial",(py.import("code_transport")?.getattr("ask")?,&request,aid,"chat_search_all"),Some(&options))?;
            m.call_method1("open_without_pin",(&request,&agent,invoke))
        }).await;
        Python::attach(|py| {
            let m = py.import("code_chats")?;
            let data = match answer {
                Ok(data) => data,
                Err(e) if e.is_instance(py, &m.getattr("HTTPException")?) => {
                    e.into_value(py).into_any()
                }
                Err(e) => return Err(e),
            };
            plan.received(
                index,
                agent.bind(py),
                data.bind(py),
                m.getattr("ACCESS")?.cast()?,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn workspace_search_all(request: Value, query: Value) -> Task {
    Task::new(move |io| async move {
        let plan = Python::attach(|py| {
            let m = py.import("code_chats")?;
            WorkspaceSearch::new(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                query.bind(py),
                m.getattr("bridge")?.getattr("LINKS")?.cast()?,
                m.getattr("ACCESS")?.cast()?,
                &m.getattr("_refuse")?,
            )
        })?;
        let plan = std::sync::Arc::new(plan);
        io.wait(|py| {
            let mut work = Vec::new();
            for entry in plan.active.bind(py).iter() {
                let (index, agent) = entry.extract()?;
                work.push(search_agent(
                    plan.clone(),
                    request.clone_ref(py),
                    index,
                    agent,
                ));
            }
            crate::async_task::gather(py, work)
        })
        .await?;
        Python::attach(|py| {
            let result = plan.results(
                request.bind(py),
                &py.import("code_transport")?.getattr("_session_open")?,
                &py.import("code_chats")?.getattr("_refuse")?,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_chat_listing(request: Value, aid: i64, pid: String) -> Task {
    Task::new(move |io| async move {
        let agent = Python::attach(|py| {
            py.import("code_transport")?
                .call_method1("project_request", (&request, aid, &pid))
                .map(Bound::unbind)
        })?;
        let data = io
            .wait(|py| {
                let r = request.bind(py);
                let refresh = r
                    .getattr("query_params")?
                    .call_method1("get", ("refresh",))?
                    .eq("true")?
                    || r.getattr("headers")?
                        .call_method1("get", ("x-studio-refresh",))?
                        .eq("true")?;
                py.import("code_transport")?.call_method(
                    "ask",
                    (&request, aid, "chats"),
                    Some(&obj!(py,"project"=>&pid,"refresh"=>refresh)),
                )
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("code_chats")?;
            let owner = agent.bind(py).get_item("user_id")?;
            let include = m
                .getattr("studio_cli")?
                .call_method1("available", (actor(request.bind(py))?, &owner))?
                .is_truthy()?;
            let view = crate::project_records::agent_chat_index(
                &py.import("state")?.getattr("DB")?,
                owner.extract()?,
                aid,
                pid,
                data.bind(py),
                include,
                &m.getattr("ACCESS")?,
            )?;
            Ok(view.into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_rename_chat(request: Value, aid: i64, pid: Value, chat: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let title = Python::attach(|py| -> PyResult<_> {
            let c = py.import("code_transport")?;
            c.call_method(
                "project_request",
                (&request, aid, &pid, &chat),
                Some(&obj!(py,"owner"=>true)),
            )?;
            let title = body.bind(py).getattr("title")?.call_method0("strip")?;
            let m = py.import("code_chats")?;
            if !title.is_truthy()? {
                return Err(denied(
                    &m.getattr("_refuse")?,
                    422,
                    "title",
                    "нужно название",
                ));
            }
            m.call_method1("require_capability", (aid, "chat_manage"))?;
            Ok(title.unbind())
        })?;
        io.wait(|py| {
            let fields = obj!(py,"project"=>pid,"chat"=>chat,"title"=>&title);
            py.import("code_transport")?.call_method(
                "ask",
                (request, aid, "chat_rename"),
                Some(&fields),
            )
        })
        .await?;
        Python::attach(|py| Ok(obj!(py,"title"=>title).into_any().unbind()))
    })
}

#[pyfunction]
fn workspace_claim_chat(request: Value, aid: i64, pid: Value, chat: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let c = py.import("code_transport")?;
            c.call_method(
                "project_request",
                (&request, aid, &pid, &chat),
                Some(&obj!(py,"edit"=>true)),
            )?;
            let link = py
                .import("bridge")?
                .getattr("LINKS")?
                .call_method1("get", (aid,))?;
            if !link.is_none()
                && !link
                    .getattr("hello")?
                    .call_method1("get", ("chat_control",))?
                    .is_truthy()?
            {
                return Err(denied(
                    &py.import("code_chats")?.getattr("_refuse")?,
                    409,
                    "unsupported",
                    "Обновите мост для переноса управления сессией",
                ));
            }
            let options = obj!(py,"project"=>pid,"chat"=>chat,"fork"=>body.getattr(py,"fork")?);
            c.call_method("ask", (request, aid, "claim"), Some(&options))
        })
        .await
    })
}

#[pyfunction]
fn workspace_answer_request(
    request: Value,
    aid: i64,
    pid: Value,
    chat: Value,
    body: Value,
    unsent: bool,
) -> Task {
    Task::new(move |io| async move {
        let fields = Python::attach(|py| -> PyResult<_> {
            py.import("code_transport")?
                .call_method1("project_request", (&request, aid, &pid, &chat))?;
            let bridge = py.import("bridge")?;
            let link = bridge.getattr("LINKS")?.call_method1("get", (aid,))?;
            let values = if unsent {
                let m = py.import("code_chats")?;
                let recovery = workspace_recovery_options(
                    &link,
                    body.bind(py),
                    &m.getattr("_refuse")?,
                    m.getattr("BAD_BODY")?.extract()?,
                )?;
                let Some(options) = recovery.filter(|v| !v.is_empty()) else {
                    return Ok(None);
                };
                options
            } else {
                crate::agent_commands::agent_answer_options(
                    &link,
                    body.bind(py),
                    aid,
                    chat.bind(py),
                    pid.bind(py),
                    &bridge.getattr("windows")?,
                )?
            };
            values.set_item("project", pid)?;
            values.set_item("chat", chat)?;
            Ok(Some(values.unbind()))
        })?;
        if let Some(fields) = fields {
            let op = if unsent { "unsent_ack" } else { "answer" };
            io.wait(|py| {
                py.import("code_transport")?.call_method(
                    "ask",
                    (request, aid, op),
                    Some(fields.bind(py)),
                )
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_search_all, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_chat_listing, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_rename_chat, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_claim_chat, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_answer_request, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_live, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_history, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_remove_chat, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_set_chat, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_branch, m)?)?;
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
