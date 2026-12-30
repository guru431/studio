//! Ручная очистка. Проверяем владельца и снимок доступа до запроса и после ожидания сети.
use super::{Dict, Obj, Pair, cleaner_manual_active, cleaner_manual_context};
use crate::{
    cleaner_data::cleaner_manual_view, cleaner_store::cleaner_manual_activate,
    cleaner_tickets::cleaner_manual_owner, sqlite::write_nested,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn present(row: &Obj<'_>, error: &Obj<'_>) -> PyResult<()> {
    if row.is_none() {
        let detail = obj!(row.py(), "code" => "missing", "message" => "Диалог не найден");
        return Err(PyErr::from_value(error.call1((404, detail))?));
    }
    Ok(())
}

fn unchanged(db: &Obj<'_>, uid: &Obj<'_>, active: &Obj<'_>, refused: &Obj<'_>) -> PyResult<()> {
    if active.ne(cleaner_manual_active(db, uid)?)? {
        return Err(PyErr::from_value(
            refused.call1(("Подключение изменилось: проверьте запрос ещё раз",))?,
        ));
    }
    Ok(())
}

/// A saved chat always uses its original endpoint and credentials. Only the unified
/// view may request a chat without a local reference using the current account.
#[pyclass(frozen)]
pub(crate) struct CleanerManualRequest {
    #[pyo3(get)]
    pub(crate) uid: Py<PyAny>,
    #[pyo3(get)]
    pub(crate) address: String,
    #[pyo3(get)]
    pub(crate) token: Py<PyAny>,
    #[pyo3(get)]
    pub(crate) path: String,
    remote: Option<String>,
    local: Option<String>,
    active: Option<Py<PyAny>>,
}

#[pymethods]
impl CleanerManualRequest {
    #[new]
    pub(crate) fn new<'py>(
        db: &Obj<'py>,
        request: &Obj<'py>,
        chat: Option<String>,
        suffix: &str,
        studio: &Obj<'py>,
        hooks: Triple<'py>,
        checks: Pair<'py>,
    ) -> PyResult<Self> {
        let (credentials, studio_token, secret) = hooks;
        let (check, error) = checks;
        let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
        check.call1((&uid,))?;
        if let Some(id) = &chat {
            let row =
                cleaner_manual_context(db, &uid, id.as_str().into_pyobject(db.py())?.as_any())?;
            if !row.is_none() {
                let address = row.get_item("base_url")?;
                let token = if row.get_item("connection_id")?.eq(studio)? {
                    studio_token.call1((request, &address))?
                } else {
                    secret.call1((&row,))?
                };
                let remote = row.get_item("remote_id")?.extract::<String>()?;
                return Ok(Self {
                    uid: uid.unbind(),
                    address: address.extract()?,
                    token: token.unbind(),
                    path: format!("/chats/{remote}{suffix}"),
                    remote: Some(remote),
                    local: chat,
                    active: None,
                });
            }
            if request
                .getattr("query_params")?
                .call_method1("get", ("unified",))?
                .ne("1")?
            {
                present(&row, &error)?;
            }
        }
        let (address, token, active) = credentials.call1((request, &uid))?.extract::<Triple>()?;
        Ok(Self {
            uid: uid.unbind(),
            address: address.extract()?,
            token: token.unbind(),
            path: match &chat {
                Some(id) => format!("/chats/{id}{suffix}"),
                None => suffix.to_owned(),
            },
            remote: chat,
            local: None,
            active: (!active.is_none()).then(|| active.unbind()),
        })
    }

    pub(crate) fn finish<'py>(
        &self,
        db: &Obj<'py>,
        method: &str,
        result: &Dict<'py>,
        hooks: Triple<'py>,
    ) -> PyResult<Dict<'py>> {
        let (check, refused, error) = hooks;
        let uid = self.uid.bind(db.py());
        check.call1((uid,))?;
        if let Some(id) = &self.local {
            let row =
                cleaner_manual_context(db, uid, id.as_str().into_pyobject(db.py())?.as_any())?;
            present(&row, &error)?;
        }
        if let Some(active) = &self.active {
            unchanged(db, uid, active.bind(db.py()), &refused)?;
        }
        if let (Some(remote), "GET") = (&self.remote, method) {
            return cleaner_manual_view(result, &self.address, remote);
        }
        Ok(result.clone())
    }
}

#[pyfunction]
pub(crate) fn cleaner_confirm_manual<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    result: &Dict<'py>,
    settings: Triple<'py>,
    hooks: Triple<'py>,
) -> PyResult<()> {
    let (address, key, current) = settings;
    let (check, refused, encrypt) = hooks;
    let Some(owner) = cleaner_manual_owner(result)? else {
        return Err(PyErr::from_value(
            refused.call1(("Cleaner вернул неверные данные учётки", 502))?,
        ));
    };
    check.call1((uid,))?;
    unchanged(db, uid, &current, &refused)?;
    let encrypted = encrypt.call1((key,))?;
    write_nested(db, || {
        cleaner_manual_activate(db, uid, &address, &owner, &encrypted)
    })
}

#[pyfunction]
fn cleaner_workspace_grant<'py>(
    address: &str,
    digest: &Obj<'py>,
    headers: &Obj<'py>,
    grant: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = digest.py();
    if address.is_empty() {
        return Ok(obj!(py, "url" => ""));
    }
    let token = grant.call1((digest,))?;
    if token.is_none() {
        return Err(PyErr::from_value(
            refused.call1(("Откройте сессию Studio заново", 401))?,
        ));
    }
    headers.set_item("Cache-Control", "no-store")?;
    Ok(obj!(py, "url" => format!("{address}/studio/workspace"), "grant" => token))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CleanerManualRequest>()?;
    m.add_function(wrap_pyfunction!(cleaner_confirm_manual, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_workspace_grant, m)?)?;
    Ok(())
}
