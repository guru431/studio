//! Файлы проекта. Доступ и источник перепроверяются после чтения запроса, записи блока
//! и перед каждым куском архива. Потоки, временные файлы и таймеры принадлежат серверу.
use crate::{
    async_task::{Task, Value},
    chat_library::{
        project_block_action, project_chat_selection, project_upload_mode, project_zip_walk,
    },
    device_catalog::hex_id,
    dialog_access_rules::dialog_archive_allowed,
    dialog_exports::project_block_finish,
    digests::sha256_bytes,
    project_assets::{project_archive_chat, project_file_fields},
    project_catalog::{project_block, project_selection, project_upload_headers},
    project_documents::project_tree_read,
    project_sharing::{dialog_folder_match, dialog_project_media},
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyUnicodeError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);

type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Six<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Seven<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type Block<'py> = (Obj<'py>, Option<Bound<'py, PyBytes>>);
type Part<'py> = (
    Bound<'py, PyTuple>,
    (u64, u64, u64, u64),
    (u64, u64, String),
);
type Header<'py> = (
    Obj<'py>,
    Obj<'py>,
    String,
    Option<Obj<'py>>,
    Option<Part<'py>>,
);
const INVALID: &str = "Проверьте диапазон и контрольную сумму файла";
const RETRY: &str = "Повторите загрузку файла";
const GONE: &str = "файл или папка не найдены";

fn reject<T>(error: &Obj<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((status, code, message))?))
}

fn chat_row<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    mid: &Obj<'py>,
    chats: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !hex_id(mid, 32) {
        return Ok(None);
    }
    let rows = chats.call((uid, pid), Some(&obj!(uid.py(),"mid"=>mid,"limit"=>1)))?;
    if rows.is_truthy()? {
        Ok(Some(rows.get_item(0)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn project_locate_media<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    mid: &Obj<'py>,
    now: &Obj<'py>,
    folder: &str,
    checks: Four<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (readable, path, chats, visible) = checks;
    for row in dialog_project_media(db, pid, mid, now)?.try_iter()? {
        let row = row?;
        if readable
            .call1((uid, row.get_item("user_id")?, mid))?
            .is_truthy()?
        {
            return Ok(Some(path.call1((pid, row))?));
        }
    }
    if let Some(row) = chat_row(uid, pid, mid, &chats)? {
        if visible
            .call1((row.get_item("user_id")?, mid))?
            .is_truthy()?
        {
            return Ok(Some(obj!(uid.py(),"path"=>format!("{folder}/chat-{mid}"),"label"=>row.get_item("download_name")?).into_any()));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn project_resolve_asset<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    item: &Obj<'py>,
    checks: Five<'py>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let (access, chats, entry, require, readable) = checks;
    access.call1((uid, pid))?;
    let fields = if let Some(id) = item.extract::<&str>()?.strip_prefix("chat-") {
        let id = id.into_pyobject(uid.py())?;
        let Some(row) = chat_row(uid, pid, id.as_any(), &chats)? else {
            return Ok(None);
        };
        project_file_fields(&row, true)?
    } else {
        project_file_fields(&entry.call1((pid, item))?, false)?
    };
    let Some(fields) = fields else {
        return Ok(None);
    };
    let author = fields.get_item(0)?;
    let mid = fields.get_item(1)?;
    require.call1((&author, &mid))?;
    Ok(readable
        .call1((uid, author, mid))?
        .is_truthy()?
        .then_some(fields))
}

#[pyfunction]
pub(super) fn project_new_folder<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    checks: Five<'py>,
) -> PyResult<Obj<'py>> {
    let (check, access, folder, validate, insert) = checks;
    check.call1((uid,))?;
    access.call((uid, pid), Some(&obj!(db.py(),"write"=>true)))?;
    let parent = body.getattr("parent")?;
    folder.call((pid, &parent), Some(&obj!(db.py(),"mkdir"=>true)))?;
    let name = validate.call1((body.getattr("name")?,))?;
    if body.getattr("reuse")?.is_truthy()? {
        let found = dialog_folder_match(db, pid, &parent, &name.call_method0("casefold")?)?;
        if !found.is_none() {
            return Ok(obj!(db.py(),"id"=>found.get_item("id")?).into_any());
        }
    }
    insert.call1((uid, pid, parent, name))
}

#[pyfunction]
fn project_upload_start<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    headers: &Obj<'py>,
    limits: (u64, u64),
    formats: (Dict<'py>, Obj<'py>),
    checks: Six<'py>,
) -> PyResult<Header<'py>> {
    let (check, access, folder, validate, unquote, error) = checks;
    let (maximum, block) = limits;
    let py = uid.py();
    check.call1((uid,))?;
    access.call((uid, pid), Some(&obj!(py,"write"=>true)))?;
    let value = headers.call_method1("get", ("x-studio-folder",))?;
    let parent = if value.is_truthy()? {
        value
    } else {
        py.None().into_bound(py)
    };
    folder.call1((pid, &parent))?;
    let header = |key: &str| headers.call_method1("get", (key, ""));
    let decoded = unquote.call(
        (header("x-studio-name")?,),
        Some(&obj!(py,"errors"=>"strict")),
    );
    let name = match decoded.and_then(|raw| validate.call1((raw,))) {
        Err(e) if e.is_instance_of::<PyUnicodeError>(py) => {
            return reject(&error, 422, "invalid", "недопустимое имя файла");
        }
        result => result?,
    };
    let Some((mime, mtime)) = project_upload_headers(
        name.extract()?,
        header("content-length")?.extract()?,
        header("x-studio-mtime")?.extract()?,
        maximum,
        &formats.0,
        &formats.1,
    )?
    else {
        return reject(&error, 413, "too_large", "файл больше 1 ГиБ");
    };
    let part = if headers.contains("content-range")?
        || headers.contains("x-studio-upload-checksum")?
    {
        let checksum = header("x-studio-upload-checksum")?.extract::<String>()?;
        let range = header("content-range")?;
        let Some((start, end, size)) = project_block(range.extract()?, &checksum, maximum, block)
        else {
            return reject(&error, 422, "upload", INVALID);
        };
        let key = (pid, &parent, &name, size, &checksum).into_pyobject(py)?;
        Some((key, (start, end, maximum, block), (end, size, checksum)))
    } else {
        None
    };
    Ok((parent, name, mime, mtime, part))
}

#[pyfunction]
pub(super) fn project_discard_upload<'py>(
    partial: &Dict<'py>,
    uid: &Obj<'py>,
    item: &Obj<'py>,
) -> PyResult<()> {
    if partial.get_item(uid)?.is_some_and(|active| active.is(item)) {
        partial.del_item(uid)?;
        item.get_item("timer")?.call_method0("cancel")?;
        if !item.get_item("busy")?.is_truthy()? {
            item.get_item("file")?.call_method0("close")?;
        }
    }
    Ok(())
}

#[pyfunction]
fn project_receive_block<'py>(
    partial: &Dict<'py>,
    uid: &Obj<'py>,
    key: &Bound<'py, PyTuple>,
    raw: &Obj<'py>,
    limits: (usize, usize, u64, usize),
    checks: Four<'py>,
    callbacks: Four<'py>,
) -> PyResult<Block<'py>> {
    let py = uid.py();
    let (start, end, maximum, block) = limits;
    let (check, access, folder, error) = checks;
    let (temp, directory, current_loop, discard) = callbacks;
    if end.checked_sub(start).and_then(|n| n.checked_add(1)) != Some(raw.len()?) {
        return reject(&error, 422, "upload", INVALID);
    }
    check.call1((uid,))?;
    let pid = key.get_item(0)?;
    access.call((uid, &pid), Some(&obj!(py,"write"=>true)))?;
    folder.call1((pid, key.get_item(1)?))?;
    let item = match project_upload_mode(partial, uid, key.as_any(), start, maximum)? {
        "busy" => return reject(&error, 409, "upload", "Дождитесь окончания записи файла"),
        "reject" => return reject(&error, 409, "upload", RETRY),
        "new" => {
            if let Some(old) = partial.get_item(uid)? {
                project_discard_upload(partial, uid, &old)?;
            }
            let file = temp.call((), Some(&obj!(py,"dir"=>directory)))?;
            let item = obj!(py,"key"=>key,"file"=>file,"offset"=>0,"busy"=>false,"hashes"=>PyList::empty(py),"timer"=>py.None());
            partial.set_item(uid, &item)?;
            item.into_any()
        }
        _ => partial.as_any().get_item(uid)?,
    };
    let timer = item.get_item("timer")?;
    if timer.is_truthy()? {
        timer.call_method0("cancel")?;
    }
    item.set_item(
        "timer",
        current_loop
            .call0()?
            .call_method1("call_later", (1800, discard, uid, &item))?,
    )?;
    let (action, digest) = project_block_action(&item, raw, start, block)?;
    match action {
        "retry" => return reject(&error, 409, "upload", RETRY),
        "mismatch" => return reject(&error, 409, "upload", INVALID),
        "append" => item.set_item("busy", true)?,
        _ => (),
    }
    Ok((item, digest))
}

#[pyfunction]
fn project_write_block<'py>(file: &Obj<'py>, start: usize, raw: &Obj<'py>) -> PyResult<()> {
    file.call_method1("seek", (start,))?;
    if file.call_method1("write", (raw,))?.ne(raw.len()?)? {
        return Err(PyOSError::new_err(()));
    }
    Ok(())
}

#[pyfunction]
fn project_release_block<'py>(
    partial: &Dict<'py>,
    uid: &Obj<'py>,
    item: &Obj<'py>,
    finished: bool,
) -> PyResult<()> {
    item.set_item("busy", false)?;
    if !partial.get_item(uid)?.is_some_and(|active| active.is(item)) {
        item.get_item("file")?.call_method0("close")?;
    } else if finished {
        project_discard_upload(partial, uid, item)?;
    }
    Ok(())
}

#[pyfunction]
fn project_accept_block<'py>(
    partial: &Dict<'py>,
    uid: &Obj<'py>,
    item: &Obj<'py>,
    digest: &Obj<'py>,
    bounds: (u64, u64, &str),
    error: &Obj<'py>,
) -> PyResult<()> {
    // Пользователь мог остановить загрузку, пока запись шла в пуле.
    if !partial.get_item(uid)?.is_some_and(|active| active.is(item)) {
        return reject(error, 409, "upload", RETRY);
    }
    if !project_block_finish(item, digest, bounds.0, bounds.1, bounds.2)? {
        project_discard_upload(partial, uid, item)?;
        return reject(error, 409, "upload", INVALID);
    }
    Ok(())
}

#[pyfunction]
pub(super) fn project_read_block<'py>(
    file: &Obj<'py>,
    size: usize,
    digest: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let block = file.call_method1("read", (size,))?;
    if sha256_bytes(&block)?.as_any().ne(digest)? {
        return reject(error, 409, "upload", INVALID);
    }
    Ok(block)
}

#[pyfunction]
fn project_upload_commit<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    request: &Obj<'py>,
    data: Four<'py>,
    staged: &Obj<'py>,
    checks: Five<'py>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let (parent, name, mid, mtime) = data;
    let (recheck, check, access, folder, insert) = checks;
    recheck.call1((request,))?;
    check.call1((uid,))?;
    access.call((uid, pid), Some(&obj!(py,"write"=>true)))?;
    folder.call1((pid, &parent))?;
    let row = insert
        .call(
            (uid, pid, parent, name, mid),
            Some(&obj!(py,"mtime"=>mtime)),
        )?
        .cast_into::<PyDict>()?;
    if staged.is_truthy()? {
        row.set_item("done", true)?;
        row.set_item("size", staged.get_item("offset")?)?;
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn project_section_file<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    files: &Obj<'py>,
    checks: Seven<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let (check, access, folder, require, protected, source, insert) = checks;
    check.call1((uid,))?;
    access.call((uid, pid), Some(&obj!(py,"write"=>true)))?;
    let parent = body.getattr("parent")?;
    folder.call1((pid, &parent))?;
    let section = body.getattr("section")?;
    if !files.getattr("STUDIO_SECTIONS")?.contains(&section)? {
        return reject(error, 422, "invalid", "неизвестный раздел");
    }
    let mid = body.getattr("media_id")?;
    require.call1((uid, &mid))?;
    let rows = files.call_method(
        "studio_files",
        (uid,),
        Some(&obj!(py,"section"=>&section,"mid"=>&mid,"limit"=>1)),
    )?;
    if !rows.is_truthy()? {
        return reject(error, 404, "gone", "файл не найден");
    }
    let row = rows.get_item(0)?;
    if row.get_item("protected")?.is_truthy()? || protected.call1((uid, &mid))?.is_truthy()? {
        return reject(
            error,
            409,
            "protected",
            files.getattr("PROTECTED")?.extract()?,
        );
    }
    let name = source.call1((row.get_item("download_name")?,))?;
    insert.call(
        (uid, pid, parent, name, mid, section),
        Some(&obj!(py,"mtime"=>row.get_item("created")?)),
    )
}

#[pyfunction]
pub(super) fn project_zip_rows<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    assets: &Dict<'py>,
    rows: &Obj<'py>,
    selected: bool,
    handlers: Six<'py>,
) -> PyResult<List<'py>> {
    let py = db.py();
    let (now, require, readable, directory, protected, error) = handlers;
    project_zip_walk(
        rows,
        |parent| project_tree_read(db, pid, &PyString::new(py, parent), &now.call0()?, true),
        |row, mid, strict| {
            if !dialog_archive_allowed(uid, row, mid, strict, &require, &readable, &error)? {
                return Ok(py.None().into_bound(py));
            }
            project_archive_source(assets, row, mid, &directory, &protected, &error)
        },
        selected,
    )
}

#[pyfunction]
pub(super) fn project_archive_source<'py>(
    assets: &Dict<'py>,
    row: &Obj<'py>,
    mid: &Obj<'py>,
    directory: &Obj<'py>,
    protected: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let author = row.get_item("user_id")?;
    if protected.call1((&author, mid))?.is_truthy()? {
        return reject(
            error,
            409,
            "protected",
            "в архиве есть файлы с защищённым источником",
        );
    }
    let path = row.get_item("rel_path")?;
    if path.is_none() {
        return reject(
            error,
            409,
            "missing",
            "выбранный файл недоступен в хранилище",
        );
    }
    let file = directory.call_method1("joinpath", (path,))?;
    assets.set_item(&file, (author, mid))?;
    Ok(file)
}

#[pyfunction]
pub(super) fn project_zip_selection<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    ids: &Obj<'py>,
    assets: &Dict<'py>,
    limits: (usize, usize),
    checks: Four<'py>,
) -> PyResult<List<'py>> {
    let py = uid.py();
    let (chats, require, asset, error) = checks;
    let Some(selection) = project_selection(ids, limits.0, true)? else {
        return reject(&error, 422, "invalid", "неверный список файлов проекта");
    };
    let rows = chats.call((uid, pid), Some(&obj!(py,"limit"=>-1)))?;
    let Some(chosen) = project_chat_selection(&rows, PyList::new(py, selection)?.as_any())? else {
        return reject(&error, 404, "gone", GONE);
    };
    let entries = PyList::empty(py);
    if !project_archive_chat(
        &entries,
        &chosen,
        None,
        limits.1,
        assets.as_any(),
        &require,
        &asset,
    )? {
        return reject(&error, 404, "gone", GONE);
    }
    Ok(entries)
}

#[pyfunction]
pub(super) fn project_zip_entries<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    assets: &Dict<'py>,
    limits: (&str, usize),
    checks: Seven<'py>,
) -> PyResult<List<'py>> {
    let py = uid.py();
    let (folder, children, archive, chats, require, asset, error) = checks;
    let history = parent.eq(limits.0)?;
    let entries = if history {
        PyList::empty(py)
    } else {
        folder.call1((pid, parent))?;
        let rows = children.call1((pid, parent))?;
        archive
            .call1((uid, pid, assets, rows))?
            .cast_into::<PyList>()?
    };
    if parent.is_none() || history {
        let rows = chats.call((uid, pid), Some(&obj!(py,"limit"=>-1)))?;
        if !project_archive_chat(
            &entries,
            rows.cast()?,
            Some(parent.is_none()),
            limits.1,
            assets.as_any(),
            &require,
            &asset,
        )? {
            return reject(
                &error,
                409,
                "protected",
                "в архиве есть файлы диалогов с защищённым источником",
            );
        }
    }
    Ok(entries)
}

#[pyfunction]
pub(super) fn project_zip_live<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    digest: &Obj<'py>,
    assets: &Dict<'py>,
    file: &Obj<'py>,
    policy: &Obj<'py>,
    checks: Pair<'py>,
) -> PyResult<bool> {
    let (access, protected) = checks;
    let scope = PySet::new(uid.py(), ["chat"])?;
    if !policy
        .call_method1("stream_live", (digest, uid, scope))?
        .is_truthy()?
    {
        return Ok(false);
    }
    access.call1((uid, pid))?;
    if file.is_none() {
        return Ok(true);
    }
    let asset = assets.as_any().get_item(file)?.cast_into::<PyTuple>()?;
    if protected.call1(&asset)?.is_truthy()? {
        return Ok(false);
    }
    let sections = policy.call_method1("media_sections", asset)?;
    let hidden = policy.call_method1("hidden", (digest,))?;
    Ok(!sections.call_method1("__and__", (hidden,))?.is_truthy()?)
}

#[pyfunction]
fn project_receive_task(uid: Value, request: Value, part: Value) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                let block = py.import("chat_project_files")?.getattr("BLOCK")?;
                py.import("forms")?
                    .call_method1("read_body", (&request, block))
            })
            .await?;
        let (item, digest, start) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_project_files")?;
            let part = part.bind(py);
            let checks = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("chat_projects")?.getattr("access")?,
                app.getattr("_folder")?,
                app.getattr("_error")?,
            );
            let callbacks = (
                py.import("tempfile")?.getattr("TemporaryFile")?,
                app.getattr("state")?.getattr("CFG")?.getattr("tmp_dir")?,
                py.import("asyncio")?.getattr("get_running_loop")?,
                app.getattr("discard_partial")?,
            );
            let bounds = part.get_item(1)?.extract()?;
            let (item, digest) = project_receive_block(
                app.getattr("PARTIAL")?.cast()?,
                uid.bind(py),
                part.get_item(0)?.cast()?,
                raw.bind(py),
                bounds,
                checks,
                callbacks,
            )?;
            Ok((item.unbind(), digest.map(Bound::unbind), bounds.0))
        })?;
        if digest.is_some() {
            let written = io
                .wait(|py| {
                    let writer = py
                        .import("chat_project_files")?
                        .getattr("core")?
                        .getattr("project_write_block")?;
                    py.import("async_file")?.call_method1(
                        "file_io",
                        (writer, item.bind(py).get_item("file")?, start, raw),
                    )
                })
                .await;
            Python::attach(|py| -> PyResult<()> {
                let partial = py.import("chat_project_files")?.getattr("PARTIAL")?;
                project_release_block(partial.cast()?, uid.bind(py), item.bind(py), false)?;
                written?;
                py.import("auth")?.call_method1("recheck", (&request,))?;
                Ok(())
            })?;
        }
        Python::attach(|py| {
            let app = py.import("chat_project_files")?;
            let hash = digest.map_or_else(|| py.None(), Py::into_any);
            let receipt = part.bind(py).get_item(2)?;
            project_accept_block(
                app.getattr("PARTIAL")?.cast()?,
                uid.bind(py),
                item.bind(py),
                hash.bind(py),
                receipt.extract()?,
                &app.getattr("_error")?,
            )?;
            Ok(item)
        })
    })
}

fn upload_error(py: Python<'_>, error: PyErr) -> PyResult<PyErr> {
    let media = py.import("media")?;
    if error.is_instance(py, &media.getattr("TooBig")?) {
        let app = py.import("chat_project_files")?;
        return Ok(PyErr::from_value(app.call_method1(
            "_error",
            (413, "too_large", "файл больше 1 ГиБ"),
        )?));
    }
    if error.is_instance_of::<PyOSError>(py)
        || error.is_instance(py, &media.getattr("StorageError")?)
    {
        let words = py.import("forms")?.getattr("STORAGE")?;
        return Ok(PyErr::from_value(
            py.import("fastapi")?
                .call_method1("HTTPException", (503, words))?,
        ));
    }
    Ok(error)
}

#[pyfunction]
fn project_upload_task(pid: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, parent, name, mime, mtime, part) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_project_files")?;
            let user = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let checks = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("chat_projects")?.getattr("access")?,
                app.getattr("_folder")?,
                app.getattr("_name")?,
                py.import("urllib.parse")?.getattr("unquote")?,
                app.getattr("_error")?,
            );
            let limits = (
                app.getattr("UPLOAD_MAX")?.extract()?,
                app.getattr("BLOCK")?.extract()?,
            );
            let files = app.getattr("my_files")?;
            let formats = (
                files.getattr("PREVIEW_MEDIA")?.cast_into()?,
                files.getattr("PREVIEW_TEXT")?,
            );
            let (parent, name, mime, mtime, part) = project_upload_start(
                &user,
                pid.bind(py),
                &request.bind(py).getattr("headers")?,
                limits,
                formats,
                checks,
            )?;
            let part = part.map(|entry| entry.into_py_any(py)).transpose()?;
            Ok((
                user.unbind(),
                parent.unbind(),
                name.unbind(),
                mime,
                mtime.map_or_else(|| py.None(), Bound::unbind),
                part,
            ))
        })?;
        let staged = if let Some(part) = part {
            let block = io
                .wait(|py| {
                    py.import("chat_project_files")?
                        .call_method1("receive_block", (&uid, &request, part))
                })
                .await;
            let block = match block {
                Ok(item) => item,
                Err(err) => return Err(Python::attach(|py| upload_error(py, err))?),
            };
            if !Python::attach(|py| block.bind(py).get_item("busy")?.is_truthy())? {
                return Python::attach(|py| {
                    Ok(
                        obj!(py, "size"=>block.bind(py).get_item("offset")?, "done"=>false)
                            .into_any()
                            .unbind(),
                    )
                });
            }
            Some(block)
        } else {
            None
        };
        let saved = io
            .wait(|py| {
                let app = py.import("chat_project_files")?;
                let stream = match &staged {
                    Some(item) => app.call_method1("staged_blocks", (item,))?,
                    None => request.bind(py).call_method0("stream")?,
                };
                py.import("media")?.call_method1(
                    "save_stream",
                    (&uid, stream, mime, &name, app.getattr("UPLOAD_MAX")?),
                )
            })
            .await;
        let mid = Python::attach(|py| {
            if let Some(item) = &staged {
                let partial = py.import("chat_project_files")?.getattr("PARTIAL")?;
                project_release_block(partial.cast()?, uid.bind(py), item.bind(py), true)?;
            }
            match saved {
                Ok(mid) => Ok(mid),
                Err(err) => Err(upload_error(py, err)?),
            }
        })?;
        let published = Python::attach(|py| {
            let app = py.import("chat_project_files")?;
            let checks = (
                app.getattr("auth")?.getattr("recheck")?,
                app.getattr("operations")?.getattr("check")?,
                app.getattr("chat_projects")?.getattr("access")?,
                app.getattr("_folder")?,
                app.getattr("_insert")?,
            );
            let data = (
                parent.into_bound(py),
                name.into_bound(py),
                mid.bind(py).clone(),
                mtime.into_bound(py),
            );
            let staged = staged.unwrap_or_else(|| py.None());
            project_upload_commit(
                uid.bind(py),
                pid.bind(py),
                request.bind(py),
                data,
                staged.bind(py),
                checks,
            )
            .map(|row| row.into_any().unbind())
        });
        if published.is_err() {
            // Отзыв доступа после записи файла не оставляет его в медиатеке.
            io.wait(|py| py.import("media")?.call_method1("delete_async", (uid, mid)))
                .await?;
        }
        published
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_receive_task, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_task, m)?)?;
    m.add_function(wrap_pyfunction!(project_locate_media, m)?)?;
    m.add_function(wrap_pyfunction!(project_resolve_asset, m)?)?;
    m.add_function(wrap_pyfunction!(project_new_folder, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_start, m)?)?;
    m.add_function(wrap_pyfunction!(project_discard_upload, m)?)?;
    m.add_function(wrap_pyfunction!(project_receive_block, m)?)?;
    m.add_function(wrap_pyfunction!(project_write_block, m)?)?;
    m.add_function(wrap_pyfunction!(project_release_block, m)?)?;
    m.add_function(wrap_pyfunction!(project_accept_block, m)?)?;
    m.add_function(wrap_pyfunction!(project_read_block, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_commit, m)?)?;
    m.add_function(wrap_pyfunction!(project_section_file, m)?)?;
    m.add_function(wrap_pyfunction!(project_archive_source, m)?)?;
    m.add_function(wrap_pyfunction!(project_zip_rows, m)?)?;
    m.add_function(wrap_pyfunction!(project_zip_selection, m)?)?;
    m.add_function(wrap_pyfunction!(project_zip_entries, m)?)?;
    m.add_function(wrap_pyfunction!(project_zip_live, m)?)?;
    Ok(())
}
