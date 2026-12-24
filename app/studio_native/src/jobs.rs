//! Представление заданий, уже отобранных сервером по учётке и открытым разделам.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
use std::collections::HashMap;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn job_window(
    now: f64,
    seen: Option<f64>,
    since: Option<f64>,
    recent: f64,
    maximum: f64,
) -> (f64, f64) {
    let start = match seen.filter(|n| n.is_finite() && *n > 0.) {
        Some(t) => (now - maximum).max((now - recent).min(t)),
        None => now - recent,
    };
    (
        start,
        since.map_or(start, |n| if n < start { start } else { n }),
    )
}

#[pyfunction]
pub fn job_lists<'py>(
    items: &List<'py>,
    chat: &List<'py>,
    limit: usize,
) -> PyResult<(List<'py>, List<'py>)> {
    let mut running = vec![];
    let mut finished = vec![];
    for item in items.iter().chain(chat.iter()) {
        let end = item.get_item("finished")?;
        if end.is_none() {
            running.push((item.get_item("started")?.extract::<f64>()?, item));
        } else {
            finished.push((end.extract::<f64>()?, item));
        }
    }
    running.sort_by(|a, b| b.0.total_cmp(&a.0));
    finished.sort_by(|a, b| b.0.total_cmp(&a.0));
    let py = items.py();
    Ok((
        PyList::new(py, running.into_iter().map(|(_, v)| v))?,
        PyList::new(py, finished.into_iter().take(limit).map(|(_, v)| v))?,
    ))
}

#[pyfunction]
pub fn job_history<'py>(
    sections: &Dict<'py>,
    workbench: &List<'py>,
    offset: usize,
    limit: usize,
) -> PyResult<List<'py>> {
    let py = sections.py();
    let mut pending = vec![];
    for (name, rows) in sections.iter() {
        let section = name.extract::<&str>()?;
        for row in rows.try_iter()? {
            let row = row?;
            let id = row.get_item("id")?.extract::<String>()?;
            let started = row.get_item("created")?;
            let end = row.get_item("finished")?;
            pending.push((
                !end.is_none(),
                started.extract::<f64>()?,
                id,
                Some(section.to_owned()),
                row,
            ));
        }
    }
    for item in workbench.iter() {
        pending.push((
            !item.get_item("finished")?.is_none(),
            item.get_item("started")?.extract::<f64>()?,
            item.get_item("id")?.extract::<String>()?,
            None,
            item,
        ));
    }
    pending.sort_by(|a, b| {
        a.0.cmp(&b.0)
            .then_with(|| b.1.total_cmp(&a.1))
            .then_with(|| a.2.cmp(&b.2))
    });
    let out = PyList::empty(py);
    // Собираем словари только для той страницы, которую получит клиент.
    for (_, _, id, section, row) in pending.into_iter().skip(offset).take(limit) {
        if let Some(section) = section {
            out.append(
                obj!(py, "id"=>&id,"section"=>&section,"state"=>row.get_item("state")?,
                "started"=>row.get_item("created")?,"finished"=>row.get_item("finished")?,
                "href"=>format!("{section}?id={id}")),
            )?;
        } else {
            out.append(row)?;
        }
    }
    Ok(out)
}

type Chat<'py> = (String, Value<'py>, f64);

fn queued(row: &Value<'_>) -> PyResult<f64> {
    let value = row.get_item("queued")?;
    if value.is_none() {
        row.get_item("created")?.extract()
    } else {
        value.extract()
    }
}

#[pyfunction]
pub fn speech_jobs<'py>(
    going: &List<'py>,
    done: &List<'py>,
) -> PyResult<(Vec<Chat<'py>>, Vec<Chat<'py>>)> {
    let mut groups = HashMap::new();
    let mut running: Vec<Chat<'py>> = vec![];
    let mut finished = vec![];
    let key = |row: &Value<'py>| -> PyResult<String> {
        let id = row.get_item("chat_id")?;
        if id.is_truthy()? {
            id.extract()
        } else {
            row.get_item("id")?.extract()
        }
    };
    let rank = |row: &Value<'py>| -> PyResult<(bool, f64, String)> {
        Ok((
            !row.get_item("state")?.eq("working")?,
            queued(row)?,
            row.get_item("id")?.extract()?,
        ))
    };
    for row in going.iter() {
        let id = key(&row)?;
        let time = queued(&row)?;
        if let Some(&pos) = groups.get(&id) {
            let (_, first, start): &mut Chat<'_> = &mut running[pos];
            *start = start.min(time);
            if rank(&row)? < rank(first)? {
                *first = row;
            }
        } else {
            groups.insert(id.clone(), running.len());
            running.push((id, row, time));
        }
    }
    // Завершённые поступают от новых к старым. Чат с активной репликой уже показан.
    for row in done.iter() {
        let id = key(&row)?;
        if groups.insert(id.clone(), 0).is_none() {
            let time = queued(&row)?;
            finished.push((id, row, time));
        }
    }
    Ok((running, finished))
}

#[pyfunction]
pub fn gallery_jobs<'py>(
    rows: &Value<'py>,
    section: &str,
    title: &str,
    active: &Value<'py>,
    cancel: &Bound<'py, PyString>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let end = row.get_item("finished")?;
        let status = row.get_item("status")?;
        let status_text = status.extract::<&str>().unwrap_or_default();
        let state = if end.is_none() {
            "running"
        } else {
            match status_text {
                "completed" => "done",
                "cancelled" => "cancelled",
                _ => "error",
            }
        };
        let model = row.get_item("model")?;
        let model = if model.is_truthy()? {
            model
        } else {
            row.get_item("tool")?
        };
        let detail = match status_text {
            "queued" => "В очереди",
            "waiting_gpu" => "Ожидает GPU",
            "running" => "Генерирую",
            "saving" => "Сохраняю",
            "completed" => "Готово",
            "cancelled" => "Отменено",
            _ => "Ошибка",
        };
        let error = row.get_item("error")?;
        let id = row.get_item("id")?;
        let item = obj!(py,"section"=>section,"id"=>row.get_item("mcp_job_id")?,"state"=>state,
            "title"=>format!("{title} · {model}"),"started"=>row.get_item("created")?,"finished"=>end,
            "href"=>format!("{section}?id={id}"),"detail"=>if error.is_truthy()?{error}else{PyString::new(py,detail).into_any()});
        if active.contains(&status)? {
            item.set_item("cancel", cancel.call_method1("format", (id,))?)?;
        }
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn series_strengths(start: f64, end: f64, count: usize) -> PyResult<Vec<f64>> {
    // Округление до двадцатых совпадает с series.js, включая убывающий диапазон.
    if count < 2 {
        return Err(PyValueError::new_err(count));
    }
    let mut values = Vec::new();
    for i in 0..count {
        let step =
            ((start + (end - start) * i as f64 / (count - 1) as f64) * 20. + 0.5).floor() / 20.;
        if values.last() == Some(&step) {
            return Err(PyValueError::new_err(count));
        }
        values.push(step);
    }
    Ok(values)
}

#[pyfunction]
pub fn video_update<'py>(
    row: &Value<'py>,
    body: &Dict<'py>,
    active: &Value<'py>,
) -> PyResult<Value<'py>> {
    use pyo3::IntoPyObjectExt;
    let field = |key: &str, numeric: bool| -> PyResult<Value<'py>> {
        if let Some(v) = body.get_item(key)? {
            if (numeric && v.is_exact_instance_of::<PyInt>())
                || (!numeric
                    && v.extract::<&str>()
                        .is_ok_and(|s| !crate::text::trim(s).is_empty()))
            {
                return Ok(v);
            }
        }
        row.get_item(key)
    };
    let status = body
        .get_item("status")?
        .unwrap_or_else(|| body.py().None().into_bound(body.py()));
    let limit = if status.eq("completed")? { 99 } else { 100 };
    let state = if active.contains(&status)? {
        status
    } else {
        row.get_item("state")?
    };
    let progress = field("progress", true)?;
    let progress = if progress.lt(0)? {
        0
    } else if progress.gt(limit)? {
        limit
    } else {
        progress.extract::<i32>()?
    };
    (
        state,
        progress,
        field("detail", false)?,
        field("prompt", false)?,
        field("prompt_source", false)?,
        field("seed", true)?,
        row.get_item("id")?,
    )
        .into_bound_py_any(row.py())
}
