//! Настройки WebDAV, проверка ответов и повторная проверка владельца после ожидания.
use crate::{
    disk_archive::{disk_export, disk_failure},
    disk_resources::{disk_folder, disk_matches, disk_public},
    disk_transfers::disk_login,
    disk_wire::disk_connection_query,
    sqlite::{Db, Obj as V},
    transfer_settings::disk_commit,
    webdav::{disk_child, disk_parts},
};
use pyo3::exceptions::{PyKeyError, PyUnicodeEncodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyTuple};
type D<'py> = Bound<'py, PyDict>;
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

fn reject<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

fn missing<T>(error: &V<'_>) -> PyResult<T> {
    reject(
        error,
        404,
        "yandex_disk_account_missing",
        "Аккаунт Яндекс Диска не найден",
    )
}

#[pyfunction]
pub(super) fn disk_member(request: &V<'_>, group: &V<'_>, error: &V<'_>) -> PyResult<i64> {
    let uid = request
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?
        .extract::<i64>()?;
    if !group.call1((uid, "yandex_disk"))?.is_truthy()? {
        return reject(
            error,
            403,
            "yandex_disk_group",
            "Выгрузка доступна участникам группы «Яндекс диск»",
        );
    }
    Ok(uid)
}

#[pyfunction]
pub(super) fn disk_account_rows<'py>(db: &V<'py>, uid: i64) -> PyResult<V<'py>> {
    let (sql, args) = disk_connection_query(uid, &db.py().None().into_bound(db.py()))?;
    db.all(sql, args)
}

#[pyfunction]
pub(super) fn disk_account_row<'py>(
    db: &V<'py>,
    uid: i64,
    id: &V<'py>,
    required: &V<'py>,
) -> PyResult<V<'py>> {
    let row = if id.is_none() {
        db.py().None().into_bound(db.py())
    } else {
        let (sql, args) = disk_connection_query(uid, id)?;
        db.one(sql, args)?
    };
    if row.is_none() && !required.is_none() {
        return missing(required);
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn disk_remove_account(db: &V<'_>, uid: i64, id: &V<'_>, error: &V<'_>) -> PyResult<()> {
    let deleted = db.run(
        "DELETE FROM yandex_disk_connections WHERE user_id = ? AND id = ?",
        (uid, id),
    )?;
    if !deleted.getattr("rowcount")?.is_truthy()? {
        return missing(error);
    }
    Ok(())
}

#[pyfunction]
pub(super) fn disk_credentials<'py>(
    blob: &V<'py>,
    decrypt: &V<'py>,
    validate: &V<'py>,
    invalid: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    if !blob.is_truthy()? {
        return Ok(None);
    }
    let py = blob.py();
    match decrypt
        .call1((blob,))
        .and_then(|plain| validate.call1((plain,)))
    {
        Ok(value) => Ok(Some(value)),
        Err(e) if e.is_instance(py, invalid) || e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn disk_account_auth<'py>(
    row: &V<'py>,
    credentials: &V<'py>,
    auth: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let saved = credentials.call1((row.get_item("secret_enc")?,))?;
    if saved.is_none() {
        return reject(
            error,
            409,
            "yandex_disk_settings",
            "Укажите логин и пароль приложения в настройках учётки",
        );
    }
    auth.call1((saved.getattr("login")?, saved.getattr("password")?))
}

#[pyfunction]
pub(super) fn disk_validate_payload<'py>(
    model: &V<'py>,
    raw: &V<'py>,
    invalid: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    match model.call_method1("model_validate_json", (raw,)) {
        Err(e) if e.is_instance(raw.py(), invalid) => reject(
            error,
            422,
            "yandex_disk_input",
            "Проверьте данные Яндекс Диска",
        ),
        result => result,
    }
}

#[pyfunction]
pub(super) fn disk_account_start<'py>(
    request: &V<'py>,
    saved: &V<'py>,
    id: &V<'py>,
    add: bool,
    lookup: Triple<'py>,
    error: &V<'py>,
) -> PyResult<(i64, Option<V<'py>>)> {
    let (member, require, rows) = lookup;
    let Some(login) = disk_login(&saved.getattr("login")?, &saved.getattr("password")?) else {
        return reject(
            error,
            422,
            "yandex_disk_input",
            "Проверьте логин и пароль приложения Яндекс Диска",
        );
    };
    saved.setattr("login", login)?;
    let uid = member.call1((request,))?.extract::<i64>()?;
    let previous = if !id.is_none() {
        Some(require.call1((uid, id))?)
    } else if add {
        None
    } else {
        rows.call1((uid,))?.try_iter()?.next().transpose()?
    };
    Ok((uid, previous))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn disk_account_finish<'py>(
    db: &V<'py>,
    uid: i64,
    request: &V<'py>,
    previous: &V<'py>,
    saved: &V<'py>,
    add: bool,
    checks: Triple<'py>,
    lookup: (V<'py>, V<'py>),
    store: Triple<'py>,
    error: &V<'py>,
) -> PyResult<D<'py>> {
    let (check, recheck, member) = checks;
    let (rows, changed) = lookup;
    let (accounts, credentials, encrypt) = store;
    if previous.is_none() {
        recheck.call1((request,))?;
        member.call1((request,))?;
        if !add && rows.call1((uid,))?.is_truthy()? {
            changed.call0()?;
        }
    } else {
        check.call1((request, previous))?;
    }
    match disk_commit(
        db,
        uid,
        previous,
        saved,
        accounts.call1((uid,))?.cast()?,
        &credentials,
        &encrypt,
    )? {
        Some(result) => Ok(result),
        None => reject(
            error,
            409,
            "yandex_disk_duplicate",
            "Аккаунт с таким логином уже добавлен",
        ),
    }
}

#[pyfunction]
pub(super) fn disk_path<'py>(
    parent: &V<'py>,
    name: &V<'py>,
    empty: bool,
    max: usize,
    error: &V<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = name.py();
    let parts = || {
        if parent.is_none() {
            disk_parts(py, name.extract()?, empty, max)
        } else {
            disk_child(py, parent.extract()?, name.extract()?, max)
        }
    };
    match parts() {
        Ok(Some(path)) => return Ok(path),
        Err(e) if !e.is_instance_of::<PyUnicodeEncodeError>(py) => return Err(e),
        _ => (),
    }
    reject(
        error,
        422,
        "yandex_disk_path",
        "Недопустимое имя или путь на Яндекс Диске",
    )
}

#[pyfunction]
pub(super) fn disk_validate_connection(
    request: &V<'_>,
    row: &V<'_>,
    recheck: &V<'_>,
    live: &V<'_>,
    member: &V<'_>,
    account: &V<'_>,
    changed: &V<'_>,
) -> PyResult<()> {
    recheck.call1((request,))?;
    if request.getattr("method")?.eq("GET")? {
        let state = request.getattr("state")?;
        let sections = PySet::new(request.py(), ["media"])?;
        if !live
            .call1((
                state.getattr("digest")?,
                state.getattr("user")?.getattr("id")?,
                sections,
            ))?
            .is_truthy()?
        {
            changed.call0()?;
        }
    }
    let uid = member.call1((request,))?;
    if !account.call1((uid, row.get_item("id")?))?.eq(row)? {
        changed.call0()?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn disk_check_status(status: u16, expected: Vec<u16>, error: &V<'_>) -> PyResult<()> {
    if expected.contains(&status) {
        return Ok(());
    }
    let (status, code, message) = disk_failure(status);
    reject(error, status, code, message)
}

#[pyfunction]
pub(super) fn disk_multistatus<'py>(
    data: &V<'py>,
    xml: &V<'py>,
    target: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = data.py();
    let parse = || {
        // Целевой TreeBuilder отвергает DOCTYPE до построения дерева документа.
        let parser = xml.call_method("XMLParser", (), Some(&obj!(py,"target"=>target.call0()?)))?;
        xml.call_method("fromstring", (data,), Some(&obj!(py,"parser"=>parser)))
    };
    match parse() {
        Ok(tree) if tree.getattr("tag")?.eq("{DAV:}multistatus")? => return Ok(tree),
        Err(e)
            if !(e.is_instance_of::<PyValueError>(py)
                || e.is_instance(py, &xml.getattr("ParseError")?)) =>
        {
            return Err(e);
        }
        _ => (),
    }
    reject(
        error,
        502,
        "yandex_disk_upstream",
        "Яндекс Диск не выполнил запрос",
    )
}

#[pyfunction]
pub(super) fn disk_listing<'py>(
    status: u16,
    tree: &V<'py>,
    parent: &V<'py>,
    error: &V<'py>,
) -> PyResult<D<'py>> {
    disk_check_status(status, vec![207], error)?;
    match disk_folder(tree, parent)? {
        Some(items) => Ok(items),
        None => reject(
            error,
            404,
            "yandex_disk_missing",
            "Папка на Яндекс Диске не найдена",
        ),
    }
}

#[pyfunction]
pub(super) fn disk_assert_item(
    status: u16,
    tree: &V<'_>,
    parts: &V<'_>,
    folder: bool,
    error: &V<'_>,
) -> PyResult<()> {
    disk_check_status(status, vec![207], error)?;
    if !disk_matches(tree, parts, folder)? {
        return reject(
            error,
            409,
            "yandex_disk_conflict",
            "Содержимое папки изменилось. Обновите список",
        );
    }
    Ok(())
}

#[pyfunction]
pub(super) fn disk_export_selection<'py>(
    entries: &V<'py>,
    ids: &V<'py>,
    library: &V<'py>,
    error: &V<'py>,
) -> PyResult<Bound<'py, pyo3::types::PyList>> {
    let py = entries.py();
    let batch = match library.call_method1("selected", (entries, ids)) {
        Ok(batch) => batch,
        Err(e)
            if e.is_instance_of::<PyKeyError>(py)
                || e.is_instance(py, &library.getattr("Conflict")?) =>
        {
            return reject(error, 404, "not_found", "Файл не найден");
        }
        Err(e) => return Err(e),
    };
    disk_export(
        batch.cast()?,
        entries
            .get_item(ids.get_item(0)?)?
            .get_item("path")?
            .extract()?,
    )
}

#[pyfunction]
pub(super) fn disk_public_link<'py>(
    status: u16,
    tree: &V<'py>,
    parts: &V<'py>,
    name: &str,
    hosts: &V<'py>,
    error: &V<'py>,
) -> PyResult<D<'py>> {
    disk_check_status(status, vec![207], error)?;
    let (code, link) = disk_public(tree, parts, name, hosts)?;
    disk_check_status(code, vec![200], error)?;
    match link {
        Some(link) => Ok(obj!(tree.py(),"url"=>link)),
        None => reject(
            error,
            502,
            "yandex_disk_public_link",
            "Яндекс Диск не вернул публичную ссылку",
        ),
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(disk_member, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_rows, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_row, m)?)?;
    m.add_function(wrap_pyfunction!(disk_remove_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_credentials, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_auth, m)?)?;
    m.add_function(wrap_pyfunction!(disk_validate_payload, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_start, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_finish, m)?)?;
    m.add_function(wrap_pyfunction!(disk_path, m)?)?;
    m.add_function(wrap_pyfunction!(disk_validate_connection, m)?)?;
    m.add_function(wrap_pyfunction!(disk_check_status, m)?)?;
    m.add_function(wrap_pyfunction!(disk_multistatus, m)?)?;
    m.add_function(wrap_pyfunction!(disk_listing, m)?)?;
    m.add_function(wrap_pyfunction!(disk_assert_item, m)?)?;
    m.add_function(wrap_pyfunction!(disk_export_selection, m)?)?;
    m.add_function(wrap_pyfunction!(disk_public_link, m)?)?;
    Ok(())
}
