//! Профиль дочернего процесса, настройки маршрута и пути выдачи медиатеки.
use crate::library::library_selected;
use crate::media_index::{library_archive, library_change, media_disposition};
use crate::media_records::library_item;
use crate::media_retry::broker_route;
use crate::media_workbench::media_required_input;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn media_sandbox_rules<'py>(
    work: &Value<'py>,
    data: &Value<'py>,
    office: bool,
    document_code: &Value<'py>,
    prefix: &Value<'py>,
    rights: (u64, u64, u64, u64),
) -> PyResult<Dict<'py>> {
    let py = work.py();
    let path = py.import("pathlib")?.getattr("Path")?;
    let (read_file, read, write, work_files) = rights;
    let rules = PyDict::new(py);
    let add = |name: &str, bits: u64| rules.set_item(path.call1((name,))?, bits);
    add("/usr", read)?;
    add("/etc/fonts", read)?;
    add("/etc/ld.so.cache", read_file)?;
    add("/dev/null", read_file | write)?;
    add("/dev/urandom", read_file)?;
    if !data.is_none() {
        for (root, name, mask) in [
            (work, "run", work_files),
            (data, "output", work_files),
            (data, "home", work_files),
            (data, "inputs", read),
            (work, "config.ini", read_file),
            (work, "yt-dlp", read_file | 1),
        ] {
            rules.set_item(root.call_method1("joinpath", (name,))?, mask)?;
        }
        add("/opt/studio/video-tools", read)?;
        add("/opt/studio/vot", read)?;
        add("/etc/ssl", read)?;
        add("/dev/dri", read | write)?;
    } else {
        rules.set_item(work, work_files | if office { 1 << 9 } else { 0 })?;
        if !document_code.is_none() {
            rules.set_item(document_code, read)?;
            rules.set_item(path.call1((prefix,))?, read)?;
        }
        if office {
            // Реестр LibreOffice в Debian доступен по ссылке из /usr.
            add("/etc/libreoffice/registry/main.xcd", read_file)?;
        }
    }
    Ok(rules)
}

#[pyfunction]
pub(super) fn media_sandbox_command<'py>(
    argv: &List<'py>,
    library: u64,
    output: u64,
) -> PyResult<Option<Value<'py>>> {
    if argv.len() < 3 {
        return Ok(None);
    }
    let mode = argv.get_item(2)?;
    let office = mode.eq("--document")?;
    let media = !office && !mode.eq("--audio")?;
    let command = argv.get_slice(if media { 2 } else { 3 }, argv.len());
    if command.is_empty() {
        return Ok(None);
    }
    let limit = if media { library } else { output };
    Ok(Some(
        (argv.get_item(1)?, command, media, office, limit).into_bound_py_any(argv.py())?,
    ))
}

#[pyfunction]
pub(super) fn media_download_proxy<'py>(
    job: &Value<'py>,
    status: &Dict<'py>,
    configured: &Value<'py>,
    personal: &Value<'py>,
    unseal: &Value<'py>,
    proxy: &Value<'py>,
) -> PyResult<Value<'py>> {
    let mode = broker_route(job, status)?;
    let bad = || PyValueError::new_err("proxy settings");
    if mode.eq("configured")? {
        let target = configured.call0()?;
        return if target.is_none() {
            Err(bad())
        } else {
            Ok(target)
        };
    }
    let sealed = if mode.eq("personal")? {
        personal.call1((job.get_item("owner")?,))?
    } else if mode.eq("custom")? {
        job.call_method1("get", ("proxy_sealed", ""))?
            .call_method1("encode", ("ascii",))?
    } else {
        return Ok(PyString::new(job.py(), "").into_any());
    };
    if !sealed.is_truthy()? {
        return Err(bad());
    }
    let target = unseal.call1((sealed,))?;
    if !target.is_truthy()? {
        return Err(bad());
    }
    proxy.call1((target,))
}

#[pyfunction]
pub(super) fn media_ready(worker: &Dict<'_>, now: f64) -> PyResult<bool> {
    Ok(!worker.is_empty()
        && now - worker.as_any().get_item("seen")?.extract::<f64>()? <= 20.
        && worker.call_method1("get", ("ready",))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn media_owned(job: &Dict<'_>, policy: &Dict<'_>, uid: &Value<'_>) -> PyResult<bool> {
    let owner = job.call_method1("get", ("owner",))?;
    Ok(owner.eq(policy.call_method1("get", ("owner",))?)? && owner.eq(uid)?)
}

#[pyfunction]
pub(super) fn media_active<'py>(
    folders: &Value<'py>,
    status: &Value<'py>,
    active: &Value<'py>,
) -> PyResult<List<'py>> {
    let rows = PyList::empty(folders.py());
    for folder in folders.try_iter()? {
        let folder = folder?;
        let phase = status.call1((&folder,))?.call_method1("get", ("state",))?;
        if active.contains(&phase)? {
            rows.append((folder, phase))?;
        }
    }
    Ok(rows)
}

#[pyfunction]
fn media_job_list<'py>(
    folders: &Value<'py>,
    uid: &Value<'py>,
    read: &Value<'py>,
    purged: &Value<'py>,
    describe: &Value<'py>,
) -> PyResult<List<'py>> {
    owner_jobs(
        folders,
        uid,
        read,
        |folder| purged.call1((folder,))?.is_truthy(),
        describe,
    )
}

pub(super) fn owner_jobs<'py>(
    folders: &Value<'py>,
    uid: &Value<'py>,
    read: &Value<'py>,
    purged: impl Fn(&Value<'py>) -> PyResult<bool>,
    describe: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = folders.py();
    let rows = PyList::empty(py);
    for folder in folders.try_iter()? {
        let folder = folder?;
        let job = read.call1((
            folder.call_method1("joinpath", ("job.json",))?,
            PyDict::new(py),
        ))?;
        if job.call_method1("get", ("owner",))?.eq(uid)? && !purged(&folder)? {
            rows.append(describe.call1((folder, job))?)?;
        }
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn media_start_error(
    job: &Value<'_>,
    have_files: &Value<'_>,
    have_cookies: &Value<'_>,
) -> PyResult<Option<(u16, &'static str, &'static str)>> {
    Ok(match media_required_input(job)? {
        Some("files") if !have_files.call0()?.is_truthy()? => {
            Some((422, "media_input", "Загрузите исходные файлы"))
        }
        Some("cookies") if !have_cookies.call0()?.is_truthy()? => {
            Some((422, "media_input", "Загрузите файл cookies"))
        }
        _ => None,
    })
}

#[pyfunction]
pub(super) fn media_result_paths<'py>(
    selected: &List<'py>,
    job: &Value<'py>,
    path: &Value<'py>,
    local: &Value<'py>,
    asset: &Value<'py>,
    indexed: bool,
) -> PyResult<List<'py>> {
    let paths = PyList::empty(job.py());
    for item in selected {
        let name = item.get_item(0)?;
        let file = if indexed {
            asset.call1((
                path.getattr("parent")?,
                job.get_item("owner")?,
                item.get_item(1)?,
            ))?
        } else {
            local.call1((path, &name))?
        };
        paths.append((name, file, job.get_item("created")?))?;
    }
    Ok(paths)
}

#[pyfunction]
pub(super) fn media_result_headers<'py>(
    py: Python<'py>,
    name: &str,
    archive: bool,
) -> PyResult<Dict<'py>> {
    let headers = obj!(py,"Cache-Control"=>"private, no-store","X-Content-Type-Options"=>"nosniff");
    if !archive {
        headers.set_item("Accept-Ranges", "bytes")?;
    }
    headers.set_item("Content-Disposition", media_disposition(name))?;
    Ok(headers)
}

#[pyfunction]
pub(super) fn library_prefix(entries: &Dict<'_>, parent: &Value<'_>) -> PyResult<String> {
    if !parent.is_truthy()? {
        return Ok(String::new());
    }
    let item = library_item(entries, parent, true)?;
    Ok(format!("{}/", item.get_item("path")?.extract::<&str>()?))
}

fn selection<'py>(entries: &Dict<'py>, ids: &Value<'py>) -> PyResult<(Dict<'py>, String)> {
    let batch = library_selected(entries.py(), entries, ids.extract()?)?;
    let path = entries
        .as_any()
        .get_item(ids.get_item(0)?)?
        .get_item("path")?;
    let parent = path.extract::<&str>()?.rsplit_once('/').map_or("", |p| p.0);
    Ok((batch, parent.to_owned()))
}

#[pyfunction]
pub(super) fn library_edit<'py>(
    entries: &Dict<'py>,
    action: &str,
    ids: &Value<'py>,
    parent: &Value<'py>,
    name: &str,
    clock: &Value<'py>,
    create: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let prefix = library_prefix(entries, parent)?;
    let now = clock.call0()?;
    let (batch, old) = if action == "mkdir" {
        (None, String::new())
    } else {
        let (batch, old) = selection(entries, ids)?;
        (Some(batch), old)
    };
    library_change(
        entries,
        batch.as_ref(),
        action,
        parent.extract()?,
        &prefix,
        &old,
        name,
        &now,
        create,
    )
}

#[pyfunction]
pub(super) fn library_zip<'py>(
    entries: &Dict<'py>,
    ids: &Value<'py>,
    root: &Value<'py>,
    uid: &Value<'py>,
    file_path: &Value<'py>,
) -> PyResult<List<'py>> {
    let (batch, parent) = selection(entries, ids)?;
    let files = PyList::empty(entries.py());
    for item in library_archive(&batch, &parent)? {
        let id = item.get_item(1)?;
        let file = if id.is_none() {
            None
        } else {
            Some(file_path.call1((root, uid, id))?)
        };
        files.append((item.get_item(0)?, file, item.get_item(2)?))?;
    }
    Ok(files)
}

#[pyfunction]
fn library_create<'py>(
    entries: &Dict<'py>,
    ident: Value<'py>,
    name: &Value<'py>,
    size: &Value<'py>,
    created: &Value<'py>,
) -> PyResult<Value<'py>> {
    entries.set_item(
        &ident,
        obj!(entries.py(),"path"=>name,"size"=>size,"created"=>created),
    )?;
    Ok(ident)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_sandbox_rules, m)?)?;
    m.add_function(wrap_pyfunction!(media_sandbox_command, m)?)?;
    m.add_function(wrap_pyfunction!(media_download_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(media_ready, m)?)?;
    m.add_function(wrap_pyfunction!(media_owned, m)?)?;
    m.add_function(wrap_pyfunction!(media_active, m)?)?;
    m.add_function(wrap_pyfunction!(media_job_list, m)?)?;
    m.add_function(wrap_pyfunction!(media_start_error, m)?)?;
    m.add_function(wrap_pyfunction!(media_result_paths, m)?)?;
    m.add_function(wrap_pyfunction!(media_result_headers, m)?)?;
    m.add_function(wrap_pyfunction!(library_prefix, m)?)?;
    m.add_function(wrap_pyfunction!(library_edit, m)?)?;
    m.add_function(wrap_pyfunction!(library_zip, m)?)?;
    m.add_function(wrap_pyfunction!(library_create, m)?)?;
    Ok(())
}
