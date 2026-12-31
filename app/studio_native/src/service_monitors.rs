//! Опрос хранилища и каталога, уведомления и очистка по расписанию.
//! Интервалы и текущее время поступают из часов службы.
use crate::{
    admin_reports::{admin_dashboard, admin_probe_result},
    admin_view::admin_storage,
    async_task::{Task, Value},
    directory_identity::ldap_removed,
    sqlite::Obj,
};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

#[pyfunction]
fn admin_read_storage() -> Task {
    Task::new(move |io| async move {
        let (report, probe) = Python::attach(|py| -> PyResult<_> {
            let admin = py.import("admin")?;
            let state = admin.getattr("state")?;
            let mut probe = admin.getattr("PROBE")?;
            // Только одна проба для всей службы, даже после истечения таймаута.
            if probe.is_none() || probe.call_method0("done")?.is_truthy()? {
                probe = admin.call_method1(
                    "_start_probe",
                    (state.getattr("CFG")?.getattr("media_dir")?,),
                )?;
                admin.setattr("PROBE", &probe)?;
            }
            let media = admin.getattr("media")?;
            let manage = admin.getattr("manage")?;
            let waiting = media.call_method0("waiting")?;
            let copy = manage.call_method1("last_copy", (db(py)?,))?;
            let report = admin_storage(
                &waiting,
                &media.call_method0("orphans")?,
                &manage.call_method1("last_check", (db(py)?,))?,
                &copy,
                admin.getattr("COPY_STALE_SEC")?.extract()?,
                &admin.getattr("clock")?.call_method0("NOW")?,
            )?;
            let wrapped = py
                .import("asyncio")?
                .call_method1("wrap_future", (probe,))?;
            Ok((report.unbind(), wrapped.unbind()))
        })?;
        let waited = io
            .wait(|py| {
                let params = obj!(py,"timeout"=>py.import("admin")?.getattr("PROBE_SEC")?);
                py.import("asyncio")?.call_method(
                    "wait",
                    (PySet::new(py, [&probe])?,),
                    Some(&params),
                )
            })
            .await?;
        Python::attach(|py| {
            let admin = py.import("admin")?;
            let done = waited.bind(py).get_item(0)?.is_truthy()?;
            let live = admin_probe_result(
                probe.bind(py),
                done,
                &admin.getattr("PROBE_SEC")?,
                &admin.getattr("clock")?.getattr("NOW")?,
                &admin.getattr("log")?,
            )?;
            report.bind(py).update(live.as_mapping())?;
            Ok(report.into_any())
        })
    })
}

#[pyfunction]
fn admin_service_status() -> Task {
    Task::new(move |io| async move {
        let now = Python::attach(|py| py.import("clock")?.call_method0("NOW")?.extract::<f64>())?;
        let storage = io
            .wait(|py| py.import("admin")?.call_method0("get_storage"))
            .await?;
        let worker = io
            .wait(|py| py.import("media_workbench")?.call_method0("capabilities"))
            .await?;
        Python::attach(|py| {
            let cli = py.import("studio_cli_api")?;
            let report = admin_dashboard(
                &db(py)?,
                now,
                storage.bind(py),
                worker.bind(py),
                (cli.getattr("buffered")?, cli.getattr("refusals")?),
                &py.import("manage")?.getattr("last_rehearsal")?,
            )?;
            Ok(report.into_any().unbind())
        })
    })
}

#[pyfunction]
fn admin_start_check<'py>(admin: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = admin.py();
    let m = py.import("admin")?;
    let current = m.getattr("CHECK")?;
    if !current.is_none() && !current.call_method0("done")?.is_truthy()? {
        let detail = obj!(py,"code"=>"running","message"=>"проверка копии уже идёт");
        return Err(PyErr::from_value(
            m.call_method1("HTTPException", (409, detail))?,
        ));
    }
    let schedule = py
        .import("asyncio")?
        .call_method0("get_running_loop")?
        .getattr("call_soon_threadsafe")?;
    let task = m.call_method1(
        "_daemon",
        ("studio-backup-check", m.getattr("_check_backup")?),
    )?;
    m.setattr("CHECK", &task)?;
    let complete = py
        .import("functools")?
        .call_method1("partial", (schedule, m.getattr("_record_panel_check")?))?;
    task.call_method1("add_done_callback", (complete,))?;
    m.getattr("log")?.call_method1(
        "info",
        (
            "администратор %d: проверка копии базы",
            admin.getattr("id")?,
        ),
    )?;
    Ok(obj!(py,"state"=>"running"))
}

#[pyfunction]
fn directory_query(action: Value, args: Py<PyTuple>) -> Task {
    Task::new(move |io| async move {
        let config = Python::attach(|py| {
            py.import("ldap_auth")?
                .call_method0("settings")
                .map(Bound::unbind)
        })?;
        let result = io
            .wait(|py| {
                let mut params = vec![action, config.clone_ref(py)];
                params.extend(args.bind(py).iter().map(Bound::unbind));
                py.import("asyncio")?
                    .call_method1("to_thread", PyTuple::new(py, params)?)
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("ldap_auth")?;
            // Результат старого каталога после смены настроек применять нельзя.
            if config.bind(py).ne(m.call_method0("settings")?)? {
                return Err(PyErr::from_value(m.call_method0("Unavailable")?));
            }
            Ok(result)
        })
    })
}

#[pyfunction]
fn directory_sync_access() -> Task {
    Task::new(move |io| async move {
        let rows = Python::attach(|py| {
            py.import("ldap_auth")?
                .call_method0("linked_active")
                .map(Bound::unbind)
        })?;
        if Python::attach(|py| rows.bind(py).is_truthy())? {
            let allowed = io
                .wait(|py| {
                    let m = py.import("ldap_auth")?;
                    let ids = PyList::empty(py);
                    for row in rows.bind(py).try_iter()? {
                        ids.append(row?.get_item("ldap_guid")?)?;
                    }
                    m.call_method1("query", (m.getattr("eligible")?, ids))
                })
                .await?;
            let revoked = Python::attach(|py| -> PyResult<_> {
                let revoked = ldap_removed(rows.bind(py), allowed.bind(py))?;
                Ok((!revoked.is_empty()).then(|| revoked.unbind()))
            })?;
            if let Some(revoked) = revoked {
                io.wait(|py| {
                    py.import("ldap_auth")?
                        .call_method1("_apply_revocation", (revoked,))
                })
                .await?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

enum Watcher {
    Backup,
    Directory,
    Trash,
    Bridge,
}
impl Watcher {
    fn source(&self) -> (&'static str, &'static str) {
        match self {
            Self::Backup => ("admin", "CHECK_WATCH_SEC"),
            Self::Directory => ("ldap_auth", "CHECK_SEC"),
            Self::Trash => ("trash", "CHECK_SEC"),
            Self::Bridge => ("bridge", "REMIND_TICK_SEC"),
        }
    }

    fn step(&self, py: Python<'_>) -> PyResult<Option<Value>> {
        let m = py.import(self.source().0)?;
        match self {
            Self::Backup => {
                m.call_method0("notify_failed_check")?;
                m.call_method0("notify_stale_copy")?;
            }
            Self::Bridge => {
                m.call_method0("remind")?;
            }
            Self::Directory if m.call_method0("configured")?.is_truthy()? => {
                return Ok(Some(m.call_method0("sync_access")?.unbind()));
            }
            Self::Trash if m.call_method0("purge_due_now")?.is_truthy()? => {
                return Ok(Some(m.call_method0("purge_expired")?.unbind()));
            }
            _ => {}
        }
        Ok(None)
    }

    fn failed(&self, py: Python<'_>, e: PyErr) -> PyResult<()> {
        if !e.is_instance_of::<PyException>(py) {
            return Err(e);
        }
        let m = py.import(self.source().0)?;
        let log = m.getattr("log")?;
        let message = match self {
            Self::Backup => "backup-check: сбой наблюдения (%s)",
            Self::Bridge => "напоминания: сбой (%s)",
            Self::Trash => "корзина: сбой уборки (%s)",
            Self::Directory if e.is_instance(py, &m.getattr("Unavailable")?) => {
                log.call_method1("warning", ("LDAP: проверка доступа временно недоступна",))?;
                return Ok(());
            }
            Self::Directory if e.is_instance(py, &py.import("sqlite3")?.getattr("Error")?) => {
                "LDAP: не удалось сохранить результат проверки — %s"
            }
            Self::Directory => return Err(e),
        };
        log.call_method1("warning", (message, e.get_type(py).name()?))?;
        Ok(())
    }

    fn run(self) -> Task {
        Task::new(move |io| async move {
            let mut wait = matches!(self, Self::Bridge);
            let (module, interval) = self.source();
            loop {
                if wait {
                    io.wait(|py| {
                        let m = py.import(module)?;
                        m.getattr("clock")?
                            .call_method1("SLEEP", (m.getattr(interval)?,))
                    })
                    .await?;
                }
                wait = true;
                let result = match Python::attach(|py| self.step(py)) {
                    Ok(Some(action)) => io.wait(|py| Ok(action.into_bound(py))).await.map(drop),
                    Ok(None) => Ok(()),
                    Err(e) => Err(e),
                };
                if let Err(e) = result {
                    Python::attach(|py| self.failed(py, e))?;
                }
            }
        })
    }
}

#[pyfunction]
fn admin_watch_backups() -> Task {
    Watcher::Backup.run()
}
#[pyfunction]
fn directory_watch() -> Task {
    Watcher::Directory.run()
}
#[pyfunction]
fn recycle_watch() -> Task {
    Watcher::Trash.run()
}
#[pyfunction]
fn bridge_watch_reminders() -> Task {
    Watcher::Bridge.run()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(admin_read_storage, m)?)?;
    m.add_function(wrap_pyfunction!(admin_service_status, m)?)?;
    m.add_function(wrap_pyfunction!(admin_start_check, m)?)?;
    m.add_function(wrap_pyfunction!(directory_query, m)?)?;
    m.add_function(wrap_pyfunction!(directory_sync_access, m)?)?;
    m.add_function(wrap_pyfunction!(admin_watch_backups, m)?)?;
    m.add_function(wrap_pyfunction!(directory_watch, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_watch, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_watch_reminders, m)?)?;
    Ok(())
}
