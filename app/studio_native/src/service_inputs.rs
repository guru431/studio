//! Параметры запуска, SMTP и форма HTTPS. Ключи и соединения остаются под управлением сервера.
use crate::{
    agent_json::{default_json, json_decode},
    delivery_rules::{smtp_apply, smtp_control, smtp_environment},
    mail_forms::smtp_fields,
    server_fields::{oidc_endpoint, oidc_settings, service_origins},
    sqlite::{Db, Obj},
};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PySet, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn service_config_fields<'py>(
    env: &Obj<'py>,
    required: Vec<String>,
    validate: &Obj<'py>,
    path: &Obj<'py>,
    hairpin: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let get = |key: &str| env.call_method1("get", (key, ""));
    let mut missing = Vec::new();
    for key in required {
        if !get(&key)?.is_truthy()? {
            missing.push(key);
        }
    }
    // При неполной конфигурации в ошибке только имена переменных.
    if !missing.is_empty() {
        return Err(PyRuntimeError::new_err(format!(
            "не заданы переменные окружения: {}",
            missing.join(", ")
        )));
    }
    let key = env.get_item("STUDIO_DATA_KEY")?;
    validate.call1((&key,))?;
    let alternate = get("STUDIO_ALTERNATE_ORIGIN")?;
    let spark = get("STUDIO_SPARK_CHAT_URL")?;
    let (alternate, spark) = service_origins(alternate.extract()?, spark.extract()?);
    let ca = get("STUDIO_CLEANER_CA")?;
    let cleaner_ca = if ca.is_truthy()? {
        Some(path.call1((ca,))?)
    } else {
        None
    };
    Ok(obj!(env.py(),
        "data_key"=>key,
        "db_path"=>path.call1((env.get_item("STUDIO_DB")?,))?,
        "media_dir"=>path.call1((env.get_item("STUDIO_MEDIA_DIR")?,))?,
        "origin"=>env.get_item("STUDIO_ORIGIN")?,
        "hairpin_ip"=>env.call_method1("get",("STUDIO_HAIRPIN_IP",hairpin))?,
        "cleaner_ca"=>cleaner_ca, "alternate_origin"=>alternate,"spark_chat_url"=>spark,
        "managed_https"=>get("STUDIO_MANAGED_HTTPS")?.eq("1")?))
}

fn https_endpoint(text: &str, path: &str, split: &Obj<'_>) -> PyResult<bool> {
    if !oidc_endpoint(text, path) {
        return Ok(false);
    }
    let checked = split.call1((text,)).and_then(|parts| {
        if parts.getattr("hostname")?.is_none() {
            return Ok(false);
        }
        let port = parts.getattr("port")?;
        Ok(port.is_none() || port.gt(0)?)
    });
    match checked {
        Err(err) if err.is_instance_of::<PyValueError>(split.py()) => Ok(false),
        result => result,
    }
}

#[pyfunction]
pub(super) fn service_oidc_fields<'py>(
    env: &Obj<'py>,
    names: (&str, &str, &str),
    origin: &str,
    split: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let get = |name: &str| env.call_method1("get", (name, ""));
    let redirect = get(names.0)?;
    let secret = get(names.1)?;
    let pem = get(names.2)?;
    if !redirect.is_truthy()? && !secret.is_truthy()? && !pem.is_truthy()? {
        return Ok(None);
    }
    let issuer = origin.trim_end_matches('/');
    if !https_endpoint(issuer, "", split)?
        || !https_endpoint(redirect.extract()?, "/login/studio/callback", split)?
        || !oidc_settings(secret.extract()?, pem.len()?)
    {
        return Err(PyRuntimeError::new_err(
            "Неполная или неверная конфигурация STUDIO_CLEANER_OIDC_*",
        ));
    }
    (issuer, redirect, secret, pem)
        .into_pyobject(env.py())
        .map(Some)
}

#[pyfunction]
pub(super) fn smtp_env_fields<'py>(env: &Obj<'py>, default: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = env.py();
    let mode = env.call_method1("get", ("STUDIO_SMTP_TLS", default))?;
    let raw = env.call_method1("get", ("STUDIO_SMTP_PORT", 0))?;
    let port = match py.get_type::<PyInt>().call1((raw,)) {
        Ok(value) => value,
        Err(err) if err.is_instance_of::<PyValueError>(py) => 0_i32.into_pyobject(py)?.into_any(),
        Err(err) => return Err(err),
    };
    smtp_environment(env, &mode, &port)
}

fn setting<'py>(db: &Obj<'py>, name: &str) -> PyResult<Option<Obj<'py>>> {
    if db.is_none() {
        return Ok(None);
    }
    let row = db.one("SELECT value FROM settings WHERE key=?", (name,))?;
    if row.is_none() {
        Ok(None)
    } else {
        Ok(Some(row.get_item(0)?))
    }
}

#[pyfunction]
pub(super) fn smtp_read_settings<'py>(
    db: &Obj<'py>,
    environment: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool)> {
    let Some(stored) = setting(db, "smtp")? else {
        return Ok((environment.call0()?, false));
    };
    match decrypt.call1((stored,)) {
        Ok(raw) => Ok((json_decode(&raw)?, false)),
        Err(err) if err.is_instance(db.py(), invalid) => {
            let config = environment.call0()?.cast_into::<PyDict>()?.copy()?;
            config.set_item("reenter", true)?;
            Ok((config.into_any(), true))
        }
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(super) fn smtp_prepare_settings<'py>(body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = body.py();
    let password = body.getattr("password")?;
    if smtp_control(password.extract()?) {
        return Err(PyValueError::new_err("control"));
    }
    let skip = PySet::new(py, ["admin_password", "password"])?;
    let data = body.call_method("model_dump", (), Some(&obj!(py,"exclude"=>skip)))?;
    let config = smtp_fields(data.cast()?)?;
    config.set_item("password", password)?;
    Ok(config)
}

#[pyfunction]
pub(super) fn smtp_save_settings<'py>(
    db: &Obj<'py>,
    config: &Dict<'py>,
    previous: &Dict<'py>,
    seal: &Obj<'py>,
) -> PyResult<bool> {
    if !smtp_apply(config, previous)? {
        return Ok(false);
    }
    db.run("INSERT INTO settings(key,value) VALUES('smtp',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (seal.call1((config,))?,))?;
    if config.ne(previous)? {
        db.run("DELETE FROM settings WHERE key = 'smtp_delivery'", ())?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn smtp_delivery_status<'py>(
    db: &Obj<'py>,
    config: &Obj<'py>,
    configured: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let row = setting(db, "smtp_delivery")?;
    let active = configured.call1((config,))?;
    let last = row.as_ref().map(json_decode).transpose()?;
    Ok(obj!(db.py(),"configured"=>active,"last"=>last))
}

#[pyfunction]
pub(super) fn smtp_record_delivery<'py>(
    db: &Obj<'py>,
    config: &Obj<'py>,
    code: &str,
    settings: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    // Завершение отправки на прежний сервер не изменяет состояние новой конфигурации.
    if !db.is_none() && settings.call0()?.eq(config)? {
        let result = obj!(db.py(),"at"=>now.call0()?,"code"=>code);
        db.run(
            "INSERT INTO settings(key, value) VALUES('smtp_delivery', ?) \
            ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (default_json(&result)?,),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn https_admin_submission<'py>(
    raw: &Obj<'py>,
    clear: &Obj<'py>,
    upload: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let value = json_decode(raw)?;
    let model = if value.is_instance_of::<PyDict>() && value.contains("action")? {
        clear
    } else {
        upload
    };
    let body = model.call_method1("model_validate", (value,))?;
    let options = obj!(raw.py(),"exclude"=>PySet::new(raw.py(),["password"])?);
    Ok((
        body.getattr("password")?,
        body.call_method("model_dump", (), Some(&options))?,
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(service_config_fields, m)?)?;
    m.add_function(wrap_pyfunction!(service_oidc_fields, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_env_fields, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_read_settings, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_prepare_settings, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_save_settings, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_delivery_status, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_record_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(https_admin_submission, m)?)?;
    Ok(())
}
