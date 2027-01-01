//! Серверный канал моста. Диспетчеризация, наблюдатели и доставка завершений.
use super::{Dict, db, now};
use crate::{
    agent_exchange::agent_notice_owner,
    async_task::{Task, Value},
    bridge_connections::{bridge_record_event, bridge_session_device},
    bridge_events::{bridge_announce, bridge_forget, bridge_reminder_pass},
    bridge_inbox::{queue_event, stop_pending, watch_queue},
    bridge_tasks::{bridge_dispatch, bridge_phone_delivery, bridge_turn_reservation},
    bridge_updates::{
        bridge_handshake, bridge_push_event, bridge_socket_frame, bridge_turn_finished,
    },
    channel::{chat_windows, watching_chat},
    events::{check_cards, event_place},
    sqlite::Obj,
    turn_wire::turn_limits,
};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyTuple};

fn bridge(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("bridge")
}
fn clock(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("clock")?.getattr("NOW")
}
fn watchers(py: Python<'_>) -> PyResult<Dict<'_>> {
    Ok(bridge(py)?.getattr("WATCHERS")?.cast_into()?)
}

#[pyfunction]
fn channel_background<'py>(coro: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = coro.py();
    let task = py
        .import("asyncio")?
        .call_method0("get_running_loop")?
        .call_method1("create_task", (coro,))?;
    let tasks = bridge(py)?.getattr("TASKS")?;
    tasks.call_method1("add", (&task,))?;
    task.call_method1("add_done_callback", (tasks.getattr("discard")?,))?;
    Ok(task)
}

#[pyfunction]
fn channel_device(request: &Obj<'_>) -> PyResult<String> {
    bridge_session_device(
        &db(request.py())?,
        request.getattr("state")?.getattr("digest")?.extract()?,
    )
}

#[pyfunction(signature=(user_id,agent_id,agent_name,kind,*,device=None,ip=None))]
fn channel_record(
    user_id: &Obj<'_>,
    agent_id: &Obj<'_>,
    agent_name: &Obj<'_>,
    kind: &Obj<'_>,
    device: Option<Value>,
    ip: Option<Value>,
) -> PyResult<()> {
    let py = user_id.py();
    bridge_record_event(
        &db(py)?,
        user_id,
        agent_id,
        agent_name,
        &now(py)?,
        kind,
        (
            device.unwrap_or_else(|| py.None()).into_bound(py),
            ip.unwrap_or_else(|| py.None()).into_bound(py),
        ),
    )
}

#[pyfunction]
fn channel_hello<'py>(frame: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = frame.py();
    let m = bridge(py)?;
    bridge_handshake(
        frame,
        m.getattr("HELLO_FLAGS")?.cast()?,
        m.getattr("HELLO_CATALOGS")?.cast()?,
        m.getattr("ENGINE_FEATURES")?.cast()?,
        m.getattr("DEEPSEEK_SKIPPED")?.cast()?,
        m.getattr("ACP_CATALOGS")?.cast()?,
        (
            py.import("agent_release")?.getattr("VERSION")?,
            m.getattr("ProtocolError")?,
        ),
    )
}

#[pyfunction]
fn channel_turn_limits<'py>(hello: &Obj<'py>) -> PyResult<Dict<'py>> {
    let m = bridge(hello.py())?;
    turn_limits(
        hello,
        m.getattr("LEGACY_LIMITS")?.cast()?,
        m.getattr("LIMITS_MAX")?.cast()?,
    )
}

#[pyfunction]
fn channel_online(py: Python<'_>, agent_id: i64) -> PyResult<()> {
    bridge_announce(&watchers(py)?, agent_id, "online")
}

#[pyfunction]
fn channel_offline(py: Python<'_>, agent_id: i64) -> PyResult<()> {
    bridge_announce(&watchers(py)?, agent_id, "offline")
}

#[pyfunction]
fn channel_fail_pending(link: &Obj<'_>) -> PyResult<()> {
    link.getattr("studio_api")?.call_method0("close")?;
    stop_pending(
        link.getattr("pending")?.cast()?,
        &bridge(link.py())?.getattr("Offline")?,
    )
}

#[pyfunction]
fn channel_dispatch(link: &Obj<'_>, frame: &Dict<'_>) -> PyResult<()> {
    let py = link.py();
    let m = bridge(py)?;
    if !bridge_dispatch(
        link,
        frame,
        m.getattr("LINKS")?.cast()?,
        m.getattr("WATCHERS")?.cast()?,
        &m.getattr("EVENT_KINDS")?,
        (
            m.getattr("ProtocolError")?,
            m.getattr("_background")?,
            m.getattr("_studio_check")?,
            m.getattr("_completions")?,
        ),
        (
            m.getattr("_phone_turn")?,
            py.import("code_attention")?.getattr("completed")?,
            m.getattr("_put_event")?,
            m.getattr("_push")?,
            m.getattr("_after_turn")?,
        ),
    )? {
        m.getattr("log")?.call_method1(
            "warning",
            ("агент %d: неверное событие", link.getattr("agent_id")?),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn channel_phone_turn(link: &Obj<'_>, item: &Dict<'_>, done: bool) -> PyResult<bool> {
    let py = link.py();
    let m = bridge(py)?;
    bridge_phone_delivery(
        &db(py)?,
        link,
        item,
        done,
        (
            m.getattr("_background")?,
            m.getattr("_phone_ack")?,
            py.import("studio_cli")?.getattr("finish")?,
        ),
    )
}

#[pyfunction]
fn channel_send_notice(link: Value, value: Value, ack: bool) -> Task {
    Task::new(move |io| async move {
        let sent = io
            .wait(|py| {
                let frame = if ack {
                    obj!(py,"t"=>"completion_ack","turn"=>value).into_any()
                } else {
                    value.into_bound(py)
                };
                link.bind(py).call_method1("send", (frame,))
            })
            .await;
        Python::attach(|py| {
            if let Err(e) = sent {
                if !e.is_instance_of::<PyException>(py) {
                    return Err(e);
                }
                // Если подтверждение не дошло, телефон повторит доставку.
                if !ack {
                    bridge(py)?.getattr("log")?.call_method1(
                        "warning",
                        (
                            "агент %d: закрытие сессии не отправлено (%s)",
                            link.getattr(py, "agent_id")?,
                            e.get_type(py).name()?,
                        ),
                    )?;
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn channel_initiated<'py>(
    agent_id: &Obj<'py>,
    chat: &Obj<'py>,
    user_id: &Obj<'py>,
    project: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = agent_id.py();
    let m = bridge(py)?;
    let mine = m.call_method1("_Started", (user_id,))?;
    bridge_turn_reservation(
        m.getattr("INITIATORS")?.cast()?,
        (agent_id, project, chat).into_pyobject(py)?.as_any(),
        &mine,
        m.getattr("INITIATORS_MAX")?.extract()?,
    )
}

#[pyfunction]
fn channel_owner_turn<'py>(
    agent_id: &Obj<'py>,
    chat: &Obj<'py>,
    project: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = agent_id.py();
    let m = bridge(py)?;
    let mine = if request.is_none() {
        m.call_method0("_MemberTurn")?
    } else {
        m.call_method1("_MirrorTurn", (request, project))?
    };
    let restore = bridge_turn_reservation(
        m.getattr("TURN_REQUESTS")?.cast()?,
        (agent_id, project, chat).into_pyobject(py)?.as_any(),
        &mine,
        m.getattr("TURN_REQUESTS_MAX")?.extract()?,
    )?;
    Ok((restore, mine.getattr("accepted")?))
}

#[pyfunction(signature=(link,frame,*,recovered=false))]
fn channel_after_turn(link: &Obj<'_>, frame: &Obj<'_>, recovered: bool) -> PyResult<()> {
    let py = link.py();
    let m = bridge(py)?;
    let action = bridge_turn_finished(
        link,
        frame,
        recovered,
        m.getattr("TURN_REQUESTS")?.cast()?,
        &m.getattr("_MirrorTurn")?,
        (
            py.import("studio_cli")?.getattr("finish")?,
            m.getattr("_place")?,
        ),
        m.getattr("MIRROR_RECONNECT_SEC")?.extract()?,
    )?;
    if let Some((request, pid, place, expired)) = action {
        py.import("project_mirrors")?.call_method(
            "after_turn",
            (request, link.getattr("agent_id")?, pid, place),
            Some(&obj!(py,"expired"=>expired)),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn channel_addressee<'py>(link: &Obj<'py>, frame: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = link.py();
    agent_notice_owner(
        bridge(py)?.getattr("INITIATORS")?.cast()?,
        &link.getattr("agent_id")?,
        &link.getattr("user_id")?,
        &frame.get_item("project")?,
        &frame.get_item("chat")?,
        &py.import("project_access")?.getattr("projects")?,
    )
}

#[pyfunction]
fn channel_location(link: &Obj<'_>, frame: &Obj<'_>) -> PyResult<String> {
    Ok(event_place(
        link.getattr("name")?.extract()?,
        link.getattr("hello")?
            .call_method1("get", ("android_v1",))?
            .is_truthy()?,
        &frame.call_method1("get", ("project_name",))?,
    ))
}

#[pyfunction(signature=(link,frame,*,notify=true))]
fn channel_notify(link: &Obj<'_>, frame: &Obj<'_>, notify: bool) -> PyResult<()> {
    let py = link.py();
    let m = bridge(py)?;
    bridge_push_event(
        link,
        frame,
        notify,
        (
            m.getattr("ASK_WORDS")?.cast_into()?,
            m.getattr("DONE_WORDS")?.cast_into()?,
        ),
        (
            m.getattr("INITIATORS")?.cast_into()?,
            m.getattr("CARDS")?.cast_into()?,
            m.getattr("CARDS_MAX")?.extract()?,
        ),
        (
            m.getattr("_addressee")?,
            m.getattr("watching")?,
            clock(py)?,
            py.import("push")?.getattr("notify_later")?,
        ),
    )
}

#[pyfunction]
fn channel_check_cards(link: &Obj<'_>) -> PyResult<()> {
    let py = link.py();
    let checks = link
        .getattr("hello")?
        .call_method1("get", ("open_asks",))?
        .is(PyBool::new(py, true));
    check_cards(
        bridge(py)?.getattr("CARDS")?.cast()?,
        link.getattr("agent_id")?.extract()?,
        checks,
        now(py)?.extract()?,
    )
}

#[pyfunction]
fn channel_remind(py: Python<'_>) -> PyResult<()> {
    let m = bridge(py)?;
    let push = py.import("push")?;
    bridge_reminder_pass(
        m.getattr("CARDS")?.cast()?,
        m.getattr("LINKS")?.cast()?,
        now(py)?.extract()?,
        m.getattr("REMIND_TICK_SEC")?.extract()?,
        m.getattr("REMIND_TIMES")?.extract()?,
        (
            m.getattr("_addressee")?,
            m.getattr("watching")?,
            push.getattr("notify_later")?,
        ),
        (push.getattr("reminders")?, push.getattr("muted")?),
    )
}

#[pyfunction(signature=(agent_id,chat,session=None,user_id=None,window=None,project=None))]
fn channel_watch<'py>(
    agent_id: &Obj<'py>,
    chat: &Obj<'py>,
    session: Option<Value>,
    user_id: Option<Value>,
    window: Option<Value>,
    project: Option<Value>,
) -> PyResult<Obj<'py>> {
    let py = agent_id.py();
    let q = bridge(py)?.call_method1("Watch", (session, user_id, window, project))?;
    watch_queue(
        &watchers(py)?,
        (agent_id, chat).into_pyobject(py)?.as_any(),
        &q,
        true,
    )?;
    Ok(q)
}

#[pyfunction]
fn channel_unwatch(agent_id: &Obj<'_>, chat: &Obj<'_>, q: &Obj<'_>) -> PyResult<()> {
    let py = agent_id.py();
    watch_queue(
        &watchers(py)?,
        (agent_id, chat).into_pyobject(py)?.as_any(),
        q,
        false,
    )
}

fn queues<'py>(agent_id: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = agent_id.py();
    watchers(py)?.call_method1("get", ((agent_id, chat), PyTuple::empty(py)))
}

#[pyfunction(signature=(agent_id,chat,user_id=None,project=None))]
fn channel_watching(
    agent_id: &Obj<'_>,
    chat: &Obj<'_>,
    user_id: Option<Value>,
    project: Option<Value>,
) -> PyResult<bool> {
    let py = agent_id.py();
    watching_chat(
        &queues(agent_id, chat)?,
        user_id.unwrap_or_else(|| py.None()).bind(py),
        project.unwrap_or_else(|| py.None()).bind(py),
    )
}

#[pyfunction]
fn channel_windows(agent_id: &Obj<'_>, chat: &Obj<'_>, project: &Obj<'_>) -> PyResult<Vec<String>> {
    chat_windows(
        &queues(agent_id, chat)?,
        project,
        bridge(agent_id.py())?.getattr("WATCHED_MAX")?.extract()?,
    )
}

#[pyfunction]
fn channel_queue_event(
    agent_id: &Obj<'_>,
    chat: &Obj<'_>,
    q: &Obj<'_>,
    e: &Obj<'_>,
) -> PyResult<()> {
    let py = agent_id.py();
    let m = bridge(py)?;
    if !queue_event(
        &watchers(py)?,
        (agent_id, chat).into_pyobject(py)?.as_any(),
        q,
        e,
        m.getattr("WATCH_MAX")?.extract()?,
    )? {
        m.getattr("log")?
            .call_method1("warning", ("агент %d: наблюдатель отстал — снят", agent_id))?;
    }
    Ok(())
}

#[pyfunction(signature=(user_id,digest,*,close_computers=true))]
fn channel_forget(user_id: i64, digest: &Obj<'_>, close_computers: bool) -> PyResult<()> {
    let m = bridge(digest.py())?;
    bridge_forget(
        user_id,
        &m.call_method1("tag", (digest,))?,
        close_computers,
        &m.getattr("_send_forget")?,
    )
}

#[pyfunction]
fn channel_disabled_code(link: &Obj<'_>) -> PyResult<u16> {
    let code = if link
        .getattr("hello")?
        .call_method1("get", ("account_disabled",))?
        .is_truthy()?
    {
        "CLOSE_DISABLED"
    } else {
        "CLOSE_AUTH"
    };
    bridge(link.py())?.getattr(code)?.extract()
}

#[pyfunction]
fn channel_frame<'py>(message: &Dict<'py>, link: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let m = bridge(message.py())?;
    let frame = bridge_socket_frame(
        message,
        link,
        (
            m.getattr("FRAME_MAX")?.extract()?,
            m.getattr("EVENT_FRAME_MAX")?.extract()?,
            m.getattr("VALUES_MAX")?.extract()?,
        ),
        &m.getattr("WebSocketDisconnect")?,
        &m.getattr("ProtocolError")?,
    )?;
    if frame.is_none() {
        m.getattr("log")?.call_method1(
            "warning",
            (
                "агент %d: большой ответ без просьбы — пропущен",
                link.getattr("agent_id")?,
            ),
        )?;
    }
    Ok(frame)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        channel_background,
        channel_device,
        channel_record,
        channel_hello,
        channel_turn_limits,
        channel_online,
        channel_offline,
        channel_fail_pending,
        channel_dispatch,
        channel_phone_turn,
        channel_send_notice,
        channel_initiated,
        channel_owner_turn,
        channel_after_turn,
        channel_addressee,
        channel_location,
        channel_notify,
        channel_check_cards,
        channel_remind,
        channel_watch,
        channel_unwatch,
        channel_watching,
        channel_windows,
        channel_queue_event,
        channel_forget,
        channel_disabled_code,
        channel_frame
    )
}
