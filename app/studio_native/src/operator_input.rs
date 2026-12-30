//! Разбор запросов оператора и применение изменений на открытом соединении.
use crate::database_handles::operator_update_admin;
use crate::service_records::{operator_account, operator_create};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;

type Dict<'py> = Bound<'py, PyDict>;
type Account<'py> = (Obj<'py>, String, Option<Obj<'py>>, bool, bool);

fn field(values: &Dict<'_>, name: &str) -> PyResult<String> {
    Ok(values
        .get_item(name)?
        .map(|s| s.extract())
        .transpose()?
        .unwrap_or_default())
}

pub(super) fn login_ok(pattern: &str, login: &str) -> PyResult<bool> {
    Ok(Regex::new(&format!(r"\A(?:{pattern})\z"))
        .map_err(|_| PyValueError::new_err("invalid login pattern"))?
        .is_match(login))
}

#[pyfunction]
pub(super) fn operator_admin_input<'py>(
    values: &Dict<'py>,
    pattern: &str,
    minimum: usize,
    address: &Obj<'py>,
) -> PyResult<(String, String, Option<Obj<'py>>)> {
    let py = values.py();
    let mail = field(values, "STUDIO_ADMIN_EMAIL")?;
    let email = if mail.is_empty() {
        None
    } else {
        Some(address.call1((mail,)).map_err(|e| {
            if e.is_instance_of::<PyValueError>(py) {
                PyValueError::new_err("нужен корректный STUDIO_ADMIN_EMAIL")
            } else {
                e
            }
        })?)
    };
    let login = crate::text::trim(&field(values, "STUDIO_ADMIN_LOGIN")?).to_lowercase();
    let password = field(values, "STUDIO_ADMIN_PASSWORD")?;
    if login.is_empty() || password.is_empty() {
        return Err(PyValueError::new_err(
            "нужны STUDIO_ADMIN_LOGIN и STUDIO_ADMIN_PASSWORD",
        ));
    }
    if !login_ok(pattern, &login)? {
        return Err(PyValueError::new_err(format!(
            "логин должен подходить под {pattern}"
        )));
    }
    if password.chars().count() < minimum {
        return Err(PyValueError::new_err(format!(
            "пароль короче {minimum} символов"
        )));
    }
    Ok((login, password, email))
}

#[pyfunction]
pub(super) fn operator_email_input<'py>(
    values: &Dict<'py>,
    recover: bool,
    pattern: &str,
    address: &Obj<'py>,
    load: &Obj<'py>,
) -> PyResult<Account<'py>> {
    let py = values.py();
    let login = crate::text::trim(&field(values, "STUDIO_ACCOUNT_LOGIN")?).to_lowercase();
    let codes = recover
        && crate::text::trim(&field(values, "STUDIO_EMAIL_CODES")?).eq_ignore_ascii_case("off");
    let totp =
        recover && crate::text::trim(&field(values, "STUDIO_TOTP")?).eq_ignore_ascii_case("off");
    let mail = field(values, "STUDIO_ACCOUNT_EMAIL")?;
    let invalid = |e: PyErr| {
        if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRuntimeError>(py) {
            PyValueError::new_err(
                "нужны корректные STUDIO_ACCOUNT_LOGIN, STUDIO_ACCOUNT_EMAIL и конфигурация",
            )
        } else {
            e
        }
    };
    let email = if recover && crate::text::trim(&mail).is_empty() {
        None
    } else {
        Some(address.call1((mail,)).map_err(invalid)?)
    };
    let cfg = load.call0().map_err(invalid)?;
    if email.is_none() && !codes && !totp {
        return Err(PyValueError::new_err(
            "нужен STUDIO_ACCOUNT_EMAIL, STUDIO_EMAIL_CODES=off или STUDIO_TOTP=off",
        ));
    }
    let path = cfg.getattr("db_path")?;
    if !login_ok(pattern, &login)? || !path.call_method0("is_file")?.is_truthy()? {
        return Err(PyValueError::new_err("учётка или база не найдена"));
    }
    Ok((path, login, email, codes, totp))
}

#[pyfunction]
pub(super) fn operator_ensure_admin<'py>(
    conn: &Obj<'py>,
    login: &Obj<'py>,
    password: &Obj<'py>,
    email: &Obj<'py>,
    db: &Obj<'py>,
    security: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<(bool, String)> {
    let py = conn.py();
    let row = operator_account(conn, login)?;
    if row.is_none() {
        if !email.is_truthy()? {
            return Ok((
                false,
                "для первого администратора нужен STUDIO_ADMIN_EMAIL".into(),
            ));
        }
        let uid = db.call_method1("next_user_id", (conn,))?;
        let hash = security.call_method1("hash_password", (password,))?;
        operator_create(
            conn,
            &uid,
            login,
            &hash,
            &now.call0()?,
            email,
            &db.getattr("DEFAULT_THEME")?,
        )?;
        return Ok((true, format!("администратор {login}: создан")));
    }
    if !row.get_item("ldap_guid")?.is_none() {
        return Ok((
            false,
            "выберите отдельный логин локального администратора: эта учётка связана с LDAP".into(),
        ));
    }
    let same = security
        .call_method1("verify_password", (password, row.get_item("pw_hash")?))?
        .is_truthy()?;
    // Хеш вычисляется только после успешной проверки локальной учётки внутри транзакции.
    let reset = if same {
        py.None().into_bound(py)
    } else {
        py.import("functools")?
            .call_method1("partial", (security.getattr("hash_password")?, password))?
    };
    if !operator_update_admin(conn, row.get_item("id")?.extract()?, &reset)? {
        return Ok((false, String::new()));
    }
    let result = if same {
        "уже есть, пароль прежний"
    } else {
        "пароль сменён, сессии закрыты"
    };
    Ok((true, format!("администратор {login}: {result}")))
}

#[pyfunction]
pub(super) fn operator_rotation_ready<'py>(
    cfg: &Obj<'py>,
    target: &Obj<'py>,
    backup: &Obj<'py>,
    key: &Obj<'py>,
    decode: &Obj<'py>,
    spool: &Obj<'py>,
) -> PyResult<bool> {
    if decode
        .call1((key,))?
        .eq(decode.call1((cfg.getattr("data_key")?,))?)?
        || !cfg
            .getattr("db_path")?
            .call_method0("is_file")?
            .is_truthy()?
        || target.call_method0("exists")?.is_truthy()?
        || backup.call_method0("exists")?.is_truthy()?
    {
        return Err(PyValueError::new_err("source or target unavailable"));
    }
    let root = spool.call_method0("root")?;
    if root.is_none() {
        return Ok(true);
    }
    let blocked = spool
        .getattr("ACTIVE")?
        .call_method1("__or__", (spool.getattr("INTERRUPTED")?,))?;
    for path in spool.call_method1("jobs", (root,))?.try_iter()? {
        let path = path?;
        let state = spool
            .call_method1("status", (&path,))?
            .call_method1("get", ("state",))?;
        if blocked.contains(state)? {
            let job = path.call_method1("__truediv__", ("job.json",))?;
            if spool
                .call_method1("read", (job, PyDict::new(spool.py())))?
                .call_method1("get", ("proxy_sealed",))?
                .is_truthy()?
            {
                return Ok(false);
            }
        }
    }
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(operator_admin_input, m)?)?;
    m.add_function(wrap_pyfunction!(operator_email_input, m)?)?;
    m.add_function(wrap_pyfunction!(operator_ensure_admin, m)?)?;
    m.add_function(wrap_pyfunction!(operator_rotation_ready, m)?)?;
    Ok(())
}
