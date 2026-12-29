//! Чтение индекса, выбор элементов медиатеки и проверка результатов в пуле файловых операций.
use crate::{
    library::library_sources,
    library_publication::library_folder,
    media_control::media_previews,
    media_requests::workbench_file_response,
    media_staging::{library_zip, media_result_headers},
    media_workbench::library_source_list,
    sqlite::Obj,
    workbench_upload::{media_selection_paths, media_verify_outputs},
};
use pyo3::exceptions::{PyFileNotFoundError, PyKeyError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type File<'py> = (Obj<'py>, u64, D<'py>);

fn not_found<T>(app: &Obj<'_>, folder: bool) -> PyResult<T> {
    let message = if folder {
        "Папка не найдена"
    } else {
        "Файл не найден"
    };
    let detail = obj!(app.py(),"code"=>"not_found","message"=>message);
    Err(PyErr::from_value(
        app.call_method1("HTTPException", (404, detail))?,
    ))
}

#[pyfunction]
fn library_browse<'py>(
    root: &Obj<'py>,
    uid: i64,
    parent: &Obj<'py>,
    source: &Obj<'py>,
) -> PyResult<D<'py>> {
    let py = root.py();
    let app = py.import("media_workbench")?;
    let library = app.getattr("library")?;
    let spool = app.getattr("spool")?;
    let browse = || -> PyResult<D<'py>> {
        let entries = library
            .call_method1("read", (root, uid))?
            .cast_into::<PyDict>()?;
        if source.is_truthy()? {
            let files = library_sources(py, &entries, source)?;
            return match library_source_list(&files, app.getattr("SOURCE_MAX")?.extract()?) {
                Err(err) if err.is_instance_of::<PyValueError>(py) => {
                    let args = err.value(py).getattr("args")?;
                    app.call_method1("fail", args.cast::<PyTuple>()?)?;
                    Err(err)
                }
                other => other,
            };
        }
        let legacy = library.call_method1("directory", (root, uid))?;
        let data = library_folder(
            &entries,
            parent,
            &legacy,
            spool.getattr("LIBRARY_MAX")?.extract()?,
        )?;
        media_previews(
            data.as_any().get_item("items")?.cast()?,
            app.getattr("LIBRARY_PREVIEW_TYPES")?.cast()?,
        )?;
        let disk = app
            .getattr("shutil")?
            .call_method1("disk_usage", (spool.call_method1("storage", (root,))?,))?;
        data.set_item("disk_free", disk.getattr("free")?)?;
        data.set_item("disk_floor", spool.getattr("DISK_FLOOR")?)?;
        Ok(data)
    };
    match browse() {
        Err(err) if err.is_instance_of::<PyKeyError>(py) => not_found(&app, true),
        other => other,
    }
}

#[pyfunction]
fn library_change_request<'py>(
    root: &Obj<'py>,
    uid: i64,
    body: &Obj<'py>,
    name: &Obj<'py>,
) -> PyResult<D<'py>> {
    let py = root.py();
    let app = py.import("media_workbench")?;
    let library = app.getattr("library")?;
    let fields = (
        root,
        uid,
        body.getattr("action")?,
        body.getattr("ids")?,
        body.getattr("parent")?,
        name,
    );
    match library.call_method1("change", fields) {
        Err(err) if err.is_instance_of::<PyKeyError>(py) => not_found(&app, false),
        Err(err) if err.is_instance(py, &library.getattr("Conflict")?) => {
            let detail = obj!(py,"code"=>"media_conflict","message"=>"Проверьте папку назначения и совпадения имён");
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (409, detail))?,
            ))
        }
        other => Ok(obj!(py,"id"=>other?)),
    }
}

#[pyfunction]
fn library_zip_request<'py>(root: &Obj<'py>, uid: &Obj<'py>, ids: &Obj<'py>) -> PyResult<L<'py>> {
    let py = root.py();
    let app = py.import("media_workbench")?;
    let library = app.getattr("library")?;
    let select = || {
        let entries = library.call_method1("read", (root, uid))?;
        library_zip(
            entries.cast()?,
            ids,
            root,
            uid,
            &library.getattr("file_path")?,
        )
    };
    match select() {
        Err(err)
            if err.is_instance_of::<PyKeyError>(py) || err.is_instance_of::<PyValueError>(py) =>
        {
            not_found(&app, false)
        }
        other => other,
    }
}

#[pyfunction]
fn library_asset_request<'py>(
    root: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
    preview: bool,
) -> PyResult<(Obj<'py>, Option<D<'py>>)> {
    let py = root.py();
    let app = py.import("media_workbench")?;
    let (target, name): (Obj, String) = match app
        .getattr("library")?
        .call_method1("asset", (root, uid, id))
    {
        Err(err) if err.is_instance_of::<PyKeyError>(py) => return not_found(&app, false),
        other => other?.extract()?,
    };
    let fields = workbench_file_response(
        &name,
        preview,
        app.getattr("LIBRARY_PREVIEW_TYPES")?.cast()?,
        &app.getattr("fail")?,
    )?;
    Ok((target, fields))
}

#[pyfunction]
fn workbench_result_archive<'py>(
    path: &Obj<'py>,
    job: &Obj<'py>,
    names: &L<'py>,
    changed: bool,
) -> PyResult<L<'py>> {
    let py = path.py();
    let app = py.import("media_workbench")?;
    let spool = app.getattr("spool")?;
    let library = app.getattr("library")?;
    let changes = if changed {
        let file = path.call_method1("joinpath", ("changes.json",))?;
        spool
            .call_method1("read", (file, PyList::empty(py)))?
            .cast_into::<PyList>()?
    } else {
        PyList::empty(py)
    };
    let file = path.call_method1("joinpath", ("assets.json",))?;
    let assets = spool
        .call_method1("read", (file,))?
        .extract::<Option<L>>()?;
    let indexed = if assets.is_some() {
        Some(
            library
                .call_method1("read", (path.getattr("parent")?, job.get_item("owner")?))?
                .cast_into::<PyDict>()?,
        )
    } else {
        None
    };
    let entries = media_selection_paths(
        names,
        &changes,
        assets.as_ref(),
        indexed.as_ref(),
        job,
        path,
        (
            app.getattr("_output_file")?,
            library.getattr("file_path")?,
            app.getattr("HTTPException")?,
        ),
    )?;
    if !media_verify_outputs(&entries)? {
        app.call_method1("fail", (409, "missing", "Файл результата уже недоступен"))?;
    }
    Ok(entries)
}

#[pyfunction]
fn workbench_result_file<'py>(
    path: &Obj<'py>,
    names: &Obj<'py>,
    index: &Obj<'py>,
) -> PyResult<File<'py>> {
    let py = path.py();
    let app = py.import("media_workbench")?;
    let (target, name): (Obj, String) = app
        .call_method1("result_asset", (path, names, index))?
        .extract()?;
    // fstat после открытия без перехода по ссылкам. Поток диапазона открывает файл с той же проверкой.
    let stream = app
        .getattr("spool")?
        .call_method1("open_regular", (&target,))?;
    let size = (|| -> PyResult<u64> {
        let fd = stream.call_method0("fileno")?;
        app.getattr("os")?
            .call_method1("fstat", (fd,))?
            .getattr("st_size")?
            .extract()
    })();
    stream.call_method0("close")?;
    Ok((target, size?, media_result_headers(py, &name, false)?))
}

#[pyfunction]
fn disk_export_file<'py>(root: &Obj<'py>, uid: i64, id: &Obj<'py>) -> PyResult<(Obj<'py>, u64)> {
    let py = root.py();
    let app = py.import("yandex_disk")?;
    let locate = || -> PyResult<(Obj<'py>, u64)> {
        let asset = app
            .getattr("media_library")?
            .call_method1("asset", (root, uid, id))?;
        let file = asset.get_item(0)?;
        let size = file.call_method0("stat")?.getattr("st_size")?.extract()?;
        Ok((file, size))
    };
    match locate() {
        Err(e)
            if e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyFileNotFoundError>(py) =>
        {
            not_found(&app, false)
        }
        Err(e) if e.is_instance_of::<PyOSError>(py) => Err(PyErr::from_value(app.call_method1(
            "HTTPException",
            (503, app.getattr("forms")?.getattr("STORAGE")?),
        )?)),
        other => other,
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_browse, m)?)?;
    m.add_function(wrap_pyfunction!(library_change_request, m)?)?;
    m.add_function(wrap_pyfunction!(library_zip_request, m)?)?;
    m.add_function(wrap_pyfunction!(library_asset_request, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_result_archive, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_result_file, m)?)?;
    m.add_function(wrap_pyfunction!(disk_export_file, m)?)?;
    Ok(())
}
