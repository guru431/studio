//! Merge job sources on the request's connection. The file-based queue is inspected once
//! per request, including requests filtered by a single job ID.
use crate::activity_queries::active_accounts;
use crate::job_activity::{activity_answers, activity_users};
use crate::job_board::{job_selection, speech_headers, speech_panels};
use crate::job_panels::chat_panels;
use crate::jobs::{gallery_jobs, speech_jobs};
use crate::panel::media_job;
use crate::record_pages::{activity_gallery, activity_replies};
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::PyFileNotFoundError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyIterator, PyList, PySet, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Job<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Sources<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Dict<'py>, Dict<'py>);

#[pyfunction]
fn board_accounts<'py>(
    db: &Obj<'py>,
    running: &Dict<'py>,
    gallery: &Obj<'py>,
    cutoff: &Obj<'py>,
    sources: Sources<'py>,
    media: &Obj<'py>,
    active: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let (photos, kinds, sessions, initiators, links) = sources;
    let (sql, args) = active_accounts(running, gallery, cutoff)?;
    activity_users(
        &db.run(&sql, args)?,
        &photos,
        &kinds,
        &sessions,
        &initiators,
        &links,
        media,
        active,
    )
}

#[pyfunction]
pub(super) fn board_history_rows<'py>(
    db: &Obj<'py>,
    source: (&str, &str),
    uid: &Obj<'py>,
    running: &Obj<'py>,
    terminal: &Obj<'py>,
    hidden: (String, Tuple<'py>),
    page: (Obj<'py>, Obj<'py>),
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let ((current, args), (ended, values)) =
        job_selection(source.0, source.1, uid, running, terminal, hidden, page)?;
    Ok((db.all(&current, args)?, db.all(&ended, values)?))
}

#[pyfunction]
pub(super) fn board_speech<'py>(
    db: &Obj<'py>,
    uid: i64,
    going: &List<'py>,
    done: &List<'py>,
    length: usize,
    since: f64,
    callbacks: (Dict<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<List<'py>> {
    let (jobs, waiting, item) = callbacks;
    let groups = speech_jobs(going, done)?.into_pyobject(db.py())?;
    let headers = match speech_headers(uid, &groups, length, since)? {
        Some((sql, args)) => db.run(sql, args)?,
        None => PyTuple::empty(db.py()).into_any(),
    };
    speech_panels(&groups, &headers, &jobs, &waiting, &item, length)
}

#[pyfunction]
pub(super) fn board_gallery<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    after: &Obj<'py>,
    photos: &str,
    videos: &str,
    active: &Obj<'py>,
    cancel: &Obj<'py>,
) -> PyResult<List<'py>> {
    let items = PyList::empty(db.py());
    for (section, query, title) in [("photo", photos, "Картинка"), ("video", videos, "Ролик")]
    {
        let rows = db.run(&activity_gallery(query), (uid, after))?;
        let jobs = gallery_jobs(
            &rows,
            section,
            title,
            active,
            cancel.get_item(section)?.cast()?,
        )?;
        items.call_method1("extend", (jobs,))?;
    }
    Ok(items)
}

#[pyfunction]
pub(super) fn board_answers<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    after: f64,
    answers: &Dict<'py>,
    streams: &Dict<'py>,
    card: &Obj<'py>,
) -> PyResult<List<'py>> {
    let mine = activity_answers(answers, uid, after)?;
    if mine.is_empty() {
        return Ok(PyList::empty(db.py()));
    }
    let (sql, args) = activity_replies(uid, &mine)?;
    chat_panels(&db.all(&sql, args)?, streams, &mine, card)
}

#[pyfunction]
fn board_workbench_job<'py>(
    folder: &Obj<'py>,
    uid: &Obj<'py>,
    read: &Obj<'py>,
    status: &Obj<'py>,
) -> PyResult<Option<Job<'py>>> {
    let job = read.call1((
        folder.call_method1("joinpath", ("job.json",))?,
        PyDict::new(folder.py()),
    ))?;
    if !job.contains("owner")?
        || (!uid.is_none() && job.get_item("owner")?.ne(uid)?)
        || folder
            .call_method1("joinpath", ("purge",))?
            .call_method0("exists")?
            .is_truthy()?
    {
        return Ok(None);
    }
    let info = status.call1((folder,))?;
    let state = info.call_method1("get", ("state",))?;
    if matches!(
        state.extract::<&str>(),
        Ok("queued" | "running" | "done" | "cancelled" | "failed")
    ) {
        return Ok(Some((folder.clone(), job, info)));
    }
    Ok(None)
}

/// Каталог заданий просматривается по одному, без списка всех job.json в памяти.
#[pyclass(module = "studio_native._core")]
struct WorkbenchJobs {
    folders: Py<PyIterator>,
    uid: Py<PyAny>,
    read: Py<PyAny>,
    status: Py<PyAny>,
}

#[pymethods]
impl WorkbenchJobs {
    #[new]
    fn new(spool: &Obj<'_>, uid: Py<PyAny>) -> PyResult<Self> {
        let root = spool.call_method0("root")?;
        let folders = if root.is_none() || !root.call_method0("is_dir")?.is_truthy()? {
            PyTuple::empty(spool.py()).as_any().try_iter()?
        } else {
            spool.call_method1("jobs", (root,))?.try_iter()?
        };
        Ok(Self {
            folders: folders.unbind(),
            uid,
            read: spool.getattr("read")?.unbind(),
            status: spool.getattr("status")?.unbind(),
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&self, py: Python<'py>) -> PyResult<Option<Job<'py>>> {
        for folder in self.folders.bind(py).clone() {
            let entry = board_workbench_job(
                &folder?,
                self.uid.bind(py),
                self.read.bind(py),
                self.status.bind(py),
            )?;
            if entry.is_some() {
                return Ok(entry);
            }
        }
        Ok(None)
    }
}

#[pyfunction]
fn board_media<'py>(
    rows: &Obj<'py>,
    after: &Obj<'py>,
    terminal: &Obj<'py>,
    states: &Dict<'py>,
    ttl: &Obj<'py>,
    ident: &str,
    queues: Option<&Dict<'py>>,
) -> PyResult<List<'py>> {
    let items = PyList::empty(rows.py());
    let (mut queued, mut running) = (0usize, 0usize);
    for entry in rows.try_iter()? {
        let (folder, job, info): Job<'py> = entry?.extract()?;
        let state = info.get_item("state")?;
        match state.extract::<&str>()? {
            "queued" => queued += 1,
            "running" => running += 1,
            _ => (),
        }
        let name = folder.getattr("name")?;
        let mut finished = info.call_method1("get", ("finished",))?;
        if terminal.contains(state)? {
            if finished.is_none() {
                match folder
                    .call_method1("joinpath", ("status.json",))?
                    .call_method0("stat")
                {
                    Ok(meta) => finished = meta.getattr("st_mtime")?,
                    Err(e) if e.is_instance_of::<PyFileNotFoundError>(rows.py()) => continue,
                    Err(e) => return Err(e),
                }
            }
            if finished.lt(after)? {
                continue;
            }
        }
        if ident.is_empty() || name.eq(ident)? {
            items.append(media_job(
                name.extract()?,
                &job,
                info.cast()?,
                &finished,
                states,
                ttl,
            )?)?;
        }
    }
    if let Some(q) = queues {
        q.set_item("media", obj!(rows.py(),"queued"=>queued,"running"=>running))?;
    }
    Ok(items)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkbenchJobs>()?;
    m.add_function(wrap_pyfunction!(board_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(board_history_rows, m)?)?;
    m.add_function(wrap_pyfunction!(board_speech, m)?)?;
    m.add_function(wrap_pyfunction!(board_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(board_answers, m)?)?;
    m.add_function(wrap_pyfunction!(board_workbench_job, m)?)?;
    m.add_function(wrap_pyfunction!(board_media, m)?)?;
    Ok(())
}
