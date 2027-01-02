//! Сводки самопроверки и очистка выдаваемого хвоста журнала.
use crate::values::get;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use regex::Regex;
use std::sync::LazyLock;

static PATH: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
    r"(?:[A-Za-z]:[\\/]|\\\\[^\\\s]|~[\\/]|/(?:home|Users|root|tmp|var|opt|mnt|media|srv|private|Volumes|etc|usr|run)/)"
).unwrap()
});
static VERSION: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\d{1,6}(?:\.\d{1,6}){1,3}").unwrap());

fn mask(line: &str, replace: &str, limit: usize) -> String {
    let mut clean: String = line
        .chars()
        .filter(|&c| (c >= ' ' && c != '\u{7f}') || c == '\t')
        .collect();
    if let Some(found) = PATH.find(&clean) {
        clean.truncate(found.start());
        clean.push_str(replace);
    }
    clean.chars().take(limit).collect()
}

#[pyfunction]
fn log_tail(lines: Vec<String>, replace: &str, limit: usize) -> Vec<String> {
    lines
        .iter()
        .map(|line| mask(line, replace, limit))
        .collect()
}

#[pyfunction]
fn check_version(text: &Bound<'_, PyAny>) -> Option<String> {
    let s = text.cast::<PyString>().ok()?.to_string_lossy();
    VERSION.find(&s).map(|m| m.as_str().to_owned())
}

#[pyfunction]
fn check_helper<'py>(
    engine: &str,
    agent: &Bound<'py, PyAny>,
    login: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = agent.py();
    let (ready, version, reason) = if engine == "claude" {
        (
            agent.getattr("models")?.is_truthy()?,
            check_version(&agent.getattr("cc_version")?),
            String::new(),
        )
    } else {
        let backend = agent.getattr(engine)?;
        let catalog = backend.getattr("catalog").ok().filter(|v| !v.is_none());
        let version = if let Some(c) = &catalog {
            check_version(&get(c, "version")?)
        } else {
            None
        };
        let reason = backend
            .getattr("unavailable")
            .and_then(|v| v.extract::<String>())
            .unwrap_or_default();
        (catalog.is_some(), version, reason)
    };
    if engine == "antigravity" && reason == "login" {
        return Ok(row!(py,"state"=>"warn","code"=>"login","version"=>version,"login"=>"no"));
    }
    let signed = if engine == "antigravity" && ready {
        PyString::new(py, "yes").into_any()
    } else {
        login.call1((engine,))?
    };
    let status = if !ready {
        row!(py,"state"=>"fail","code"=>if reason=="node"{"node"}else{"missing"})
    } else if signed.eq("no")? {
        row!(py,"state"=>"warn","code"=>"login")
    } else {
        row!(py,"state"=>"ok")
    };
    status.set_item("version", version)?;
    status.set_item("login", signed)?;
    Ok(status)
}

#[pyfunction]
fn check_projects(py: Python<'_>, readable: usize, total: usize) -> PyResult<Bound<'_, PyDict>> {
    let status = if total == 0 {
        row!(py,"state"=>"fail","code"=>"none")
    } else if readable == total {
        row!(py,"state"=>"ok")
    } else {
        row!(py,"state"=>if readable==0 {"fail"}else{"warn"},"code"=>"unreadable")
    };
    status.set_item("count", readable)?;
    status.set_item("total", total)?;
    Ok(status)
}

#[pyfunction]
fn check_link<'py>(state: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyDict>> {
    if state == "online" {
        return Ok(row!(state.py(),"state"=>"ok"));
    }
    let code: String = state
        .to_string_lossy()
        .chars()
        .filter(|c| c.is_ascii_lowercase() || *c == '_')
        .take(24)
        .collect();
    Ok(row!(state.py(),"state"=>"fail","code"=>if code.is_empty(){"error"}else{&code}))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(log_tail, m)?)?;
    m.add_function(wrap_pyfunction!(check_version, m)?)?;
    m.add_function(wrap_pyfunction!(check_helper, m)?)?;
    m.add_function(wrap_pyfunction!(check_projects, m)?)?;
    m.add_function(wrap_pyfunction!(check_link, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strip_controls_before_path_matching() {
        assert_eq!(mask("id\t1 C:\0\\private", "<path>", 200), "id\t1 <path>");
        assert_eq!(mask("id\t1 /home/a/b", "<path>", 200), "id\t1 <path>");
        assert_eq!(mask("ж😀жж", "<path>", 2), "ж😀");
        assert_eq!(mask(r"\\host\data", "<path>", 100), "<path>");
    }
}
