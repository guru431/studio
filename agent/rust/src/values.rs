//! Общие операции с объектами CPython на границе протокола.
use pyo3::prelude::*;
use pyo3::types::PyDict;

macro_rules! row {
    ($py:expr, $($key:literal => $value:expr),+ $(,)?) => {{
        let d = PyDict::new($py);
        $(d.set_item($key, $value)?;)+
        d
    }};
}

pub(crate) fn field<'py>(row: &Bound<'py, PyDict>, key: &str) -> PyResult<Bound<'py, PyAny>> {
    Ok(row
        .get_item(key)?
        .unwrap_or_else(|| row.py().None().into_bound(row.py())))
}

pub(crate) fn get<'py>(row: &Bound<'py, PyAny>, key: &str) -> PyResult<Bound<'py, PyAny>> {
    match row.cast::<PyDict>() {
        Ok(dict) => field(dict, key),
        Err(_) => Ok(row.py().None().into_bound(row.py())),
    }
}

// Из установленной копии пакет импортируется как studio_agent, в серверных
// проверках зеркал — как agent.studio_agent. У них разные классы Refused.
pub(crate) fn agent_module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let modules = py.import("sys")?.getattr("modules")?;
    let package = if modules.contains("studio_agent.native")? {
        "studio_agent"
    } else {
        "agent.studio_agent"
    };
    py.import(format!("{package}.{name}"))
}

pub(crate) fn refused(py: Python<'_>, code: &str, msg: &str) -> PyErr {
    match agent_module(py, "errors").and_then(|m| m.call_method1("Refused", (code, msg))) {
        Ok(error) => PyErr::from_value(error),
        Err(error) => error,
    }
}
