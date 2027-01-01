//! Операции Яндекс Диска. При чтении и выдаче файлов сверяем группу,
//! сессию и тот же экземпляр подключения, для которого был выдан билет.
use super::{Dict, List, Obj, Task, Value, db};
use crate::disk_operations::{
    disk_add_folder, disk_archive_plan, disk_begin_upload, disk_do_action, disk_issue_download,
    disk_list_media, disk_publish_item, disk_rename_folder, disk_stage,
};
use crate::disk_requests::{
    disk_account_auth, disk_account_row, disk_account_rows, disk_check_status, disk_credentials,
    disk_member, disk_path, disk_remove_account, disk_validate_connection,
};
use crate::disk_resources::disk_resource_properties;
use crate::disk_transfers::{disk_accounts, disk_settings};
use crate::transfer_settings::{disk_download_source, disk_select};
use crate::webdav::disk_url;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

#[pyfunction]
fn disk_require_member(request: &Obj<'_>) -> PyResult<i64> {
    let py = request.py();
    disk_member(
        request,
        &py.import("access")?.getattr("in_system_group")?,
        &py.import("yandex_disk")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn disk_user_accounts(py: Python<'_>, uid: i64) -> PyResult<Obj<'_>> {
    disk_account_rows(&db(py)?, uid)
}

#[pyfunction]
fn disk_user_account<'py>(uid: i64, account_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = account_id.py();
    disk_account_row(&db(py)?, uid, account_id, &py.None().into_bound(py))
}

#[pyfunction]
fn disk_require_account<'py>(uid: i64, account_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = account_id.py();
    disk_account_row(
        &db(py)?,
        uid,
        account_id,
        &py.import("yandex_disk")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn disk_user_credentials<'py>(blob: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = blob.py();
    let app = py.import("yandex_disk")?;
    disk_credentials(
        blob,
        &py.import("security")?.getattr("decrypt")?,
        &app.getattr("Credentials")?.getattr("model_validate_json")?,
        &app.getattr("InvalidToken")?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,*,media=false))]
fn disk_list_accounts<'py>(uid: &Obj<'py>, media: bool) -> PyResult<List<'py>> {
    let app = uid.py().import("yandex_disk")?;
    disk_accounts(
        &app.call_method1("account_rows", (uid,))?,
        &app.getattr("credentials")?,
        &app.getattr("connection_id")?,
        media,
    )
}

#[pyfunction]
fn disk_account_settings<'py>(request: &Obj<'py>, media: bool) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("yandex_disk")?;
    let uid = app.call_method1("member", (request,))?;
    let accounts = app.call_method("accounts", (uid,), Some(&obj!(py,"media"=>media)))?;
    let maximum = if media {
        app.getattr("UPLOAD_MAX")?
    } else {
        py.None().into_bound(py)
    };
    disk_settings(accounts.cast()?, &maximum)
}

#[pyfunction]
fn disk_remove_first(request: &Obj<'_>) -> PyResult<()> {
    let app = request.py().import("yandex_disk")?;
    let uid = app.call_method1("member", (request,))?;
    let rows = app.call_method1("account_rows", (&uid,))?;
    if let Some(first) = rows.try_iter()?.next() {
        app.call_method1("remove_account", (uid, first?.get_item("id")?))?;
    }
    Ok(())
}

#[pyfunction]
fn disk_delete_account(uid: i64, account_id: &Obj<'_>) -> PyResult<()> {
    let py = account_id.py();
    disk_remove_account(
        &db(py)?,
        uid,
        account_id,
        &py.import("yandex_disk")?.getattr("HTTPException")?,
    )
}

fn path_checked<'py>(
    parent: &Obj<'py>,
    name: &Obj<'py>,
    empty: bool,
) -> PyResult<Bound<'py, PyTuple>> {
    let app = parent.py().import("yandex_disk")?;
    disk_path(
        parent,
        name,
        empty,
        app.getattr("PATH_MAX")?.extract()?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
#[pyo3(signature=(path,*,empty=true))]
fn disk_path_parts<'py>(path: &Obj<'py>, empty: bool) -> PyResult<Bound<'py, PyTuple>> {
    let py = path.py();
    path_checked(&py.None().into_bound(py), path, empty)
}

#[pyfunction]
fn disk_child_path<'py>(parent: &Obj<'py>, name: &Obj<'py>) -> PyResult<Bound<'py, PyTuple>> {
    path_checked(parent, name, false)
}

#[pyfunction]
#[pyo3(signature=(parts,*,folder=false))]
fn disk_url_path(parts: Vec<String>, folder: bool) -> String {
    disk_url(parts, folder)
}

#[pyfunction]
fn disk_changed(py: Python<'_>) -> PyResult<()> {
    py.import("yandex_disk")?.call_method1(
        "fail",
        (
            409,
            "yandex_disk_changed",
            "Подключение Яндекс Диска изменилось. Обновите список папок",
        ),
    )?;
    Ok(())
}

#[pyfunction]
fn disk_authorize_account<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = row.py();
    let app = py.import("yandex_disk")?;
    disk_account_auth(
        row,
        &app.getattr("credentials")?,
        &py.import("httpx")?.getattr("BasicAuth")?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn disk_selected_connection<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = request.py().import("yandex_disk")?;
    let uid = app.call_method1("member", (request,))?;
    let rows = app.call_method1("account_rows", (uid,))?;
    let fingerprint = request
        .getattr("headers")?
        .call_method1("get", ("x-studio-disk-connection",))?;
    disk_select(
        &rows,
        &fingerprint,
        &app.getattr("account_auth")?,
        &app.getattr("connection_changed")?,
        &app.getattr("fail")?,
    )
}

#[pyfunction]
fn disk_check_connection(request: &Obj<'_>, row: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let app = py.import("yandex_disk")?;
    disk_validate_connection(
        request,
        row,
        &py.import("auth")?.getattr("recheck")?,
        &py.import("lock_policy")?.getattr("stream_live")?,
        &app.getattr("member")?,
        &app.getattr("account_row")?,
        &app.getattr("connection_changed")?,
    )
}

#[pyfunction]
fn disk_require_status(py: Python<'_>, status: u16, expected: Vec<u16>) -> PyResult<()> {
    disk_check_status(
        status,
        expected,
        &py.import("yandex_disk")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn disk_read_properties(authn: Value, parts: Vec<String>, depth: usize, folder: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("yandex_disk")?;
            let (path, content, headers) = disk_resource_properties(
                parts,
                folder,
                depth,
                &app.getattr("LIST_PROPERTIES")?,
                &app.getattr("PROPERTIES")?,
            )?;
            let options = obj!(py,"xml"=>true,"content"=>content,"headers"=>headers);
            app.call_method("dav", (authn, "PROPFIND", path), Some(&options))
        })
        .await
    })
}

fn with_body(request: Value, model: &'static str, action: fn(Value, Value) -> Task) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                let app = py.import("yandex_disk")?;
                let class = app.getattr(model)?;
                if model == "Downloads" {
                    app.call_method1("read_model", (&request, class, 64 * 1024))
                } else {
                    app.call_method1("read_model", (&request, class))
                }
            })
            .await?;
        io.wait(|py| {
            py.import("studio_native")?
                .call_method1("execute", (action(request, body),))
        })
        .await
    })
}

#[pyfunction]
fn disk_action_input(request: Value) -> Task {
    with_body(request, "DiskAction", disk_do_action)
}

#[pyfunction]
fn disk_selection_input(request: Value) -> Task {
    with_body(request, "MediaSelection", disk_list_media)
}

#[pyfunction]
fn disk_download_input(request: Value) -> Task {
    with_body(request, "Downloads", disk_issue_download)
}

#[pyfunction]
fn disk_link_input(request: Value) -> Task {
    with_body(request, "PublishItem", disk_publish_item)
}

#[pyfunction]
fn disk_folder_input(request: Value) -> Task {
    with_body(request, "NewFolder", disk_add_folder)
}

#[pyfunction]
fn disk_rename_input(request: Value) -> Task {
    with_body(request, "RenameFolder", disk_rename_folder)
}

#[pyfunction]
fn disk_prepare_tree(
    py: Python<'_>,
    request: Value,
    row: Value,
    authn: Value,
    parent: Value,
    items: Py<PyList>,
) -> PyResult<Task> {
    let app = py.import("yandex_disk")?;
    let limits = (
        app.getattr("ARCHIVE_ITEMS")?.extract()?,
        app.getattr("ARCHIVE_DEPTH")?.extract()?,
        app.getattr("ARCHIVE_BYTES")?.extract()?,
        app.getattr("PATH_MAX")?.extract()?,
    );
    Ok(disk_archive_plan(
        (request, row, authn),
        parent,
        items,
        limits,
        app.getattr("listing")?.unbind(),
        app.getattr("fail")?.unbind(),
    ))
}

#[pyfunction]
fn disk_prepare_tree_timed(
    request: Value,
    row: Value,
    authn: Value,
    parent: Value,
    items: Value,
) -> Task {
    Task::new(move |io| async move {
        let prepared = io
            .wait(|py| {
                let timeout = py.import("asyncio")?.call_method1("timeout", (120,))?;
                let build = py.import("yandex_disk")?.getattr("_archive_plan")?;
                py.import("studio_native")?.call_method1(
                    "scoped",
                    (timeout, build, request, row, authn, parent, items),
                )
            })
            .await;
        Python::attach(|py| match prepared {
            Err(err) if err.is_instance_of::<PyTimeoutError>(py) => py
                .import("yandex_disk")?
                .call_method1(
                    "fail",
                    (
                        504,
                        "yandex_disk_timeout",
                        "Подготовка архива заняла слишком много времени",
                    ),
                )
                .map(Bound::unbind),
            result => result,
        })
    })
}

#[pyfunction]
#[pyo3(signature=(request,token,*,status=false))]
fn disk_load_download<'py>(
    request: &Obj<'py>,
    token: &Obj<'py>,
    status: bool,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("yandex_disk")?;
    let uid = app.call_method1("member", (request,))?;
    let now = py.import("clock")?.call_method0("NOW")?.extract()?;
    let lifetime = py.import("media")?.getattr("ARCHIVE_TTL_SEC")?.extract()?;
    let hooks = (
        app.getattr("require_account")?,
        app.getattr("connection_changed")?,
        app.getattr("fail")?,
    );
    disk_download_source(
        app.getattr("DOWNLOADS")?.cast()?,
        token,
        &uid,
        now,
        lifetime,
        status,
        hooks,
    )
}

#[pyfunction]
fn disk_load_status<'py>(request: &Obj<'py>, token: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let pair = py.import("yandex_disk")?.call_method(
        "_download",
        (request, token),
        Some(&obj!(py,"status"=>true)),
    )?;
    pair.get_item(0)?.call_method0("response")
}

#[pyfunction]
fn disk_stage_body(request: &Obj<'_>, stream: Value) -> PyResult<Task> {
    let py = request.py();
    let app = py.import("yandex_disk")?;
    let limits = (
        app.getattr("UPLOAD_MAX")?.extract()?,
        py.import("media_spool")?.getattr("DISK_FLOOR")?.extract()?,
    );
    let input = py
        .import("builtins")?
        .call_method1("aiter", (request.call_method0("stream")?,))?;
    let folder = py.import("state")?.getattr("CFG")?.getattr("tmp_dir")?;
    Ok(disk_stage(
        input.unbind(),
        stream,
        limits,
        folder.unbind(),
        py.import("shutil")?.getattr("disk_usage")?.unbind(),
        app.getattr("fail")?.unbind(),
    ))
}

#[pyclass(module = "studio_native._core")]
struct DiskUploadSlot {
    uid: i64,
    uploads: Option<Py<PySet>>,
}

#[pymethods]
impl DiskUploadSlot {
    #[new]
    fn new(uid: i64) -> Self {
        Self { uid, uploads: None }
    }

    fn __enter__(&mut self, py: Python<'_>) -> PyResult<()> {
        let app = py.import("yandex_disk")?;
        let slots = app.getattr("UPLOADS")?.cast_into::<PySet>()?;
        disk_begin_upload(&slots, self.uid, &app.getattr("fail")?)?;
        self.uploads = Some(slots.unbind());
        Ok(())
    }

    fn __exit__(
        &mut self,
        py: Python<'_>,
        _ty: &Obj<'_>,
        _error: &Obj<'_>,
        _tb: &Obj<'_>,
    ) -> PyResult<()> {
        if let Some(slots) = self.uploads.take() {
            slots.bind(py).discard(self.uid)?;
        }
        Ok(())
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<DiskUploadSlot>()?;
    m.add_function(wrap_pyfunction!(disk_require_member, m)?)?;
    m.add_function(wrap_pyfunction!(disk_user_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(disk_user_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_require_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_user_credentials, m)?)?;
    m.add_function(wrap_pyfunction!(disk_list_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_settings, m)?)?;
    m.add_function(wrap_pyfunction!(disk_remove_first, m)?)?;
    m.add_function(wrap_pyfunction!(disk_delete_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_path_parts, m)?)?;
    m.add_function(wrap_pyfunction!(disk_child_path, m)?)?;
    m.add_function(wrap_pyfunction!(disk_url_path, m)?)?;
    m.add_function(wrap_pyfunction!(disk_changed, m)?)?;
    m.add_function(wrap_pyfunction!(disk_authorize_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_selected_connection, m)?)?;
    m.add_function(wrap_pyfunction!(disk_check_connection, m)?)?;
    m.add_function(wrap_pyfunction!(disk_require_status, m)?)?;
    m.add_function(wrap_pyfunction!(disk_read_properties, m)?)?;
    m.add_function(wrap_pyfunction!(disk_action_input, m)?)?;
    m.add_function(wrap_pyfunction!(disk_selection_input, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_input, m)?)?;
    m.add_function(wrap_pyfunction!(disk_link_input, m)?)?;
    m.add_function(wrap_pyfunction!(disk_folder_input, m)?)?;
    m.add_function(wrap_pyfunction!(disk_rename_input, m)?)?;
    m.add_function(wrap_pyfunction!(disk_prepare_tree, m)?)?;
    m.add_function(wrap_pyfunction!(disk_prepare_tree_timed, m)?)?;
    m.add_function(wrap_pyfunction!(disk_load_download, m)?)?;
    m.add_function(wrap_pyfunction!(disk_load_status, m)?)?;
    m.add_function(wrap_pyfunction!(disk_stage_body, m)?)
}
