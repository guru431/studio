//! Выбор подключения Диска и сохранение шифротекста параметров передачи.
use crate::broker_policy::broker_proxy_config;
use crate::broker_session::media_cookie_query;
use crate::digests::sha256_hex;
use crate::disk_archive::disk_upload_length;
use crate::disk_resources::{disk_account, disk_download_token, disk_upload_path};
use crate::disk_transfers::{disk_destination, disk_duplicate};
use crate::disk_wire::disk_account_write;
use crate::media_broker::{download_cookies, proxy_address};
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn disk_commit<'py>(
    db: &Obj<'py>,
    uid: i64,
    previous: &Obj<'py>,
    saved: &Obj<'py>,
    accounts: &Bound<'py, PyList>,
    credentials: &Obj<'py>,
    encrypt: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = db.py();
    let mut account_id = if previous.is_none() {
        py.None().into_bound(py)
    } else {
        previous.get_item("id")?
    };
    let login = saved.getattr("login")?;
    if disk_duplicate(accounts, &account_id, &login)? {
        return Ok(None);
    }
    // Повторное сохранение тех же реквизитов не должно менять отпечаток уже выданной ссылки.
    if previous.is_none()
        || !credentials
            .call1((previous.get_item("secret_enc")?,))?
            .eq(saved)?
    {
        let encrypted = encrypt.call1((saved.call_method0("model_dump_json")?,))?;
        let (sql, args) = disk_account_write(uid, previous, &encrypted)?;
        let written = db.run(sql, args)?;
        if previous.is_none() {
            account_id = written.getattr("lastrowid")?;
        }
    }
    Ok(Some(
        obj!(py,"id"=>account_id,"login"=>login,"configured"=>true),
    ))
}

#[pyfunction]
pub(super) fn disk_select<'py>(
    rows: &Obj<'py>,
    fingerprint: &Obj<'py>,
    authorize: &Obj<'py>,
    changed: &Obj<'py>,
    fail: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !rows.is_truthy()? {
        return fail.call1((
            409,
            "yandex_disk_settings",
            "Укажите логин и пароль приложения в настройках учётки",
        ));
    }
    let Some(row) = disk_account(rows, fingerprint)? else {
        return changed.call0();
    };
    (&row, authorize.call1((&row,))?).into_bound_py_any(rows.py())
}

#[pyfunction]
pub(super) fn disk_download_source<'py>(
    downloads: &Dict<'py>,
    token: &Obj<'py>,
    uid: &Obj<'py>,
    now: f64,
    lifetime: f64,
    status: bool,
    callbacks: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (account, changed, fail) = callbacks;
    let Some(held) = disk_download_token(downloads, token, uid, now, lifetime, status)? else {
        return fail.call1((404, "not_found", "Файл не найден"));
    };
    let row = account.call1((uid, held.getattr("account")?))?;
    if !held
        .getattr("connection")?
        .eq(sha256_hex(&row.get_item("secret_enc")?)?)?
    {
        return changed.call0();
    }
    (held, row).into_bound_py_any(downloads.py())
}

#[pyfunction]
pub(super) fn disk_transfer_headers<'py>(
    body: &Obj<'py>,
    parts: &Obj<'py>,
    parent: &Obj<'py>,
    child: &Obj<'py>,
    fail: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = body.py();
    if body.getattr("action")?.eq("delete")? {
        return Ok(PyDict::new(py).into_any());
    }
    let path = parent.call1((body.getattr("destination")?,))?;
    let target = child.call1((path, parts.get_item(-1)?))?;
    match disk_destination(
        py,
        parts.extract()?,
        target.extract()?,
        body.getattr("folder")?.extract()?,
    )? {
        Some(headers) => Ok(headers.into_any()),
        None => fail.call1((
            409,
            "yandex_disk_conflict",
            "Проверьте папку назначения и совпадения имён",
        )),
    }
}

#[pyfunction]
pub(super) fn disk_upload_fields<'py>(
    headers: &Obj<'py>,
    max_path: usize,
    limit: u64,
    fail: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = headers.py();
    let path = headers.call_method1("get", ("x-studio-filename", ""))?;
    let Some(parts) = disk_upload_path(&path, max_path)? else {
        return fail.call1((
            422,
            "yandex_disk_path",
            "Недопустимое имя или путь на Яндекс Диске",
        ));
    };
    let length = headers.call_method1("get", ("content-length",))?;
    match disk_upload_length(length.extract()?, limit) {
        Ok(size) => (parts, size).into_bound_py_any(py),
        Err(e) if e.value(py).str()?.eq("size") => fail.call1((
            413,
            "yandex_disk_size",
            "Файл слишком большой для загрузки на Яндекс Диск",
        )),
        Err(_) => fail.call1((422, "yandex_disk_input", "Проверьте данные Яндекс Диска")),
    }
}

#[pyfunction]
fn media_proxy_setting<'py>(
    db: &Obj<'py>,
    key: &str,
    environment: &Obj<'py>,
    unseal: &Obj<'py>,
    proxy: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one("SELECT value FROM settings WHERE key = ?", (key,))?;
    broker_proxy_config(&row, environment, unseal, proxy)
}

#[pyfunction]
fn media_saved_proxy<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT media_download_proxy_enc FROM users WHERE id = ?",
        (uid,),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some(row.get_item("media_download_proxy_enc")?))
}

#[pyfunction]
fn media_save_proxy(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    key: Option<&str>,
    url: &str,
    encrypt: &Obj<'_>,
) -> PyResult<Option<String>> {
    if let Some(key) = key {
        db.run("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key,encrypt.call1((url,))?))?;
    } else {
        let encrypted = if url.is_empty() {
            None
        } else {
            Some(encrypt.call1((url,))?)
        };
        db.run(
            "UPDATE users SET media_download_proxy_enc = ? WHERE id = ?",
            (encrypted, uid),
        )?;
    }
    proxy_address(db.py(), url)
}

#[pyfunction]
fn media_read_cookies<'py>(db: &Obj<'py>, uid: &Obj<'py>, unseal: &Obj<'py>) -> PyResult<Obj<'py>> {
    let (sql, args) = media_cookie_query(uid, "read", None)?;
    let row = db.one(sql, args)?;
    if row.is_none() {
        return "".into_bound_py_any(db.py());
    }
    unseal.call1((row.get_item(0)?,))
}

#[pyfunction]
pub(super) fn media_save_cookies(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    data: &[u8],
    encrypt: &Obj<'_>,
) -> PyResult<bool> {
    let Some(value) = download_cookies(data) else {
        return Ok(false);
    };
    let encrypted = encrypt.call1((value,))?;
    let (sql, args) = media_cookie_query(uid, "save", Some(&encrypted))?;
    db.run(sql, args)?;
    Ok(true)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(disk_commit, m)?)?;
    m.add_function(wrap_pyfunction!(disk_select, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_source, m)?)?;
    m.add_function(wrap_pyfunction!(disk_transfer_headers, m)?)?;
    m.add_function(wrap_pyfunction!(disk_upload_fields, m)?)?;
    m.add_function(wrap_pyfunction!(media_proxy_setting, m)?)?;
    m.add_function(wrap_pyfunction!(media_saved_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(media_save_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(media_read_cookies, m)?)?;
    m.add_function(wrap_pyfunction!(media_save_cookies, m)?)?;
    Ok(())
}
