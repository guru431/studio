//! Учетные записи и потоковые ответы Яндекс Диска.
use crate::text::{space, trim};
use crate::webdav::disk_url;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn disk_login(login: &Value<'_>, password: &Value<'_>) -> Option<String> {
    let login = trim(login.extract::<&str>().ok()?);
    let password = password.extract::<&str>().ok()?;
    let bad = |c: char| c <= '\u{1f}' || c == '\u{7f}' || c == '\\';
    (!login.is_empty()
        && !login.contains(':')
        && !login.chars().any(|c| space(c) || bad(c))
        && !trim(password).is_empty()
        && !password.chars().any(bad))
    .then(|| login.to_owned())
}

#[pyfunction]
pub(super) fn disk_accounts<'py>(
    rows: &Value<'py>,
    credentials: &Value<'py>,
    connection_id: &Value<'py>,
    media: bool,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let result = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let encrypted = row.get_item("secret_enc")?;
        let saved = credentials.call1((&encrypted,))?;
        if !saved.is_none() {
            let item = obj!(py, "id"=>row.get_item("id")?, "login"=>saved.getattr("login")?);
            if media {
                item.set_item("connection", connection_id.call1((encrypted,))?)?;
            }
            result.append(item)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn disk_duplicate(
    accounts: &List<'_>,
    account_id: &Value<'_>,
    login: &Value<'_>,
) -> PyResult<bool> {
    let folded = login.call_method0("casefold")?;
    for item in accounts {
        if !item.get_item("id")?.eq(account_id)?
            && item
                .get_item("login")?
                .call_method0("casefold")?
                .eq(&folded)?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn disk_settings<'py>(
    items: &List<'py>,
    upload_max: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(items.py(),"configured"=>!items.is_empty(),"accounts"=>items);
    let key = if upload_max.is_none() {
        "login"
    } else {
        "connection"
    };
    if items.is_empty() {
        out.set_item(key, "")?;
    } else {
        out.set_item(key, items.get_item(0)?.get_item(key)?)?;
    }
    if !upload_max.is_none() {
        out.set_item("upload_max", upload_max)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn disk_destination(
    py: Python<'_>,
    parts: Vec<String>,
    target: Vec<String>,
    folder: bool,
) -> PyResult<Option<Dict<'_>>> {
    if target == parts || folder && target.starts_with(&parts) {
        return Ok(None);
    }
    Ok(Some(
        obj!(py,"Destination"=>disk_url(target,folder),"Overwrite"=>"F"),
    ))
}

#[pyclass]
pub(super) struct DiskDownload {
    #[pyo3(get)]
    created: f64,
    #[pyo3(get)]
    uid: i64,
    #[pyo3(get)]
    account: i64,
    #[pyo3(get)]
    connection: String,
    #[pyo3(get)]
    items: Py<PyList>,
    #[pyo3(get, set)]
    status: String,
    #[pyo3(get, set)]
    error: String,
    #[pyo3(get, set)]
    touched: Option<f64>,
}

#[pymethods]
impl DiskDownload {
    #[new]
    fn new(created: f64, uid: i64, account: i64, connection: String, items: Py<PyList>) -> Self {
        Self {
            created,
            uid,
            account,
            connection,
            items,
            status: "ready".to_owned(),
            error: String::new(),
            touched: None,
        }
    }

    #[pyo3(signature=(now,ttl,status=false))]
    fn expired(&self, now: f64, ttl: f64, status: bool) -> bool {
        let since = if status {
            self.touched.unwrap_or(self.created)
        } else {
            self.created
        };
        now - since > ttl
    }

    fn begin(&mut self, py: Python<'_>, now: f64) -> PyResult<(bool, String)> {
        let items = self.items.bind(py);
        let single = items.len() == 1 && !items.get_item(0)?.get_item(1)?.is_truthy()?;
        let name = if single {
            items.get_item(0)?.get_item(0)?.get_item(-1)?.extract()?
        } else {
            "yandex-disk.zip".to_owned()
        };
        self.status = "streaming".to_owned();
        self.error.clear();
        self.touched = Some(now);
        Ok((single, name))
    }

    fn finish(&mut self, now: f64) {
        self.touched = Some(now);
        if self.status == "streaming" {
            self.status = "error".to_owned();
            self.error = "Скачивание прервано".to_owned();
        }
    }

    fn response<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        Ok(obj!(py,"state"=>&self.status,"message"=>&self.error))
    }
}

#[pyfunction]
pub(super) fn disk_issue(
    downloads: &Dict<'_>,
    token: &str,
    download: &Bound<'_, DiskDownload>,
    ttl: f64,
    keep: usize,
) -> PyResult<()> {
    let current = download.try_borrow()?;
    let mut expired = Vec::new();
    for (key, value) in downloads {
        if value
            .cast::<DiskDownload>()?
            .try_borrow()?
            .expired(current.created, ttl, true)
        {
            expired.push(key);
        }
    }
    for key in expired {
        downloads.del_item(key)?;
    }
    downloads.set_item(token, download)?;
    if keep > 0 {
        let mut owned = Vec::new();
        for (key, value) in downloads {
            if value.cast::<DiskDownload>()?.try_borrow()?.uid == current.uid {
                owned.push(key);
            }
        }
        let count = owned.len().saturating_sub(keep);
        for key in owned.into_iter().take(count) {
            downloads.del_item(key)?;
        }
    }
    Ok(())
}

#[pyclass]
struct DiskZipBuffer {
    data: Vec<u8>,
}

#[pymethods]
impl DiskZipBuffer {
    #[new]
    fn new() -> Self {
        Self { data: Vec::new() }
    }

    fn write(&mut self, data: &Value<'_>) -> PyResult<usize> {
        if let Ok(bytes) = data.cast::<PyBytes>() {
            self.data.extend_from_slice(bytes.as_bytes());
        } else {
            let bytes = data.py().get_type::<PyBytes>().call1((data,))?;
            self.data
                .extend_from_slice(bytes.cast::<PyBytes>()?.as_bytes());
        }
        data.len()
    }
    fn flush(&self) {}
    fn take<'py>(&mut self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let out = PyBytes::new(py, &self.data);
        self.data.clear();
        out
    }
}

#[pyfunction]
pub(super) fn disk_upload_event(
    sent: Option<u64>,
    size: u64,
    error: &Value<'_>,
) -> PyResult<String> {
    if !error.is_none() {
        let text = crate::agent_json::default_json(error)?;
        return Ok(format!("event: error\ndata: {text}\n\n"));
    }
    if let Some(sent) = sent {
        let progress = (u128::from(sent) * 100 / u128::from(size.max(1))).min(99);
        Ok(format!("event: progress\ndata: {progress}\n\n"))
    } else {
        Ok("event: done\ndata: 100\n\n".to_owned())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<DiskDownload>()?;
    m.add_class::<DiskZipBuffer>()?;
    m.add_function(wrap_pyfunction!(disk_login, m)?)?;
    m.add_function(wrap_pyfunction!(disk_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(disk_duplicate, m)?)?;
    m.add_function(wrap_pyfunction!(disk_settings, m)?)?;
    m.add_function(wrap_pyfunction!(disk_destination, m)?)?;
    m.add_function(wrap_pyfunction!(disk_issue, m)?)?;
    m.add_function(wrap_pyfunction!(disk_upload_event, m)?)?;
    Ok(())
}
