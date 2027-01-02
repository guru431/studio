//! Упорядочение локальных установок. Сопоставление путей выполняем по
//! правилам текущей ОС, сохраняя исходные имена и порядок поиска.
use super::Value;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn cli_files<'py>(paths: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = paths.py();
    let found = PyDict::new(py);
    for path in paths.try_iter()? {
        let path = path?;
        let inspect = || -> PyResult<()> {
            if path.call_method0("is_absolute")?.is_truthy()?
                && path.call_method0("is_file")?.is_truthy()?
            {
                let key = path.call_method0("resolve")?;
                if !found.contains(&key)? {
                    found.set_item(key, &path)?;
                }
            }
            Ok(())
        };
        if let Err(error) = inspect()
            && !error.is_instance_of::<PyOSError>(py)
        {
            return Err(error);
        }
    }
    Ok(found.values())
}

#[pyfunction]
fn cli_matches<'py>(root: &Value<'py>, patterns: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = root.py();
    let found = PyList::empty(py);
    if !root.call_method0("is_absolute")?.is_truthy()? {
        return Ok(found);
    }
    for pattern in patterns.try_iter()? {
        for path in root.call_method1("glob", (pattern?,))?.try_iter()? {
            let path = path?;
            match path.call_method0("stat") {
                Ok(info) => found.append((info.getattr("st_mtime_ns")?, path))?,
                Err(error) if error.is_instance_of::<PyOSError>(py) => continue,
                Err(error) => return Err(error),
            }
        }
    }
    found.sort()?;
    let paths = PyList::empty(py);
    for index in (0..found.len()).rev() {
        paths.append(found.get_item(index)?.get_item(1)?)?;
    }
    cli_files(&paths)
}

#[pyfunction]
fn cli_npm_roots<'py>(
    launchers: &Value<'py>,
    windows: bool,
    prefix: &Value<'py>,
    appdata: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = launchers.py();
    let path = py.import("pathlib")?.getattr("Path")?;
    let suffix = if windows {
        "node_modules"
    } else {
        "lib/node_modules"
    };
    let roots = PyDict::new(py);
    let add = |base: &Value<'py>| -> PyResult<()> {
        if base.call_method0("is_absolute")?.is_truthy()? {
            roots.set_item(base.call_method1("joinpath", (suffix,))?, py.None())?;
        }
        Ok(())
    };
    for launcher in launchers.try_iter()? {
        let parent = launcher?.getattr("parent")?;
        if windows {
            add(&parent)?;
        } else {
            add(&parent.getattr("parent")?)?;
        }
    }
    if prefix.is_truthy()? {
        add(&path.call1((prefix,))?)?;
    }
    if windows && appdata.is_truthy()? {
        add(&path.call1((appdata,))?.call_method1("joinpath", ("npm",))?)?;
    }
    Ok(roots.keys())
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(cli_files, module)?)?;
    module.add_function(wrap_pyfunction!(cli_matches, module)?)?;
    module.add_function(wrap_pyfunction!(cli_npm_roots, module)?)
}
