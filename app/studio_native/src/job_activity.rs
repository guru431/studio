//! Сводка фоновых заданий. Право на просмотр карточек проверяет сервер.
use crate::text::space;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn activity_users<'py>(
    users: &Value<'py>,
    photos: &Value<'py>,
    kinds: &Value<'py>,
    sessions: &Value<'py>,
    initiators: &Dict<'py>,
    links: &Dict<'py>,
    media_jobs: &Value<'py>,
    active: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(users.py())?;
    for row in users.try_iter()? {
        ids.add(row?.get_item(0)?)?;
    }
    for job in photos.try_iter()? {
        let job = job?;
        if kinds.contains(job.getattr("kind")?)? && job.getattr("finished_at")?.is_none() {
            ids.add(job.getattr("user_id")?)?;
        }
    }
    for link in sessions.try_iter()? {
        let link = link?;
        if link.getattr("turns")?.is_truthy()? {
            ids.add(link.getattr("acc")?.getattr("user_id")?)?;
        }
    }
    for (key, turn) in initiators {
        if let Some(link) = links.get_item(key.get_item(0)?)?.filter(|v| !v.is_none()) {
            let user = turn.getattr("user_id")?;
            ids.add(if user.is_none() {
                link.getattr("user_id")?
            } else {
                user
            })?;
        }
    }
    for item in media_jobs.try_iter()? {
        let item = item?;
        if active.contains(item.get_item(2)?.get_item("state")?)? {
            ids.add(item.get_item(1)?.get_item("owner")?)?;
        }
    }
    Ok(ids)
}

#[pyfunction]
pub fn activity_waiting<'py>(
    uid: &Value<'py>,
    chats: &Value<'py>,
    cards: &Value<'py>,
    waiting: &Dict<'py>,
    hide_owui: bool,
    now: f64,
    lifetime: f64,
) -> PyResult<List<'py>> {
    let py = uid.py();
    let mut found = Vec::new();
    let mut add =
        |section: &str, href: String, title: Value<'py>, started: Value<'py>| -> PyResult<()> {
            found.push((
            started.extract::<f64>()?,
            obj!(py,"id"=>&href,"section"=>section,"href"=>&href,"title"=>title,"started"=>started),
        ));
            Ok(())
        };
    for row in chats.try_iter()? {
        let row = row?;
        let title = row.get_item(1)?;
        let title = if title.is_truthy()? {
            title
        } else {
            PyString::new(py, "").into_any()
        };
        add(
            "chat",
            format!("chat/{}", row.get_item(0)?),
            title,
            row.get_item(2)?,
        )?;
    }
    for item in cards.try_iter()? {
        let item = item?;
        let href = format!(
            "code/{}/{}/{}",
            item.get_item(0)?,
            item.get_item(1)?,
            item.get_item(2)?
        );
        add("code", href, item.get_item(3)?, item.get_item(4)?)?;
    }
    for pair in waiting.items() {
        let key = pair.get_item(0)?;
        let value = pair.get_item(1)?;
        let started = value.get_item(1)?;
        if now - started.extract::<f64>()? > lifetime {
            waiting.del_item(key)?;
        } else if !hide_owui && value.get_item(0)?.eq(uid)? {
            add(
                "owui",
                format!("owui/{}/{}", key.get_item(0)?, key.get_item(1)?),
                PyString::new(py, "Open WebUI").into_any(),
                started,
            )?;
        }
    }
    found.sort_by(|a, b| a.0.total_cmp(&b.0));
    PyList::new(py, found.into_iter().map(|(_, item)| item))
}

#[pyfunction]
pub fn activity_page<'py>(
    rows: &List<'py>,
    queues: &Dict<'py>,
    hidden: &Value<'py>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let items = PyList::empty(py);
    for row in rows.iter().take(limit) {
        if !hidden.contains(row.get_item("section")?)? {
            items.append(row)?;
        }
    }
    let counts = PyDict::new(py);
    for (key, value) in queues {
        if !hidden.contains(&key)? {
            counts.set_item(key, value)?;
        }
    }
    Ok(obj!(py,"items"=>items, "more"=>rows.len()>limit,"queues"=>counts))
}

#[pyfunction]
pub fn activity_answers<'py>(
    answers: &Dict<'py>,
    uid: &Value<'py>,
    after: f64,
) -> PyResult<Dict<'py>> {
    let mine = PyDict::new(answers.py());
    for (mid, item) in answers {
        if item.get_item(0)?.eq(uid)? && item.get_item(2)?.ge(after)? {
            mine.set_item(mid, item)?;
        }
    }
    Ok(mine)
}

#[pyfunction]
pub fn activity_media<'py>(
    rows: &Value<'py>,
    ident: &str,
    queues: Option<&Dict<'py>>,
    states: &Value<'py>,
) -> PyResult<List<'py>> {
    let tasks = PyList::empty(rows.py());
    for item in rows.try_iter()? {
        let item = item?;
        if ident.is_empty() || item.get_item("id")?.eq(ident)? {
            tasks.append(item)?;
        }
    }
    if let Some(queues) = queues {
        let (mut queued, mut running) = (0usize, 0usize);
        for state in states.try_iter()? {
            match state?.extract::<&str>()? {
                "queued" => queued += 1,
                "running" => running += 1,
                _ => (),
            }
        }
        queues.set_item("media", obj!(rows.py(),"queued"=>queued,"running"=>running))?;
    }
    Ok(tasks)
}

#[pyfunction]
pub fn activity_speech(
    item: &Dict<'_>,
    key: &Value<'_>,
    started: &Value<'_>,
    failed: &Value<'_>,
) -> PyResult<()> {
    if failed.is_truthy()? {
        item.set_item("state", "error")?;
        item.set_item("detail", failed.get_item("detail")?)?;
    }
    item.set_item("id", key)?;
    item.set_item("started", started)
}

#[pyfunction]
pub fn activity_title(text: &str, limit: usize) -> String {
    match text.char_indices().nth(limit) {
        Some((end, _)) => format!("{}…", text[..end].trim_end_matches(space)),
        None => text.to_owned(),
    }
}
