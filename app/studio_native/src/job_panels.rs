//! Карточки выбранных заданий с учётом этапа в памяти и состояния очереди.
use crate::panel::{chat_job, history_job};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn video_transfer<'py>(transfers: &Dict<'py>, ident: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = transfers.py();
    let Some(transfer) = transfers.get_item(ident)?.filter(|v| !v.is_none()) else {
        return Ok(PyDict::new(py));
    };
    Ok(obj!(py, "transfer" => transfer.cast::<PyDict>()?.copy()?,
        "detail" => "Сохраняю в Studio", "progress" => py.None()))
}

#[pyfunction]
pub fn job_panels<'py>(
    section: &str,
    rows: &Value<'py>,
    jobs: &Dict<'py>,
    labels: (Dict<'py>, &str, Dict<'py>),
    card: &Value<'py>,
    waiting: &Value<'py>,
    scans: (Value<'py>, Value<'py>),
) -> PyResult<Bound<'py, PyList>> {
    let (states, cancel, models) = labels;
    let (unread, notice) = scans;
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        let running = row.get_item("finished")?.is_none();
        let job = jobs.get_item(&id)?.filter(|v| !v.is_none());
        let detail = match (section, &job) {
            ("photo", Some(job)) if running => job.getattr("detail")?,
            ("transcribe", Some(job)) if running => job.getattr("stage")?,
            ("transcribe", _) if row.get_item("state")?.eq("queued")? => waiting.call1((&row,))?,
            ("ocr" | "translate", Some(job)) if row.get_item("state")?.eq("working")? => {
                job.getattr("stage")?
            }
            _ => row.get_item("detail")?,
        };
        let item = history_job(section, &row, &detail, &states, cancel, &models, "")?;
        if running {
            card.call1((&item, section, &id))?;
        }
        match (section, job) {
            // У серии отсчёт начинается с перехода в работу.
            ("photo", Some(job)) => item.set_item("started", job.getattr("started")?)?,
            ("video", _) => item.update(video_transfer(jobs, &id)?.as_mapping())?,
            ("ocr", _)
                if item.as_any().get_item("state")?.eq("done")? && unread.contains(&id)? =>
            {
                item.set_item("state", "error")?;
                item.set_item("detail", &notice)?;
            }
            _ => {}
        }
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn chat_panels<'py>(
    rows: &Value<'py>,
    streams: &Dict<'py>,
    answers: &Value<'py>,
    card: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        let item = if answers.is_none() {
            let writing = match streams.get_item(&id)? {
                Some(live) if !live.is_none() => live.getattr("content")?.is_truthy()?,
                _ => false,
            };
            let item = chat_job(&row, answers, writing)?;
            card.call1((&item, "chat", id))?;
            item
        } else {
            chat_job(&row, &answers.get_item(id)?, false)?
        };
        out.append(item)?;
    }
    Ok(out)
}
