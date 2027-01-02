//! Привязка компьютера. Сеть и хранилище ключа остаются у адаптеров.
use crate::values::{field, get};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple};

#[pyfunction]
fn bridge_socket_url<'py>(
    url: &Bound<'py, PyAny>,
    path: &str,
    local: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = url.py();
    let parsed = py
        .import("urllib.parse")?
        .call_method1("urlsplit", (url,))?;
    let host = parsed.getattr("hostname")?;
    let authority = parsed.getattr("netloc")?;
    let bad = || PyValueError::new_err("адрес студии");
    if !host.is_truthy()?
        || authority.contains("@")?
        || !matches!(parsed.getattr("path")?.extract::<&str>(), Ok("" | "/"))
        || parsed.getattr("query")?.is_truthy()?
        || parsed.getattr("fragment")?.is_truthy()?
    {
        return Err(bad());
    }
    parsed.getattr("port")?; // urlsplit проверяет порт при обращении к полю
    let scheme = match parsed.getattr("scheme")?.extract::<&str>() {
        Ok("https") => "wss://",
        Ok("http") if local.contains(host)? => "ws://",
        _ => return Err(bad()),
    };
    PyString::new(py, scheme).add(authority)?.add(path)
}

#[pyfunction]
fn bridge_name(name: &Bound<'_, PyAny>, maximum: usize) -> PyResult<bool> {
    let name = name.call_method0("strip")?;
    if !(1..=maximum).contains(&name.len()?) {
        return Ok(false);
    }
    // Совпадение с правилами имени на сервере, включая версию таблиц Unicode.
    let category = name.py().import("unicodedata")?.getattr("category")?;
    for c in name.try_iter()? {
        if category.call1((c?,))?.extract::<&str>()?.starts_with('C') {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
fn setup_folders<'py>(form: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(form.py());
    if let Some(roots) = form.get_item("projects_roots")? {
        if let Ok(roots) = roots.cast::<PyList>()
            && roots.iter().all(|p| p.is_instance_of::<PyString>())
        {
            for path in roots.iter() {
                out.append(path.call_method0("strip")?)?;
            }
        }
    } else if let Some(root) = form
        .get_item("projects_root")?
        .filter(|r| r.is_instance_of::<PyString>())
    {
        let path = root.call_method0("strip")?;
        if path.is_truthy()? {
            out.append(path)?;
        }
    }
    Ok(out)
}

#[pyfunction]
fn valid_pin(value: &Bound<'_, PyAny>) -> bool {
    value
        .extract::<&str>()
        .is_ok_and(|s| (4..=8).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit()))
}

#[pyfunction]
fn enrolled_device<'py>(
    status: i32,
    raw: &Bound<'py, PyAny>,
    login: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let py = raw.py();
    if status != 201 {
        return Ok(None);
    }
    let data = match py.import("json")?.call_method1("loads", (raw,)) {
        Ok(value) => value,
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {
            return Ok(None);
        }
        Err(e) => return Err(e),
    };
    let id = get(&data, "agent_id")?;
    let key = get(&data, "device_key")?;
    if !id.is_exact_instance_of::<PyInt>()
        || !key.is_instance_of::<PyString>()
        || !key.is_truthy()?
    {
        return Ok(None);
    }
    let answered = get(&data, "login")?;
    let name = if answered.is_instance_of::<PyString>() && answered.is_truthy()? {
        answered
    } else {
        login.call_method0("strip")?.call_method0("lower")?
    };
    Ok(Some(PyTuple::new(py, [id, key, name])?))
}

#[pyfunction]
fn enrollment_error(status: i32, code: &Bound<'_, PyAny>) -> (&'static str, &'static str) {
    match (status, code.extract::<&str>().unwrap_or("")) {
        (428, "email_code") => ("email_code", "EMAIL_CODE_REQUIRED"),
        (428, "totp_code") => ("email_code", "TOTP_CODE_REQUIRED"),
        (400, "wrong_code") => ("email_code", "TOTP_CODE_INVALID"),
        (428, "email_required") => ("email_required", "EMAIL_REQUIRED"),
        (400, "expired") => ("email_code", "EMAIL_CODE_INVALID"),
        (401, _) => ("login", "LOGIN"),
        (429, _) => ("locked", "LOCKED"),
        (422, "name") => ("name", "NAME"),
        _ => ("unavailable", "UNAVAILABLE"),
    }
}

#[pyfunction]
fn initial_setup<'py>(
    form: &Bound<'py, PyDict>,
    enrolled: bool,
    maximum: usize,
) -> PyResult<(bool, bool)> {
    let login = field(form, "login")?;
    let password = field(form, "password")?;
    let user = login.is_instance_of::<PyString>() && login.call_method0("strip")?.is_truthy()?;
    let secret = password.is_instance_of::<PyString>() && password.is_truthy()?;
    let name = field(form, "name")?;
    Ok((
        (user && secret) || (enrolled && !user && !secret),
        name.is_instance_of::<PyString>() && bridge_name(&name, maximum)?,
    ))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_socket_url, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_name, m)?)?;
    m.add_function(wrap_pyfunction!(setup_folders, m)?)?;
    m.add_function(wrap_pyfunction!(valid_pin, m)?)?;
    m.add_function(wrap_pyfunction!(enrolled_device, m)?)?;
    m.add_function(wrap_pyfunction!(enrollment_error, m)?)?;
    m.add_function(wrap_pyfunction!(initial_setup, m)?)
}
