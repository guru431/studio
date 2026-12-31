//! Допуск к выгрузке истории и состав файлов. Проверка занятости и резервирование
//! идут без приостановки после последнего обращения к хранилищу.
use crate::archive_delivery::{archive_issue, archive_response};
use crate::archive_index::export_ticket;
use crate::archive_store::{archive_knowledge, archive_project, archive_related};
use crate::async_task::{Io, Task, Value};
use crate::export_state::{export_limits, export_options};
use crate::history_sources::archive_project_rows;
use crate::sqlite::Obj;
use crate::takeout::{
    gallery_page, takeout_agent_events, takeout_code_chats, takeout_security_events,
    takeout_speeches,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyIterator, PyList};

const CHATS: &str = "SELECT id FROM chats WHERE deleted IS NULL AND protected_used = 0";
const LIVE: &str = " AND deleted IS NULL";

#[pyfunction]
fn archive_source_rules<'py>(policy: &Obj<'py>, photos: &str, videos: &str) -> PyResult<Obj<'py>> {
    let py = policy.py();
    let live_mcp = PyDict::new(py);
    let active = |table: &str| -> PyResult<String> {
        let clause = format!(" AND NOT {}", policy.call1((table,))?);
        live_mcp.set_item(table, &clause)?;
        Ok(format!("{LIVE}{clause}"))
    };
    let transcripts = active("transcripts")?;
    let scans = active("scans")?;
    let photo_feed = format!(
        "SELECT p.*, json_extract(p.photo, '$.source_media_id') AS source_media_id, \
         json_extract(p.photo, '$.mask_media_id') AS mask_media_id FROM ({photos}) p \
         LEFT JOIN mcp_servers s ON s.id = p.server_id WHERE s.protected = 0"
    );
    let video_feed = format!(
        "SELECT v.* FROM ({videos}) v LEFT JOIN mcp_servers s ON s.id = v.server_id WHERE s.protected = 0"
    );
    let media = ("media_id",);
    let image = ("media_id", "source_media_id", "mask_media_id");
    let video = ("media_id", "source_media_id");
    let chats = format!(
        " AND message_id IN (SELECT id FROM messages WHERE unchosen = 0 AND chat_id IN ({CHATS}))"
    );
    let refs = obj!(py,
        "chat"=>("attachments",media,chats),
        "photo"=>("images",image,LIVE),
        "video"=>("videos",video,LIVE),
        "transcribe"=>("transcripts",("source_media_id","result_media_id","listen_media_id"),&transcripts),
        "ocr"=>("scans",("source_media_id",),&scans),
        "speech"=>("speeches",media,active("speeches")?),
        "voices"=>("voices",media,LIVE),
        "translate"=>("translations",("source_media_id",),active("translations")?));
    // Дополнительные таблицы имеют собственный user_id. Медиаданные защищённых
    // записей не должны попасть в архив и через вторичную ссылку.
    let more = obj!(py,
        "chat"=>(("chat_media",media,format!("{LIVE} AND chat_id IN ({CHATS})")),("chat_project_files",media,"")),
        "photo"=>((format!("({photo_feed})"),image,""),),
        "video"=>((format!("({video_feed})"),video,""),),
        "transcribe"=>(("transcript_files",media,format!(" AND transcript_id IN (SELECT id FROM transcripts WHERE 1{transcripts})")),),
        "ocr"=>(("scan_pages",media,format!(" AND scan_id IN (SELECT id FROM scans WHERE 1{scans})")),),
        "voices"=>(("voice_samples",media," AND voice_id IN (SELECT id FROM voices WHERE deleted IS NULL) \
                    AND id NOT IN (SELECT id FROM voice_sample_trash)"),));
    (LIVE, live_mcp, refs, photo_feed, video_feed, more).into_bound_py_any(py)
}

// Проекты читаются по одному. Пока клиент принимает запись, в памяти
// остаётся только список самих проектов, без курсора и деревьев остальных папок.
#[pyclass(module = "studio_native._core")]
struct ArchiveProjects {
    user: i64,
    files: Value,
    projects: Py<PyIterator>,
}

#[pymethods]
impl ArchiveProjects {
    #[new]
    fn new(py: Python<'_>, user: i64, files: Value) -> PyResult<Self> {
        let rows = archive_project_rows(&super::db(py)?, user.into_pyobject(py)?.as_any())?;
        Ok(Self {
            user,
            files,
            projects: rows.try_iter()?.unbind(),
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let Some(row) = self.projects.bind(py).clone().next().transpose()? else {
            return Ok(None);
        };
        let memory = py.import("memory")?;
        archive_project(
            &super::db(py)?,
            self.user,
            &row,
            self.files.bind(py),
            &py.import("chat_project_files")?
                .getattr("protected_media")?,
            &memory.getattr("enabled")?,
            &memory.getattr("list_for")?,
        )
        .map(Some)
    }
}

#[pyfunction]
fn archive_rows<'py>(
    table: &str,
    user: i64,
    rows: &Obj<'py>,
    files: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    match table {
        "images" | "videos" => gallery_page(user, rows, files, table == "videos"),
        "transcripts" | "scans" | "translations" | "voices" => {
            let live = if table == "voices" {
                py.import("voices")?.getattr("LIVE")?.extract::<String>()?
            } else {
                String::new()
            };
            archive_related(
                &super::db(py)?,
                table,
                user.into_pyobject(py)?.as_any(),
                rows,
                files,
                &live,
            )
        }
        "speeches" => takeout_speeches(rows, files),
        "knowledge_bases" => archive_knowledge(
            &super::db(py)?,
            user,
            rows,
            py.import("knowledge")?.getattr("OVERLAP")?.extract()?,
        ),
        "code_chats" => takeout_code_chats(rows),
        "agent_events" => takeout_agent_events(rows),
        "security_events" => takeout_security_events(rows),
        _ => Err(PyValueError::new_err("archive table")),
    }
}

#[pyfunction]
fn archive_tables(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let tables = PyDict::new(py);
    let collect = wrap_pyfunction!(archive_rows, py)?;
    let partial = py.import("functools")?.getattr("partial")?;
    for (section, table) in [
        ("photo", "images"),
        ("video", "videos"),
        ("transcribe", "transcripts"),
        ("ocr", "scans"),
        ("speech", "speeches"),
        ("voices", "voices"),
        ("translate", "translations"),
        ("knowledge", "knowledge_bases"),
        ("code", "code_chats"),
        ("agents", "agent_events"),
        ("security", "security_events"),
    ] {
        tables.set_item(section, (table, partial.call1((&collect, table))?))?;
    }
    Ok(tables)
}

fn refuse(py: Python<'_>, status: u16, detail: &Obj<'_>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("fastapi")?
            .call_method1("HTTPException", (status, detail))?,
    ))
}

async fn share_ready(io: &Io) -> PyResult<()> {
    let checked = io
        .wait(|py| {
            let stat = py
                .import("state")?
                .getattr("CFG")?
                .getattr("media_dir")?
                .getattr("stat")?;
            py.import("asyncio")?.call_method1("to_thread", (stat,))
        })
        .await;
    Python::attach(|py| match checked {
        Err(err) if err.is_instance_of::<PyOSError>(py) => {
            let app = py.import("takeout")?;
            app.getattr("log")?
                .call_method1("warning", ("export: хранилище недоступно",))?;
            Err(refuse(py, 503, &app.getattr("STORAGE")?)?)
        }
        other => other.map(drop),
    })
}

#[pyfunction]
fn archive_check_storage() -> Task {
    Task::new(move |io| async move {
        share_ready(&io).await?;
        Ok(Python::attach(|py| py.None()))
    })
}

async fn media_rows(io: &Io, user: i64, sections: &Value) -> PyResult<Value> {
    let (rows, check) = Python::attach(|py| -> PyResult<_> {
        let rows = py
            .import("takeout")?
            .call_method1("_media_rows", (user, sections))?;
        let check = rows.is_truthy()?;
        Ok((rows.unbind(), check))
    })?;
    if check {
        share_ready(io).await?;
    }
    Ok(rows)
}

#[pyfunction]
fn archive_prepare(request: Value, requested: Vec<String>) -> Task {
    Task::new(move |io| async move {
        let (user, sections, now) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("takeout")?;
            let sections = match export_options(requested, app.getattr("SECTIONS")?.cast()?) {
                Err(e) if e.is_instance_of::<PyValueError>(py) => {
                    let detail = obj!(py,"code"=>"invalid","message"=>"выберите разделы выгрузки");
                    return Err(refuse(py, 400, &detail)?);
                }
                other => other?,
            };
            let user = super::uid(request.bind(py))?.extract()?;
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            export_limits(
                app.getattr("EXPORTS")?.cast()?,
                None,
                now,
                app.getattr("EXPORT_TTL_SEC")?.extract()?,
                app.getattr("EXPORT_KEEP")?.extract()?,
            )?;
            Ok((user, sections.into_any().unbind(), now))
        })?;
        let rows = media_rows(&io, user, &sections).await?;
        Python::attach(|py| {
            let app = py.import("takeout")?;
            let timing = (
                now,
                app.getattr("EXPORT_TTL_SEC")?.extract()?,
                app.getattr("EXPORT_KEEP")?.extract()?,
            );
            Ok(archive_issue(
                app.getattr("EXPORTS")?.cast()?,
                user,
                sections.bind(py),
                rows.bind(py).cast()?,
                timing,
                &py.import("secrets")?.getattr("token_urlsafe")?,
                &app.getattr("export_summary")?,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn archive_admit(user: i64, token: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let sections = Python::attach(|py| {
            let app = py.import("takeout")?;
            let held = app.getattr("EXPORTS")?.call_method1("get", (token,))?;
            let limit = app.getattr("EXPORT_TTL_SEC")?.extract()?;
            match export_ticket(&held, user, &py.import("clock")?.getattr("NOW")?, limit)? {
                Some(sections) => Ok(sections.unbind()),
                None => Err(refuse(py, 404, &py.import("media")?.getattr("GONE")?)?),
            }
        })?;
        let rows = media_rows(&io, user, &sections).await?;
        Python::attach(|py| {
            let app = py.import("takeout")?;
            let running = app.getattr("RUNNING")?.cast_into::<PyDict>()?;
            if running.contains(user)? {
                return Err(refuse(py, 409, &app.getattr("BUSY")?)?);
            }
            if request.is_none(py) {
                return (sections, rows).into_py_any(py);
            }
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            let lifecycle = (
                app.getattr("_stream")?,
                app.getattr("_release")?,
                py.import("weakref")?.getattr("finalize")?,
            );
            let http = (
                app.getattr("media")?,
                app.getattr("StreamingResponse")?,
                py.import("clock")?.getattr("NOW")?,
                app.getattr("log")?,
            );
            archive_response(
                &running,
                user,
                sections.bind(py),
                rows.bind(py),
                &digest,
                lifecycle,
                http,
            )
            .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ArchiveProjects>()?;
    m.add_function(wrap_pyfunction!(archive_tables, m)?)?;
    m.add_function(wrap_pyfunction!(archive_source_rules, m)?)?;
    m.add_function(wrap_pyfunction!(archive_check_storage, m)?)?;
    m.add_function(wrap_pyfunction!(archive_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(archive_admit, m)?)?;
    Ok(())
}
