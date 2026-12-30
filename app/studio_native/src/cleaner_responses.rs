//! Проверки перед обращением к шлюзу Cleaner и публикация результатов.
use super::{
    Dict, Obj, Triple, apply_settings, cleaner_address, cleaner_created_context, cleaner_self_check,
};
use crate::{
    cleaner_delivery::cleaner_ready,
    cleaner_records::cleaner_configuration,
    cleaner_store::{cleaner_commit_route, cleaner_read_settings},
    connection_rules::{cleaner_public, connection_secret},
    dialogs::cleaner_view,
    sqlite::write_nested,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

#[pyclass(frozen)]
struct CleanerResponses {
    error: Py<PyAny>,
    log: Py<PyAny>,
    upstream: Py<PyAny>,
}

impl CleanerResponses {
    fn reject<T>(&self, py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
        let detail = obj!(py, "code" => code, "message" => message);
        Err(PyErr::from_value(
            self.error.bind(py).call1((status, detail))?,
        ))
    }

    fn checked<T>(&self, py: Python<'_>, result: PyResult<T>) -> PyResult<T> {
        match result {
            Err(exc) if exc.is_instance_of::<PyValueError>(py) => {
                let (code, message): (String, String) = exc.value(py).getattr("args")?.extract()?;
                self.reject(py, 502, &code, &message)
            }
            other => other,
        }
    }
}

#[pymethods]
impl CleanerResponses {
    #[new]
    fn new(error: Py<PyAny>, log: Py<PyAny>, upstream: Py<PyAny>) -> Self {
        Self {
            error,
            log,
            upstream,
        }
    }

    fn config<'py>(&self, config: &Obj<'py>, unset: Option<&str>) -> PyResult<Obj<'py>> {
        if unset.is_none() && config.get_item("reenter")?.is_truthy()? {
            return self.reject(
                config.py(),
                503,
                "cleaner_reenter",
                "Ключ сервера сменился: введите настройки Cleaner заново",
            );
        }
        if !cleaner_ready(config)? {
            return self.reject(
                config.py(),
                503,
                "cleaner_unset",
                unset.unwrap_or("Cleaner не настроен: нужны адрес и служебный ключ"),
            );
        }
        Ok(config.clone())
    }

    fn settings<'py>(
        &self,
        db: &Obj<'py>,
        keys: (Obj<'py>, Obj<'py>),
        decrypt: &Obj<'py>,
        invalid: &Obj<'py>,
        warned: &Bound<'py, PyList>,
    ) -> PyResult<Dict<'py>> {
        let row = if db.is_none() {
            db.clone()
        } else {
            cleaner_configuration(db, &keys.1, &keys.0)?
        };
        let config = cleaner_read_settings(&row, decrypt, invalid)?;
        if config.as_any().get_item("reenter")?.is_truthy()? && warned.is_empty() {
            warned.append(true)?;
            self.log.bind(db.py()).call_method1(
                "warning",
                ("cleaner settings: not decryptable with the current data key",),
            )?;
        }
        Ok(config)
    }

    fn save_settings<'py>(
        &self,
        db: &Obj<'py>,
        body: &Obj<'py>,
        keys: (String, String),
        read: &Obj<'py>,
        encrypt: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let previous = read.call0()?;
        let address =
            match cleaner_address(body.getattr("base_url")?.extract()?, self.upstream.bind(py)) {
                Ok(value) => PyString::new(py, &value).into_any(),
                Err(exc) if exc.is_instance_of::<PyValueError>(py) => {
                    let (code, message): (String, String) =
                        exc.value(py).getattr("args")?.extract()?;
                    return self.reject(py, 422, &code, &message);
                }
                Err(exc) => return Err(exc),
            };
        let key = body.getattr("key")?;
        let submitted = if key.is_truthy()? && key.call_method0("strip")?.is_truthy()? {
            let Some(token) = connection_secret(key.extract()?) else {
                return self.reject(
                    py,
                    422,
                    "key",
                    "служебный ключ — 1–512 печатных знаков ASCII",
                );
            };
            PyString::new(py, token).into_any()
        } else {
            py.None().into_bound(py)
        };
        let changes = apply_settings(db, body, &previous, keys, address, submitted, encrypt);
        let (moved, changed, enforce, web) = match changes {
            Ok(values) => values,
            Err(exc) if exc.is_instance_of::<PyValueError>(py) => {
                return self.reject(py, 422, "cleaner", &exc.value(py).str()?.to_string());
            }
            Err(exc) => return Err(exc),
        };
        let edit = |value| {
            if value {
                "изменён"
            } else {
                "прежний"
            }
        };
        let switch = |value| {
            if value {
                "включён"
            } else {
                "выключен"
            }
        };
        self.log.bind(py).call_method1("info", (
            "cleaner: настройки сохранены: адрес %s, ключ %s, принудительный режим %s, веб только через Cleaner %s",
            edit(moved), edit(changed), switch(enforce), switch(web),
        ))?;
        cleaner_public(read.call0()?.cast()?)
    }

    fn check<'py>(
        &self,
        response: &Obj<'py>,
        refusal: &Obj<'py>,
        role: String,
    ) -> PyResult<Dict<'py>> {
        let py = response.py();
        let result = cleaner_self_check(response, self.upstream.bind(py), refusal, role);
        if result
            .as_ref()
            .is_err_and(|e| e.is_instance_of::<PyValueError>(py))
        {
            let status = response.getattr("status_code")?.extract::<u16>()?;
            if !matches!(status, 401 | 403) {
                self.log
                    .bind(py)
                    .call_method1("warning", ("cleaner check: code %d", status))?;
            }
        }
        self.checked(py, result)
    }

    fn created<'py>(
        &self,
        response: &Obj<'py>,
        words: &Obj<'py>,
        messages: (String, String, String),
    ) -> PyResult<Obj<'py>> {
        let py = response.py();
        if !response.getattr("is_success")?.is_truthy()? {
            self.log.bind(py).call_method1(
                "info",
                (
                    "cleaner: контекст не создан — код %d",
                    response.getattr("status_code")?,
                ),
            )?;
        }
        let body = self.upstream.bind(py).getattr("json_body")?;
        self.checked(
            py,
            cleaner_created_context(response, &body, words, messages),
        )
    }

    fn models<'py>(
        &self,
        response: &Obj<'py>,
        conn: &Obj<'py>,
        failure: &Obj<'py>,
        items: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = response.py();
        if !response.getattr("is_success")?.is_truthy()? {
            self.log.bind(py).call_method1(
                "info",
                (
                    "cleaner models: connection %d code %d",
                    conn.getattr("id")?,
                    response.getattr("status_code")?,
                ),
            )?;
            let message = failure.call1((response, conn))?;
            return self.reject(py, 502, "upstream", message.extract()?);
        }
        let body = self
            .upstream
            .bind(py)
            .call_method1("json_body", (response,))?;
        items.call1((body.call_method1("get", ("data",))?,))
    }

    fn journal<'py>(
        &self,
        response: &Obj<'py>,
        redact: bool,
        words: &Obj<'py>,
        gone: &str,
    ) -> PyResult<Dict<'py>> {
        let py = response.py();
        let status = response.getattr("status_code")?;
        if status.eq(404)? {
            return self.reject(py, 410, "journal_gone", gone);
        }
        if !response.getattr("is_success")?.is_truthy()? {
            self.log
                .bind(py)
                .call_method1("info", ("cleaner sent: code %d", status))?;
            return self.reject(py, 502, "cleaner", words.call1((response,))?.extract()?);
        }
        let body = self
            .upstream
            .bind(py)
            .call_method1("json_body", (response,))?;
        cleaner_view(body.cast()?, redact)
    }

    fn store<'py>(
        &self,
        db: &Obj<'py>,
        key: Triple<'py>,
        owner: &Obj<'py>,
        record: Triple<'py>,
        configs: (Obj<'py>, Obj<'py>),
        hooks: (Obj<'py>, Obj<'py>, String),
    ) -> PyResult<Obj<'py>> {
        let (config, fresh) = configs;
        let (check, encrypt, changed) = hooks;
        let (resource, item, _) = &key;
        let remote = record.1.clone();
        let saved = write_nested(db, || {
            cleaner_commit_route(
                db,
                key.clone(),
                owner,
                record,
                &config,
                &fresh,
                (check, encrypt),
            )
        })?;
        // A stale request still queued deletion of the new remote context. Commit that
        // write before reporting the conflict.
        if !saved {
            return self.reject(db.py(), 409, "changed", &changed);
        }
        let short = item.get_item(pyo3::types::PySlice::new(db.py(), 0, 8, 1))?;
        self.log.bind(db.py()).call_method1(
            "info",
            ("cleaner: контекст для %s %s создан", resource, short),
        )?;
        Ok(remote)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CleanerResponses>()
}
