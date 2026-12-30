//! Отбор файлов для WebDAV и ZIP, ограниченный обход дерева между запросами.
use crate::text::space;
use crate::webdav::disk_child;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Parts<'py> = Bound<'py, PyTuple>;

#[pyfunction]
pub fn disk_export<'py>(batch: &Bound<'py, PyDict>, root: &str) -> PyResult<List<'py>> {
    let py = batch.py();
    let prefix = root
        .rfind('/')
        .filter(|i| *i > 0)
        .map(|i| &root[..=i])
        .unwrap_or("");
    let mut items = Vec::with_capacity(batch.len());
    for (key, item) in batch {
        let path = item.get_item("path")?;
        let path = path.extract::<&str>()?;
        let path = path.strip_prefix(prefix).unwrap_or(path).to_owned();
        let size = item.get_item("size")?;
        let file = !size.is_none();
        let id = file.then_some(key);
        let row = obj!(py, "path"=>&path, "id"=>id, "size"=>size);
        items.push(((path.matches('/').count(), file, path), row));
    }
    items.sort_by(|a, b| a.0.cmp(&b.0));
    PyList::new(py, items.into_iter().map(|(_, item)| item))
}

#[pyfunction]
pub fn disk_failure(status: u16) -> (u16, &'static str, &'static str) {
    match status {
        401 | 403 => (
            403,
            "yandex_disk_refused",
            "Яндекс Диск отказал в доступе. Проверьте пароль приложения, тариф и права на папку",
        ),
        404 => (
            404,
            "yandex_disk_missing",
            "Папка на Яндекс Диске не найдена",
        ),
        405 | 409 | 412 => (
            409,
            "yandex_disk_conflict",
            "Имя уже занято или папка назначения изменилась",
        ),
        413 => (
            413,
            "yandex_disk_size",
            "Файл слишком большой для загрузки на Яндекс Диск",
        ),
        507 => (
            507,
            "yandex_disk_quota",
            "На Яндекс Диске недостаточно места",
        ),
        _ => (
            502,
            "yandex_disk_upstream",
            "Яндекс Диск не выполнил запрос",
        ),
    }
}

#[pyfunction]
pub fn disk_link(value: &str, hosts: &Value<'_>) -> PyResult<Option<String>> {
    let py = hosts.py();
    let parsed = match py
        .import("urllib.parse")?
        .call_method1("urlsplit", (value,))
    {
        Ok(link) => link,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    if !matches!(parsed.getattr("scheme")?.extract()?, "http" | "https")
        || !hosts.contains(parsed.getattr("netloc")?.call_method0("lower")?)?
    {
        return Ok(None);
    }
    let path = parsed.getattr("path")?;
    let path = path.extract::<&str>()?;
    let Some(token) = path
        .strip_prefix("/d/")
        .or_else(|| path.strip_prefix("/i/"))
    else {
        return Ok(None);
    };
    let token = token.strip_suffix('/').unwrap_or(token);
    if token.is_empty() || token.contains('/') || token.contains(space) {
        return Ok(None);
    }
    let updated = parsed.call_method("_replace", (), Some(&obj!(py,"scheme"=>"https")))?;
    Ok(Some(updated.call_method0("geturl")?.extract()?))
}

#[pyfunction]
pub fn disk_upload_length(length: Option<&str>, limit: u64) -> PyResult<Option<u64>> {
    let Some(s) = length else {
        return Ok(None);
    };
    if !(1..=20).contains(&s.len()) || !s.bytes().all(|b| b.is_ascii_digit()) {
        return Err(PyValueError::new_err("input"));
    }
    s.parse::<u64>()
        .ok()
        .filter(|n| *n <= limit)
        .map(Some)
        .ok_or_else(|| PyValueError::new_err("size"))
}

#[pyfunction]
pub fn disk_selection<'py>(
    parent: Vec<String>,
    items: &List<'py>,
    path_max: usize,
) -> PyResult<List<'py>> {
    let py = items.py();
    let paths = PyList::empty(py);
    let seen = PySet::empty(py)?;
    for item in items {
        let parts = disk_child(
            py,
            parent.clone(),
            item.getattr("path")?.extract()?,
            path_max,
        )?
        .ok_or_else(|| PyValueError::new_err("path"))?;
        seen.add(&parts)?;
        paths.append((parts, item.getattr("folder")?))?;
    }
    if seen.len() != paths.len() {
        return Err(PyValueError::new_err("input"));
    }
    Ok(paths)
}

#[pyclass]
pub struct DiskArchive {
    pending: Vec<(Py<PyTuple>, bool, Option<u64>)>,
    plan: Py<PyList>,
    remaining: u64,
    max_items: usize,
    max_depth: usize,
    path_max: usize,
}

#[pymethods]
impl DiskArchive {
    #[new]
    pub(super) fn new(
        items: &List<'_>,
        listing: &List<'_>,
        base_depth: usize,
        max_items: usize,
        max_depth: usize,
        max_bytes: u64,
        path_max: usize,
    ) -> PyResult<Self> {
        let py = items.py();
        let sizes = PyDict::new(py);
        for item in listing {
            sizes.set_item(item.get_item("name")?, item.get_item("size")?)?;
        }
        let mut pending = Vec::with_capacity(items.len());
        for item in items.iter().rev() {
            let (parts, folder): (Parts, bool) = item.extract()?;
            let name = parts.get_item(parts.len().saturating_sub(1))?;
            let size = sizes
                .get_item(name)?
                .map(|s| s.extract::<Option<u64>>())
                .transpose()?
                .flatten();
            pending.push((parts.unbind(), folder, size));
        }
        Ok(Self {
            pending,
            plan: PyList::empty(py).unbind(),
            remaining: max_bytes,
            max_items,
            max_depth: base_depth.saturating_add(max_depth),
            path_max,
        })
    }

    #[getter]
    pub(super) fn plan<'py>(&self, py: Python<'py>) -> List<'py> {
        self.plan.bind(py).clone()
    }

    pub(super) fn next_folder<'py>(
        &mut self,
        children: &List<'py>,
    ) -> PyResult<Option<Parts<'py>>> {
        let py = children.py();
        let plan = self.plan.bind(py);
        if !children.is_empty() {
            if plan.len() + self.pending.len() + children.len() > self.max_items {
                return Err(PyValueError::new_err("count"));
            }
            let parent = plan
                .get_item(plan.len().saturating_sub(1))?
                .get_item(0)?
                .extract::<Vec<String>>()?;
            for item in children.iter().rev() {
                let parts = disk_child(
                    py,
                    parent.clone(),
                    item.get_item("name")?.extract()?,
                    self.path_max,
                )?
                .ok_or_else(|| PyValueError::new_err("path"))?;
                self.pending.push((
                    parts.unbind(),
                    item.get_item("kind")?.eq("folder")?,
                    item.get_item("size")?.extract()?,
                ));
            }
        }
        while let Some((parts, folder, size)) = self.pending.pop() {
            let parts = parts.into_bound(py);
            if plan.len() >= self.max_items || parts.len() > self.max_depth {
                return Err(PyValueError::new_err("count"));
            }
            plan.append((&parts, folder))?;
            if folder {
                return Ok(Some(parts));
            }
            self.remaining = self
                .remaining
                .checked_sub(size.unwrap_or(0))
                .ok_or_else(|| PyValueError::new_err("size"))?;
        }
        Ok(None)
    }
}

#[pyfunction]
pub fn archive_ids(media_ids: &List<'_>, limit: usize) -> PyResult<Option<Vec<String>>> {
    let mut seen = HashSet::new();
    let mut ids = Vec::new();
    for item in media_ids {
        let Ok(id) = item.extract::<&str>() else {
            return Ok(None);
        };
        if id.len() != 32
            || !id
                .bytes()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        {
            return Ok(None);
        }
        if seen.insert(id.to_owned()) {
            if seen.len() > limit {
                return Ok(None);
            }
            ids.push(id.to_owned());
        }
    }
    Ok((!ids.is_empty()).then_some(ids))
}

#[pyfunction]
pub fn zip_time(created: f64, zone: &Value<'_>) -> PyResult<(u16, u16)> {
    let py = zone.py();
    let datetime = py.import("datetime")?.getattr("datetime")?;
    let tz = obj!(py,"tzinfo"=>zone);
    let start = |year: u16| {
        datetime
            .call((year, 1, 1), Some(&tz))?
            .call_method0("timestamp")?
            .extract::<f64>()
    };
    if created <= start(1980)? {
        return Ok((0, 33));
    }
    if created >= start(2108)? {
        return Ok(((23 << 11) | (59 << 5) | 29, (127 << 9) | (12 << 5) | 31));
    }
    let t = datetime.call_method1("fromtimestamp", (created, zone))?;
    let part = |key: &str| t.getattr(key)?.extract::<u16>();
    Ok((
        (part("hour")? << 11) | (part("minute")? << 5) | (part("second")? / 2),
        ((part("year")? - 1980) << 9) | (part("month")? << 5) | part("day")?,
    ))
}
