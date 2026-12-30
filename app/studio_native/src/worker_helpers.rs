//! Изолированные помощники. Рабочие файлы открываются только после установки ограничений.
use crate::{
    agent_json::{json_bytes, json_decode},
    lookup_requests::media_metadata,
    media_extraction::media_extract,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::path::PathBuf;

const METADATA_MAX: usize = 16 << 20;

// Вывод bsdtar читается как поток, без распаковки утилитой на диск. При отказе
// чтения завершаем производителя до ожидания, чтобы он не завис на записи в pipe.
fn helper_output<'py, T>(
    subprocess: &Obj<'py>,
    argv: &Bound<'py, PyList>,
    stdin: &Obj<'py>,
    consume: impl FnOnce(&Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = argv.py();
    let options = obj!(py, "stdin"=>stdin, "stdout"=>subprocess.getattr("PIPE")?,
        "stderr"=>subprocess.getattr("DEVNULL")?);
    let context = subprocess.call_method("Popen", (argv,), Some(&options))?;
    let proc = context.call_method0("__enter__")?;
    let mut result = proc.getattr("stdout").and_then(|stream| consume(&stream));
    if result.is_err() {
        let _ = proc.call_method0("kill");
    } else {
        match proc.call_method0("wait").and_then(|code| code.is_truthy()) {
            Ok(false) => (),
            Ok(true) => result = Err(PyValueError::new_err(())),
            Err(e) => result = Err(e),
        }
    }
    context.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    result
}

#[pyfunction]
fn worker_metadata_summary<'py>(data: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    if !data.is_instance_of::<PyDict>() {
        return Err(PyValueError::new_err(()));
    }
    media_metadata(data)
}

#[pyfunction]
fn worker_read_metadata(
    binary: &Obj<'_>,
    proxy: &Obj<'_>,
    target: PathBuf,
    subprocess: &Obj<'_>,
) -> PyResult<()> {
    let py = binary.py();
    let args = PyList::new(py, [binary])?;
    for option in [
        "--ignore-config",
        "--no-cache-dir",
        "--no-playlist",
        "--proxy",
    ] {
        args.append(option)?;
    }
    args.append(proxy)?;
    for option in ["--batch-file", "-", "--skip-download", "-J"] {
        args.append(option)?;
    }
    let source = py
        .import("builtins")?
        .call_method1("open", ("source.url", "rb"))?;
    let result = helper_output(subprocess, &args, &source, |stream| {
        let raw = stream.call_method1("read", (METADATA_MAX + 1,))?;
        if raw.len()? > METADATA_MAX {
            return Err(PyValueError::new_err(()));
        }
        Ok(raw)
    });
    source.call_method0("close")?;
    let summary = worker_metadata_summary(&json_decode(&result?)?)?;
    let encoded = json_bytes(&summary, true, false, None, true)?;
    let bytes = encoded.as_bytes();
    py.detach(|| std::fs::write(target, bytes))?;
    Ok(())
}

#[pyfunction]
fn worker_unpack<'py>(
    source: &Obj<'py>,
    destination: &Obj<'py>,
    limits: (usize, u64, u64),
    adapters: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (zip, tar, proc, disk) = adapters;
    let py = source.py();
    let extract = |archive: Obj<'py>, zipped| {
        let result = media_extract(&archive, zipped, destination, limits, &disk);
        archive.call_method0("close")?;
        result
    };
    let streamed = |stream: &Obj<'py>| {
        let opts = obj!(py, "fileobj"=>stream, "mode"=>"r|*");
        extract(tar.call((), Some(&opts))?, false)
    };
    match source
        .getattr("suffix")?
        .extract::<&str>()?
        .to_ascii_lowercase()
        .as_str()
    {
        ".zip" => extract(zip.call1((source,))?, true),
        ".7z" => {
            let args = PyList::new(py, ["/usr/bin/bsdtar", "-cf", "-", "--format=pax"])?;
            args.append("@".into_pyobject(py)?.add(source.str()?)?)?;
            helper_output(&proc, &args, &proc.getattr("DEVNULL")?, |stream| {
                streamed(stream)?;
                // После нулевых блоков в конце TAR возможна добивка.
                while stream.call_method1("read", (65536,))?.is_truthy()? {}
                Ok(())
            })
        }
        _ => {
            let stream = source.call_method1("open", ("rb",))?;
            let result = streamed(&stream);
            stream.call_method0("close")?;
            result
        }
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_metadata_summary, m)?)?;
    m.add_function(wrap_pyfunction!(worker_read_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(worker_unpack, m)?)?;
    Ok(())
}
