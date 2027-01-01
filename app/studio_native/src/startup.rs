//! Порядок подготовки базы, восстановления и остановки служб. Все обращения
//! к состоянию приложения выполняются в исходном потоке asyncio.
use crate::async_task::{Task, Value};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

const SHUTDOWN: &[&str] = &[
    "images.stop",
    "transcripts.stop",
    "translate.stop",
    "ocr.stop",
    "speeches.stop",
    "chat.stop_all",
    "chat_project_files.stop_indexer",
    "knowledge.stop",
    "project_mirrors.stop",
    "bridge.stop",
    "owui_link.stop",
    "push.stop",
    "totp.stop",
    "media.settle",
    "my_files.close_link_snapshots",
    "state.close_pinned",
];
const STOP_USER: &[&str] = &[
    "images.forget_user",
    "mcp_sections.stop_user",
    "chat.stop_user",
    "videos.cancel_user",
    "transcripts.stop_user",
    "translate.stop_user",
    "ocr.stop_user",
    "speeches.stop_user",
    "knowledge.stop_user",
];

#[pyfunction]
fn service_registry(py: Python<'_>) -> PyResult<(Obj<'_>, Obj<'_>, Obj<'_>)> {
    let caches = obj!(py,
        "card" => "TYPICAL",
        "knowledge_records" => "_DEADLINES",
        "work_news" => "RUNNING",
        "chat_limits" => "COMPACTING LIMITS NO_TOOLS NO_USAGE STREAMS ANSWERED",
        "chat_exports" => "RUNNING ARCHIVES",
        "chat_project_files" => "PARTIAL",
        "chat_pending" => "SENT",
        "chat_preview" => "VIEWS",
        "code_chats" => "NEW_CHATS",
        "code_transport" => "RECEIPTS PDFS",
        "cleaner_client" => "TICKETS LOCKS",
        "cleaner_route" => "_WARNED LOCKS",
        "code_visualizations" => "VIEWS",
        "images" => "JOBS",
        "mcp_contracts" => "STATUS",
        "mcp_sections" => "HISTORY_ACTIVE",
        "mcp_sources" => "CACHE",
        "media" => "ARCHIVES SAVING REMOVING WRITERS",
        "media_library" => "WRITERS",
        "media_workbench" => "STAGED RELEASES JOB_POLICIES",
        "my_files" => "LINK_OPEN_IDS LINK_OPEN_IPS OFFICE_CACHE",
        "ocr" => "JOBS RUNNERS LEASED SETTLING EXTERNAL RELEASING LINES_FAILED",
        "operations" => "_EPOCHS",
        "owui" => "FAILS FILE_LOCKS CHAT_LOCKS _WATCHES",
        "owui_link" => "WAITING",
        "owui_tokens" => "TOKENS LOCKS",
        "project_mirrors" => "TRANSFERS RESULTS",
        "screenlock" => "CHALLENGES",
        "speech" => "LIMITS",
        "speeches" => "SAYING GLUING JOBS RUNNERS EPOCHS FAILED",
        "takeout" => "EXPORTS RUNNING",
        "transcripts" => "JOBS RUNNERS EPOCHS MINUTES DUBBING",
        "library_search" => "SEARCHES",
        "translate" => "JOBS RUNNERS",
        "videos" => "TRANSFERS WATCHING PAUSED",
        "voices" => "PROBING",
        "yandex_disk" => "UPLOADS DOWNLOADS",
    );
    Ok((
        PyTuple::new(py, SHUTDOWN)?.into_any(),
        PyTuple::new(py, STOP_USER)?.into_any(),
        caches.into_any(),
    ))
}

fn run(app: &Obj<'_>, hooks: &[(&str, &str)]) -> PyResult<()> {
    for &(module, method) in hooks {
        app.getattr(module)?.call_method0(method)?;
    }
    Ok(())
}

#[pyfunction]
fn service_database(app: &Obj<'_>, db: &Obj<'_>) -> PyResult<()> {
    app.getattr("db")?.call_method1("migrate", (db,))?;
    // После возврата с прежней версии восстанавливаем настройки общих ресурсов,
    // запреты защищённых диалогов, группы зеркал и зашифрованные снимки владельцев.
    run(
        app,
        &[
            ("access", "forward"),
            ("cleaner_route", "forward"),
            ("trash", "forward"),
            ("protected_policy", "protect_dialogs"),
            ("mirror_groups", "adopt"),
            ("chat_shares", "seal"),
            ("chat_shares", "disown"),
        ],
    )?;
    app.getattr("sections")?
        .call_method1("adopt", ("translate", "chat"))?;
    run(
        app,
        &[
            ("sections", "drop_cleaner_strays"),
            ("roles", "seed_defaults"),
            ("skills", "seed_defaults"),
        ],
    )?;
    app.getattr("search")?.call_method1("compose_once", (db,))?;
    Ok(())
}

/// Сначала отмечаем остановку наблюдателей, затем заполняем список.
/// Если запуск прерван, AsyncExitStack всё равно отменит уже созданные задачи.
#[pyfunction]
fn service_open(app: Value, cleanup: Value) -> Task {
    Task::new(move |io| async move {
        let start = Python::attach(|py| -> PyResult<bool> {
            let app = app.bind(py);
            let cleanup = cleanup.bind(py);
            let state = app.getattr("state")?;
            let cfg = app.getattr("config")?.call_method0("load")?;
            state.setattr("CFG", &cfg)?;
            let conn = app
                .getattr("db")?
                .call_method1("connect", (cfg.getattr("db_path")?,))?;
            state.setattr("DB", &conn)?;
            cleanup.call_method1("callback", (conn.getattr("close")?,))?;
            app.call_method0("prepare_database")?;
            if app
                .getattr("os")?
                .getattr("environ")?
                .call_method1("get", ("STUDIO_REHEARSAL_CHILD",))?
                .eq("1")?
            {
                return Ok(false);
            }
            service_recover(app, cleanup)?;
            let tasks = PyList::empty(py);
            let cancel = service_cancel(tasks.clone().into_any().unbind());
            cleanup.call_method1(
                "push_async_callback",
                (py.import("studio_native")?.getattr("execute")?, cancel),
            )?;
            service_watchers(app, &tasks)?;
            Ok(true)
        })?;
        if start {
            let broker = io
                .wait(|py| {
                    app.bind(py)
                        .getattr("media_workbench")?
                        .call_method0("start_broker")
                })
                .await?;
            Python::attach(|py| -> PyResult<()> {
                if !broker.is_none(py) {
                    cleanup.call_method1(
                        py,
                        "push_async_callback",
                        (broker.getattr(py, "close")?,),
                    )?;
                }
                Ok(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
pub(super) fn service_cancel(tasks: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let batch = py
                .import("builtins")?
                .call_method1("tuple", (tasks,))?
                .cast_into::<PyTuple>()?;
            for task in batch.iter() {
                task.call_method0("cancel")?;
            }
            py.import("asyncio")?.call_method(
                "gather",
                batch,
                Some(&obj!(py,"return_exceptions"=>true)),
            )
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn service_recover(app: &Obj<'_>, cleanup: &Obj<'_>) -> PyResult<()> {
    run(
        app,
        &[("chat_exports", "clean_tmp"), ("audio", "clean_tmp")],
    )?;
    for module in [
        "images",
        "chat",
        "transcripts",
        "ocr",
        "translate",
        "speeches",
        "videos",
    ] {
        app.getattr(module)?.call_method0("recover")?;
    }
    // Клиенты закрываются в обратном порядке после остановки фоновых операций.
    let state = app.getattr("state")?;
    let http = state.call_method0("make_http")?;
    state.setattr("HTTP", &http)?;
    cleanup.call_method1("push_async_callback", (http.getattr("aclose")?,))?;
    let routed = state.call_method0("make_cleaner_http")?;
    state.setattr("CLEANER_HTTP", &routed)?;
    if !routed.is(&http) {
        cleanup.call_method1("push_async_callback", (routed.getattr("aclose")?,))?;
    }
    let cleaner = app.getattr("cleaner")?;
    for key in ["TICKETS", "LOCKS"] {
        cleanup.call_method1("callback", (cleaner.getattr(key)?.getattr("clear")?,))?;
    }
    let life = app.getattr("lifecycle")?;
    cleanup.call_method1(
        "push_async_callback",
        (life.getattr("run")?, life.getattr("SHUTDOWN")?),
    )?;
    run(
        app,
        &[
            ("images", "resume"),
            ("transcripts", "resume"),
            ("speeches", "resume"),
            ("ocr", "resume_queued"),
            ("translate", "resume_queued"),
            ("knowledge", "resume"),
            ("chat_project_files", "index_project_files"),
        ],
    )
}

/// Получатель регистрирует отмену до запуска первого наблюдателя, чтобы
/// сбой создания одного из них не оставлял уже запущенные задачи.
#[pyfunction]
fn service_watchers(app: &Obj<'_>, tasks: &Bound<'_, PyList>) -> PyResult<()> {
    if !app.getattr("state")?.getattr("WATCHER")?.is_truthy()? {
        return Ok(());
    }
    let schedule = app.getattr("asyncio")?.getattr("create_task")?;
    for (module, method, coroutine) in [
        ("videos", "start_watcher", false),
        ("chat", "start_sweeper", false),
        ("media", "start_purger", false),
        ("transcripts", "start_backfill", false),
        ("cleaner", "sweep", true),
        ("mcp_sections", "watch_history", true),
        ("admin", "start_check_watch", false),
        ("trash", "start_purger", false),
        ("bridge", "start_reminders", false),
        ("chat_pending", "start_reminders", false),
        ("ldap_auth", "watch", true),
        ("work_news", "watch", true),
    ] {
        let job = app.getattr(module)?.call_method0(method)?;
        tasks.append(if coroutine {
            schedule.call1((job,))?
        } else {
            job
        })?;
    }
    Ok(())
}

// Список служб и порядок выполнения заданы выше. При остановке процесса сбой одного
// обработчика не должен помешать закрытию следующих ресурсов.
#[pyfunction]
fn service_hooks(hooks: Vec<String>, args: Py<PyTuple>, shutdown: bool) -> Task {
    Task::new(move |io| async move {
        for hook in hooks {
            let pending = Python::attach(|py| -> PyResult<_> {
                let (module, method) = hook
                    .split_once('.')
                    .ok_or_else(|| PyValueError::new_err("service hook"))?;
                let result = py
                    .import(module)?
                    .getattr(method)?
                    .call(args.bind(py), None)?;
                Ok(py
                    .import("asyncio")?
                    .call_method1("iscoroutine", (&result,))?
                    .is_truthy()?
                    .then(|| result.unbind()))
            });
            let result = match pending {
                Ok(Some(coro)) => io.wait(|py| Ok(coro.into_bound(py))).await.map(drop),
                Ok(None) => Ok(()),
                Err(e) => Err(e),
            };
            if let Err(e) = result {
                Python::attach(|py| {
                    if !shutdown || !e.is_instance_of::<PyException>(py) {
                        return Err(e);
                    }
                    py.import("logging")?
                        .call_method1("getLogger", ("studio",))?
                        .call_method1(
                            "warning",
                            ("остановка %s: %s", hook, e.get_type(py).name()?),
                        )?;
                    Ok(())
                })?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn service_disconnect(uid: i64, disabled: bool) -> Task {
    Task::new(move |io| async move {
        if disabled {
            io.wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("media_workbench")?.getattr("stop_user")?, uid),
                )
            })
            .await?;
        }
        io.wait(|py| {
            py.import("bridge")?.call_method(
                "drop_user",
                (uid,),
                Some(&obj!(py,"disabled"=>disabled)),
            )
        })
        .await?;
        io.wait(|py| {
            py.import("owui")?
                .call_method("drop_user", (uid,), Some(&obj!(py,"revoke"=>!disabled)))
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn service_close_clients(active: Py<PyDict>, retired: Value) -> Task {
    Task::new(move |io| async move {
        while !Python::attach(|py| active.bind(py).is_empty()) {
            io.wait(|py| {
                active
                    .bind(py)
                    .call_method0("popitem")?
                    .get_item(1)?
                    .call_method0("aclose")
            })
            .await?;
        }
        let tasks = Python::attach(|py| {
            retired
                .bind(py)
                .try_iter()?
                .map(|t| t.map(Bound::unbind))
                .collect::<PyResult<Vec<_>>>()
        })?;
        for task in tasks {
            let result = io
                .wait(|py| {
                    task.bind(py).call_method0("cancel")?;
                    Ok(task.into_bound(py))
                })
                .await;
            if let Err(e) = result {
                Python::attach(|py| {
                    if e.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?) {
                        Ok(())
                    } else {
                        Err(e)
                    }
                })?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(service_hooks, m)?)?;
    m.add_function(wrap_pyfunction!(service_disconnect, m)?)?;
    m.add_function(wrap_pyfunction!(service_close_clients, m)?)?;
    m.add_function(wrap_pyfunction!(service_registry, m)?)?;
    m.add_function(wrap_pyfunction!(service_database, m)?)?;
    m.add_function(wrap_pyfunction!(service_recover, m)?)?;
    m.add_function(wrap_pyfunction!(service_open, m)?)?;
    m.add_function(wrap_pyfunction!(service_cancel, m)?)?;
    m.add_function(wrap_pyfunction!(service_watchers, m)?)?;
    Ok(())
}
