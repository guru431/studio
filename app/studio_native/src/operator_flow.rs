//! Команды учётных записей выполняются на отдельном соединении, ввод и вывод остаются у CLI.
use crate::operator_input::{operator_admin_input, operator_email_input, operator_ensure_admin};
use crate::operator_store::{operator_email, operator_recover};
use crate::service_records::operator_account_id;
use crate::sqlite::{Obj, write};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Outcome = (bool, String);
type Services<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn issue(text: impl Into<String>) -> Outcome {
    (false, text.into())
}

pub(super) fn with_database<'py, T>(
    db: &Obj<'py>,
    path: &Obj<'py>,
    action: impl FnOnce(&Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let conn = db.call_method1("connect", (path,))?;
    let result = action(&conn);
    conn.call_method0("close")?;
    result
}

fn account_command<'py>(
    db: &Obj<'py>,
    path: &Obj<'py>,
    conflict: &str,
    action: impl FnOnce(&Obj<'py>) -> PyResult<Outcome>,
) -> PyResult<Outcome> {
    with_database(db, path, |conn| {
        db.call_method1("migrate", (conn,))?;
        let py = db.py();
        match action(conn) {
            Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("IntegrityError")?) => {
                Ok(issue(conflict))
            }
            other => other,
        }
    })
}

#[pyfunction]
pub(super) fn operator_provision<'py>(
    values: &Bound<'py, PyDict>,
    pattern: &str,
    address: &Obj<'py>,
    load: &Obj<'py>,
    services: Services<'py>,
) -> PyResult<Outcome> {
    let (db, security, now) = services;
    let py = db.py();
    let input = operator_admin_input(
        values,
        pattern,
        security.getattr("PASSWORD_MIN")?.extract()?,
        address,
    )
    .and_then(|fields| Ok((fields, load.call0()?)));
    let ((login, password, email), cfg) = match input {
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRuntimeError>(py) =>
        {
            return Ok(issue(e.value(py).str()?.to_string()));
        }
        other => other?,
    };
    account_command(
        &db,
        &cfg.getattr("db_path")?,
        "логин или почта уже используются",
        |conn| {
            operator_ensure_admin(
                conn,
                login.into_pyobject(py)?.as_any(),
                password.into_pyobject(py)?.as_any(),
                &email.unwrap_or_else(|| py.None().into_bound(py)),
                &db,
                &security,
                &now,
            )
        },
    )
}

#[pyfunction]
pub(super) fn operator_mail<'py>(
    values: &Bound<'py, PyDict>,
    recover: bool,
    pattern: &str,
    address: &Obj<'py>,
    load: &Obj<'py>,
    services: Services<'py>,
) -> PyResult<Outcome> {
    let (db, state, record) = services;
    let py = db.py();
    let (path, login, email, codes, totp) =
        match operator_email_input(values, recover, pattern, address, load) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return Ok(issue(e.value(py).str()?.to_string()));
            }
            other => other?,
        };
    let login = login.into_pyobject(py)?.into_any();
    let email = email.unwrap_or_else(|| py.None().into_bound(py));
    account_command(
        &db,
        &path,
        "почта уже используется",
        |conn| {
            if !recover {
                let (uid, reason) = operator_email(conn, &login, &email)?;
                return Ok(match uid {
                    Some(uid) => (true, format!("пользователь {uid}: почта сохранена")),
                    None => issue(reason.unwrap_or_default()),
                });
            }
            // Читаем id в той же транзакции, что и сброс факторов и отзыв сессий.
            write(conn, false, || {
                let row = operator_account_id(conn, &login)?;
                if row.is_none() {
                    return Ok(issue("учётка не найдена"));
                }
                let uid = row.get_item("id")?.extract()?;
                let saved = state.getattr("DB")?;
                state.setattr("DB", conn)?;
                let changed = operator_recover(conn, uid, &email, codes, totp, &record);
                state.setattr("DB", saved)?;
                Ok((
                    true,
                    format!(
                        "пользователь {uid}: {}, сеансы закрыты",
                        changed?.join(", ")
                    ),
                ))
            })
        },
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(operator_provision, m)?)?;
    m.add_function(wrap_pyfunction!(operator_mail, m)?)?;
    Ok(())
}
