//! Привязка, отзыв и перенос устройств. Ключи устройств и пропуски установки
//! применяются только к запросу, для которого они выпущены.
use crate::{
    bridge_access::{bridge_device, bridge_event_history},
    bridge_connections::{
        bridge_replacement_losses, bridge_revoke_device, bridge_validate_install,
    },
    bridge_enrollment::{enrollment_commit, enrollment_replaced},
    project_records::agent_replace_device,
    sqlite::{Obj, write},
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

#[pyclass(frozen)]
struct WorkspaceDevices {
    http: Py<PyAny>,
    refuse: Py<PyAny>,
    log: Py<PyAny>,
    foreign: String,
}

impl WorkspaceDevices {
    fn reject<T>(&self, py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
        let detail = obj!(py, "code"=>code,"message"=>message);
        Err(PyErr::from_value(
            self.http.bind(py).call1((status, detail))?,
        ))
    }

    fn header<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
        request
            .getattr("headers")?
            .call_method1("get", ("authorization", ""))
    }

    fn pair<'py>(
        &self,
        db: &Obj<'py>,
        uid: i64,
        aid: i64,
        new_id: &Obj<'py>,
        replace: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        match agent_replace_device(db, uid, aid, new_id, replace) {
            Err(e) if e.is_instance_of::<PyValueError>(db.py()) => {
                let args = e.value(db.py()).getattr("args")?;
                let (status, code, message): (u16, String, String) = args.extract()?;
                self.reject(db.py(), status, &code, &message)
            }
            result => result,
        }
    }

    fn local(&self, request: &Obj<'_>, auth: &Obj<'_>) -> PyResult<()> {
        if auth
            .call_method1("foreign_origin", (request,))?
            .is_truthy()?
        {
            return self.reject(request.py(), 403, "origin", &self.foreign);
        }
        Ok(())
    }

    fn installer(&self, package: &Obj<'_>) -> PyResult<()> {
        if !package.call_method0("is_file")?.is_truthy()? {
            return self.reject(
                package.py(),
                404,
                "no_agent",
                "установщика моста нет на сервере — его кладёт выкладка студии",
            );
        }
        Ok(())
    }
}

#[pymethods]
impl WorkspaceDevices {
    #[new]
    fn new(http: Py<PyAny>, refuse: Py<PyAny>, log: Py<PyAny>, foreign: String) -> Self {
        Self {
            http,
            refuse,
            log,
            foreign,
        }
    }

    fn origin<'py>(&self, request: &Obj<'py>, auth: &Obj<'py>, remove: bool) -> PyResult<Obj<'py>> {
        let ip = auth.call_method1("client_ip", (request,))?;
        if auth
            .call_method1("foreign_origin", (request,))?
            .is_truthy()?
        {
            let action = if remove {
                "отвязка"
            } else {
                "привязка"
            };
            return Err(PyErr::from_value(
                self.refuse
                    .bind(request.py())
                    .call1((ip, 403, "origin", &self.foreign, action))?,
            ));
        }
        Ok(ip)
    }

    fn verified<'py>(
        &self,
        request: &Obj<'py>,
        auth: &Obj<'py>,
        device: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = request.py();
        let ip = self.origin(request, auth, false)?;
        let row = device.call1((request,))?;
        if row.is_none() {
            return Err(PyErr::from_value(self.refuse.bind(py).call1((
                ip,
                401,
                "key",
                "ключ компьютера не принят",
                "проверка ключа",
            ))?));
        }
        Ok(obj!(py, "agent_id"=>row.get_item("id")?))
    }

    fn enroll<'py>(
        &self,
        db: &Obj<'py>,
        uid: &Obj<'py>,
        ip: &Obj<'py>,
        device: &Obj<'py>,
        fields: Triple<'py>,
        services: Four<'py>,
    ) -> PyResult<(Dict<'py>, u16)> {
        let py = db.py();
        let result =
            enrollment_commit(db, uid, ip, device, fields, services, self.refuse.bind(py))?;
        let aid = result.as_any().get_item("agent_id")?;
        let log = self.log.bind(py);
        if device.is_none() {
            log.call_method1("info", ("пользователь %d: компьютер %d привязан", uid, aid))?;
            Ok((result, 201))
        } else {
            log.call_method1("info", ("компьютер %d: ключ заменён", aid))?;
            Ok((result, 200))
        }
    }

    fn unenroll<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        auth: &Obj<'py>,
        digest: &Obj<'py>,
        record: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = db.py();
        let ip = self.origin(request, auth, true)?;
        let Some(row) = bridge_device(db, Self::header(request)?.extract()?, "remove", digest)?
            .filter(|v| !v.is_none())
        else {
            return Err(PyErr::from_value(self.refuse.bind(py).call1((
                ip,
                401,
                "key",
                "ключ компьютера не принят",
                "отвязка",
            ))?));
        };
        let aid = row.get_item("id")?;
        record.call(
            (
                row.get_item("user_id")?,
                &aid,
                row.get_item("name")?,
                "revoke",
            ),
            Some(&obj!(py,"device"=>"мост","ip"=>ip)),
        )?;
        self.log
            .bind(py)
            .call_method1("info", ("компьютер %d: отвязан мостом", &aid))?;
        Ok(aid)
    }

    fn download<'py>(
        &self,
        request: &Obj<'py>,
        packages: Triple<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let platform = request
            .getattr("query_params")?
            .call_method1("get", ("platform", "windows"))?;
        let package = match platform.extract::<&str>()? {
            "android" => return Ok(None),
            "windows" => packages.0,
            "macos" => packages.1,
            "linux" => packages.2,
            _ => return self.reject(request.py(), 400, "invalid", "неизвестная платформа"),
        };
        self.installer(&package)?;
        Ok(Some(package))
    }

    fn linux_installer<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        lifetime: (f64, f64),
        checks: Four<'py>,
        auth: &Obj<'py>,
        package: &Obj<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        let (decrypt, email, locked, invalid) = checks;
        if let Err(e) = bridge_validate_install(
            db,
            Self::header(request)?.extract()?,
            lifetime.0,
            lifetime.1,
            &decrypt,
            &email,
            &locked,
        ) {
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance(py, &invalid)
            {
                let detail = obj!(py,"code"=>"install_ticket","message"=>"получите новую команду установки в Студии");
                let headers = obj!(py,"Cache-Control"=>"no-store");
                return Err(PyErr::from_value(
                    self.http
                        .bind(py)
                        .call((401, detail), Some(&obj!(py,"headers"=>headers)))?,
                ));
            }
            return Err(e);
        }
        self.local(request, auth)?;
        self.installer(package)
    }

    fn update<'py>(
        &self,
        request: &Obj<'py>,
        device: &Obj<'py>,
        auth: &Obj<'py>,
        packages: Triple<'py>,
    ) -> PyResult<Option<(Obj<'py>, &'static str)>> {
        let py = request.py();
        let row = device.call1((request,))?;
        if row.is_none() {
            return self.reject(py, 401, "key", "ключ компьютера не принят");
        }
        self.local(request, auth)?;
        let platform = request
            .getattr("query_params")?
            .call_method1("get", ("platform", "zip"))?;
        let (package, mime) = match platform.extract::<&str>()? {
            "android" => {
                if !row.get_item("platform")?.eq("android")? {
                    return self.reject(py, 403, "platform", "Требуется ключ телефона");
                }
                return Ok(None);
            }
            "zip" => (packages.0, "application/zip"),
            "macos" => (packages.1, "application/octet-stream"),
            "antigravity" => (packages.2, "application/octet-stream"),
            _ => return self.reject(py, 422, "platform", "неизвестный формат обновления"),
        };
        if !package.call_method0("is_file")?.is_truthy()? {
            return self.reject(py, 404, "no_agent", "архива моста нет на сервере");
        }
        Ok(Some((package, mime)))
    }

    fn history<'py>(
        &self,
        db: &Obj<'py>,
        uid: &Obj<'py>,
        before: &Obj<'py>,
        kinds: &Obj<'py>,
        maximum: usize,
        page: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        match bridge_event_history(db, uid, before, kinds, maximum, page) {
            Err(e) if e.is_instance_of::<PyValueError>(db.py()) => {
                self.reject(db.py(), 422, "kinds", "неверный список видов событий")
            }
            result => result,
        }
    }

    fn revoke<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        aid: &Obj<'py>,
        bridge: &Obj<'py>,
        ip: &Obj<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
        let row = bridge_revoke_device(db, &uid, aid)?;
        if row.is_none() {
            return self.reject(py, 404, "not_found", "нет такого компьютера");
        }
        let details = obj!(py,"device"=>bridge.call_method1("device",(request,))?,"ip"=>ip.call1((request,))?);
        bridge.call_method(
            "record",
            (&uid, aid, row.get_item("name")?, "revoke"),
            Some(&details),
        )?;
        self.log
            .bind(py)
            .call_method1("info", ("пользователь %d: компьютер %d отозван", uid, aid))?;
        Ok(())
    }

    fn before_replace<'py>(
        &self,
        db: &Obj<'py>,
        uid: i64,
        aid: i64,
        new_id: &Obj<'py>,
        clock: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        self.pair(db, uid, aid, new_id, false)?;
        if clock.is_none() {
            return Ok(None);
        }
        bridge_replacement_losses(db, new_id.extract()?, clock.call0()?.extract()?).map(Some)
    }

    fn replace<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        uid: &Obj<'py>,
        aid: &Obj<'py>,
        new_id: &Obj<'py>,
        services: Triple<'py>,
    ) -> PyResult<Obj<'py>> {
        // Пока ожидали подтверждения пароля, устройство могло быть отозвано.
        let rows = write(db, true, || {
            self.pair(db, uid.extract()?, aid.extract()?, new_id, true)
        })?;
        let old = rows.get_item(0)?;
        let new = rows.get_item(1)?;
        enrollment_replaced(request, uid, aid, &old, &new, services)?;
        let replacement = new.get_item("id")?;
        self.log.bind(db.py()).call_method1(
            "info",
            (
                "пользователь %d: компьютер %d заменён компьютером %d",
                uid,
                aid,
                &replacement,
            ),
        )?;
        Ok(replacement)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkspaceDevices>()
}
