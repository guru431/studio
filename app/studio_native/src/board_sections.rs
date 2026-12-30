//! Опрос очередей разных разделов. Порядок важен при одинаковом времени записей.
use crate::board_sources::{board_answers, board_gallery, board_history_rows, board_speech};
use crate::job_activity::activity_page;
use crate::job_board::{job_descriptions, job_scans};
use crate::job_panels::job_panels;
use crate::media_completion::media_details;
use crate::sqlite::Obj;
use crate::{
    async_task::{Task, Value},
    board_store::board_overview,
    jobs::job_window,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Labels<'py> = (Dict<'py>, Obj<'py>, Dict<'py>, Obj<'py>, Obj<'py>);
type Sources<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type Services<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn board_sections<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    after: &Obj<'py>,
    hidden: &Obj<'py>,
    labels: Labels<'py>,
    sources: Sources<'py>,
    services: Services<'py>,
    limits: (Obj<'py>, Obj<'py>, usize, f64),
) -> PyResult<List<'py>> {
    let py = db.py();
    let (states, cancel, models, titles, running) = labels;
    let (images, videos, transcripts, ocr, translate, speech, chat) = sources;
    let (locks, push, active, card, item, clock) = services;
    let (terminal, limit, length, recent) = limits;
    let output = PyList::empty(py);
    let account = uid.extract::<i64>()?;
    let since = after.extract::<f64>()?;
    let rows = |table: &str, columns: &str, skip| {
        board_history_rows(
            db,
            (table, columns),
            uid,
            &running.get_item(table)?,
            &terminal,
            skip,
            (after.clone(), limit.clone()),
        )
    };
    let empty = || (String::new(), PyTuple::empty(py));
    let panels =
        |section: &str, table: &str, columns: &str, jobs: Obj<'py>, skip| -> PyResult<()> {
            let (going, done) = rows(table, columns, skip)?;
            let unread = if section == "ocr" {
                let ids = PyList::empty(py);
                for row in done.try_iter()? {
                    let row = row?;
                    if row.get_item("state")?.eq("done")? {
                        ids.append(row.get_item("id")?)?;
                    }
                }
                push.call_method1("unread_scans", (ids,))?
            } else {
                PyTuple::empty(py).into_any()
            };
            let notice = push
                .getattr("JOB_NOTICES")?
                .get_item("scans")?
                .get_item(2)?
                .get_item("ru")?;
            let path = cancel.get_item(section)?;
            let labels = (states.clone(), path.extract()?, models.clone());
            let items = job_panels(
                section,
                &going.add(done)?,
                jobs.cast()?,
                labels,
                &card,
                &transcripts.getattr("waiting")?,
                (unread, notice),
            )?;
            output.call_method1("extend", (items,))?;
            Ok(())
        };
    panels("photo", "images", "*", images.getattr("JOBS")?, empty())?;
    for row in job_descriptions(
        account,
        &images.getattr("JOBS")?.call_method0("values")?,
        &images.getattr("TEXT_KINDS")?,
        since,
        &titles,
        &states,
        &cancel.get_item("photo")?,
        &card,
    )? {
        output.append(row)?;
    }
    panels(
        "video",
        "videos",
        "*",
        videos.getattr("TRANSFERS")?,
        empty(),
    )?;
    let gallery = board_gallery(
        db,
        uid,
        after,
        images.getattr("MCP_PHOTOS")?.extract()?,
        videos.getattr("MCP_VIDEOS")?.extract()?,
        &active,
        &cancel,
    )?;
    output.call_method1("extend", (gallery,))?;
    panels(
        "transcribe",
        "transcripts",
        "*",
        transcripts.getattr("JOBS")?,
        empty(),
    )?;
    let skip = job_scans(
        locks
            .call_method1("hidden_scans", (uid, hidden))?
            .extract()?,
        uid,
        ocr.getattr("SERVED")?.extract()?,
    )?;
    panels("ocr", "scans", "*", ocr.getattr("JOBS")?, skip)?;
    let skip = locks
        .call_method1("hidden_translations", (uid, hidden))?
        .extract()?;
    panels(
        "translate",
        "translations",
        "id, name, state, detail, created, finished",
        translate.getattr("JOBS")?,
        skip,
    )?;
    let columns = format!(
        "id, user_id, chat_id, created, queued, state, detail, finished, substr(text, 1, {}) AS text",
        length.saturating_add(1)
    );
    let (going, done) = rows("speeches", &columns, empty())?;
    let hooks = (
        speech.getattr("JOBS")?.extract()?,
        speech.getattr("waiting")?,
        item,
    );
    let spoken = board_speech(
        db,
        account,
        going.cast()?,
        done.cast()?,
        length,
        clock.call0()?.extract::<f64>()? - recent,
        hooks,
    )?;
    output.call_method1("extend", (spoken,))?;
    if !hidden.contains("chat")? {
        let answers = board_answers(
            db,
            uid,
            since,
            chat.getattr("ANSWERED")?.cast()?,
            chat.getattr("STREAMS")?.cast()?,
            &card,
        )?;
        output.call_method1("extend", (answers,))?;
    }
    Ok(output)
}

#[pyfunction]
fn board_history_page<'py>(
    rows: &List<'py>,
    queues: &Dict<'py>,
    hidden: &Obj<'py>,
    limit: usize,
    uid: &Obj<'py>,
    single: bool,
    collect: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let page = activity_page(rows, queues, hidden, limit)?;
    if single {
        for item in page.as_any().get_item("items")?.try_iter()? {
            collect.call1((uid, item?))?;
        }
    }
    Ok(page)
}

#[pyfunction]
fn board_history_details<'py>(rows: &List<'py>, info: &Obj<'py>) -> PyResult<()> {
    for row in rows.iter() {
        if row.get_item("section")?.eq("media")? {
            row.call_method1("update", (media_details(info)?,))?;
        }
    }
    Ok(())
}

#[pyfunction]
fn board_list(
    uid: i64,
    digest: Value,
    since: Option<f64>,
    visible: Option<bool>,
    seen: Option<f64>,
) -> Task {
    Task::new(move |io| async move {
        let (now, start, after, items, mut hidden) = Python::attach(|py| -> PyResult<_> {
            let jobs = py.import("jobs")?;
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            let push = jobs.getattr("push")?;
            if let Some(visible) = visible {
                push.call_method1("screen", (&digest, visible))?;
            }
            let recent = jobs.getattr("JOBS_RECENT_SEC")?.extract()?;
            let (start, after) = job_window(
                now,
                seen,
                since,
                recent,
                jobs.getattr("JOBS_VISIT_MAX_SEC")?.extract()?,
            );
            let locks = jobs.getattr("lock_policy")?;
            let hidden = locks.call_method1("hidden", (&digest,))?;
            let items = board_sections(
                &py.import("state")?.getattr("DB")?,
                uid.into_pyobject(py)?.as_any(),
                after.into_pyobject(py)?.as_any(),
                &hidden,
                (
                    jobs.getattr("STATES")?.cast_into()?,
                    jobs.getattr("CANCEL")?,
                    jobs.getattr("MODEL_NAMES")?.cast_into()?,
                    jobs.getattr("TEXT_TITLES")?,
                    jobs.getattr("RUNNING")?,
                ),
                (
                    jobs.getattr("images")?,
                    jobs.getattr("videos")?,
                    jobs.getattr("transcripts")?,
                    jobs.getattr("ocr")?,
                    jobs.getattr("translate")?,
                    jobs.getattr("speeches")?,
                    jobs.getattr("chat")?,
                ),
                (
                    locks,
                    push,
                    jobs.getattr("mcp_sections")?.getattr("ACTIVE")?,
                    jobs.getattr("_card")?,
                    jobs.getattr("_item")?,
                    py.import("clock")?.getattr("NOW")?,
                ),
                (
                    jobs.getattr("TERMINAL")?,
                    jobs.getattr("FINISHED_MAX")?,
                    jobs.getattr("SPEECH_TITLE")?.extract()?,
                    recent,
                ),
            )?;
            Ok((now, start, after, items.unbind(), hidden.unbind()))
        })?;
        if !Python::attach(|py| hidden.bind(py).contains("media"))? {
            let media = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("jobs")?.getattr("_workbench_items")?, uid, after),
                    )
                })
                .await?;
            hidden = Python::attach(|py| {
                items.bind(py).call_method1("extend", (media,))?;
                py.import("lock_policy")?
                    .call_method1("hidden", (&digest,))
                    .map(Bound::unbind)
            })?;
        }
        Python::attach(|py| {
            let jobs = py.import("jobs")?;
            let (running, finished, subscribed) = board_overview(
                &py.import("state")?.getattr("DB")?,
                uid,
                digest.bind(py),
                items.bind(py),
                hidden.bind(py),
                &jobs.getattr("_chat")?,
                jobs.getattr("FINISHED_MAX")?.extract()?,
            )?;
            let waiting = jobs.call_method1("_waiting", (uid, hidden, now))?;
            Ok(obj!(py,"now"=>now,"window_start"=>start,"running"=>running,"waiting"=>waiting,"finished"=>finished,"push"=>subscribed).into_any().unbind())
        })
    })
}

#[pyfunction]
fn board_history(request: Value, query: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, digest, queues, id, offset) = Python::attach(|py| -> PyResult<_> {
            let state = request.bind(py).getattr("state")?;
            let user = state.getattr("user")?.getattr("id")?;
            let offset = (query.bind(py).getattr("page")?.extract::<i64>()? - 1) * 12;
            Ok((
                user.unbind(),
                state.getattr("digest")?.unbind(),
                PyDict::new(py).unbind(),
                query.getattr(py, "id")?,
                offset,
            ))
        })?;
        let rows = io
            .wait(|py| {
                let hidden = py
                    .import("lock_policy")?
                    .call_method1("hidden", (&digest,))?;
                py.import("jobs")?.call_method1(
                    "history",
                    (
                        &uid,
                        hidden,
                        13,
                        offset,
                        &id,
                        (!id.is_truthy(py)?).then_some(&queues),
                    ),
                )
            })
            .await?;
        let media = Python::attach(|py| -> PyResult<_> {
            if id.is_truthy(py)? {
                for row in rows.bind(py).cast::<PyList>()?.iter() {
                    if row.get_item("section")?.eq("media")? {
                        return Ok(true);
                    }
                }
            }
            Ok(false)
        })?;
        if media {
            let info = io
                .wait(|py| {
                    let m = py.import("media_workbench")?;
                    let (folder, job): (Value, Value) =
                        m.call_method1("owned", (&request, &id))?.extract()?;
                    py.import("asyncio")?.call_method(
                        "to_thread",
                        (m.getattr("describe")?, folder, job),
                        Some(&obj!(py,"details"=>true)),
                    )
                })
                .await?;
            Python::attach(|py| board_history_details(rows.bind(py).cast()?, info.bind(py)))?;
        }
        Python::attach(|py| {
            py.import("auth")?.call_method1("recheck", (request,))?;
            let hidden = py
                .import("lock_policy")?
                .call_method1("hidden", (digest,))?;
            Ok(board_history_page(
                rows.bind(py).cast()?,
                queues.bind(py),
                &hidden,
                12,
                uid.bind(py),
                id.is_truthy(py)?,
                &py.import("jobs")?.getattr("_history_result")?,
            )?
            .into_any()
            .unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(board_list, m)?)?;
    m.add_function(wrap_pyfunction!(board_history, m)?)?;
    m.add_function(wrap_pyfunction!(board_sections, m)?)?;
    m.add_function(wrap_pyfunction!(board_history_page, m)?)?;
    m.add_function(wrap_pyfunction!(board_history_details, m)?)?;
    Ok(())
}
