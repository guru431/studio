//! Порядок применения Linux-ограничений воркера. Низкоуровневые структуры ABI
//! и вызовы libc и libseccomp доступны через ctypes платформенного адаптера.
use crate::{document_conversion::document_child_request, sqlite::Obj};
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

const CREATE_RULESET: u32 = 444;
const ADD_RULE: u32 = 445;
const RESTRICT_SELF: u32 = 446;
const PATH_BENEATH: u32 = 1;
const PR_SET_NO_NEW_PRIVS: u32 = 38;
const SCMP_ACT_ERRNO: u32 = 0x0005_0000;

#[pyfunction]
fn worker_filter_sockets(
    api: &Obj<'_>,
    context: &Obj<'_>,
    rule: &Obj<'_>,
    denied: u16,
) -> PyResult<()> {
    if !context.is_truthy()? {
        return Err(PyOSError::new_err("seccomp init"));
    }
    let result = (|| {
        let count = u32::from(!rule.is_none());
        for syscall in [b"socket".as_slice(), b"socketpair"] {
            let name = PyBytes::new(api.py(), syscall);
            let number: i32 = api
                .call_method1("seccomp_syscall_resolve_name", (name,))?
                .extract()?;
            if number < 0
                || api
                    .call_method1(
                        "seccomp_rule_add_array",
                        (
                            context,
                            SCMP_ACT_ERRNO | u32::from(denied),
                            number,
                            count,
                            rule,
                        ),
                    )?
                    .extract::<i32>()?
                    < 0
            {
                return Err(PyOSError::new_err("seccomp rule"));
            }
        }
        if api
            .call_method1("seccomp_load", (context,))?
            .extract::<i32>()?
            < 0
        {
            return Err(PyOSError::new_err("seccomp load"));
        }
        Ok(())
    })();
    api.call_method1("seccomp_release", (context,))?;
    result
}

fn apply_path(
    app: &Obj<'_>,
    library: &Obj<'_>,
    rules: &Obj<'_>,
    path: &Obj<'_>,
    rights: &Obj<'_>,
) -> PyResult<()> {
    if !path.call_method0("exists")?.is_truthy()? {
        return Ok(());
    }
    let os = app.getattr("os")?;
    let flags = os.getattr("O_PATH")?.bitor(os.getattr("O_CLOEXEC")?)?;
    let fd = os.call_method1("open", (path, flags))?;
    let result = (|| {
        let record = app.call_method1("PathRule", (rights, &fd))?;
        let pointer = app.getattr("ctypes")?.call_method1("byref", (record,))?;
        let added = library.call_method1("syscall", (ADD_RULE, rules, PATH_BENEATH, pointer, 0))?;
        app.call_method1("checked", (added,)).map(drop)
    })();
    os.call_method1("close", (fd,))?;
    result
}

#[pyfunction]
fn worker_restrict_paths(
    app: &Obj<'_>,
    work: &Obj<'_>,
    media: bool,
    office: bool,
    code: &Obj<'_>,
) -> PyResult<()> {
    let py = app.py();
    let library = app.call_method0("libc")?;
    let ctypes = app.getattr("ctypes")?;
    let mask = ctypes.call_method1("c_uint64", (app.getattr("IO")?,))?;
    let pointer = ctypes.call_method1("byref", (&mask,))?;
    let size = ctypes.call_method1("sizeof", (&mask,))?;
    let raw = library.call_method1("syscall", (CREATE_RULESET, pointer, size, 0))?;
    let rules = app.call_method1("checked", (raw,))?;
    let result = (|| {
        let params = obj!(py, "media_tools"=>media, "office"=>office, "document_code"=>code);
        let permissions = app.call_method("allowed_paths", (work,), Some(&params))?;
        for (path, rights) in permissions.cast::<PyDict>()? {
            apply_path(app, &library, &rules, &path, &rights)?;
        }
        let restricted = library.call_method1("prctl", (PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))?;
        app.call_method1("checked", (restricted,))?;
        if !media {
            app.call_method1("restrict_sockets", (office,))?;
        }
        let status = library.call_method1("syscall", (RESTRICT_SELF, &rules, 0))?;
        app.call_method1("checked", (status,)).map(drop)
    })();
    app.getattr("os")?.call_method1("close", (rules,))?;
    result
}

#[pyfunction]
fn document_process_main(code: &Obj<'_>, source: &Obj<'_>, output: &Obj<'_>) -> PyResult<()> {
    let py = code.py();
    if py.import("sys")?.getattr("platform")?.eq("linux")? {
        let resource = py.import("resource")?;
        let work = py.import("pathlib")?.getattr("Path")?.call_method0("cwd")?;
        let settings = obj!(py, "media_tools"=>false, "office"=>false, "document_code"=>code);
        py.import("media_sandbox")?
            .call_method("restrict", (work,), Some(&settings))?;
        let memory = 768 << 20;
        resource.call_method1(
            "setrlimit",
            (resource.getattr("RLIMIT_AS")?, (memory, memory)),
        )?;
        resource.call_method1("setrlimit", (resource.getattr("RLIMIT_CPU")?, (25, 30)))?;
    }
    // До всех ограничений не импортируем парсеры и не читаем содержимое запроса.
    let docs = py.import("documents")?;
    let response = py.import("starlette.responses")?.getattr("Response")?;
    let (header, data) = document_child_request(source, docs.as_any(), &response)?;
    output.call_method1("write", (PyBytes::new(py, &header),))?;
    output.call_method1("write", (data,))?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_filter_sockets, m)?)?;
    m.add_function(wrap_pyfunction!(worker_restrict_paths, m)?)?;
    m.add_function(wrap_pyfunction!(document_process_main, m)?)
}
