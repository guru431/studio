//! Ответы WebDAV, ограничение потоковых записей и план скачивания.
use crate::digests::sha256_hex;
use crate::disk_archive::{disk_failure, disk_link};
use crate::media_index::media_disposition;
use crate::webdav::{dav_kind, dav_listing, dav_resources, dav_text, decode, disk_parts, disk_url};
use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyclass]
pub(super) struct TransferBudget {
    limit: i128,
    reserve: i128,
    #[pyo3(get)]
    pub(super) size: i128,
    last: i128,
}

#[pymethods]
impl TransferBudget {
    #[new]
    #[pyo3(signature=(limit,reserve=0))]
    pub(super) fn new(limit: i128, reserve: i128) -> Self {
        Self {
            limit,
            reserve,
            size: 0,
            last: 0,
        }
    }

    pub(super) fn accept(&mut self, chunk: &Value<'_>) -> PyResult<bool> {
        let len = chunk.len()? as i128;
        let Some(next) = self.size.checked_add(len).filter(|s| *s <= self.limit) else {
            return Ok(false);
        };
        self.size = next;
        self.last = len;
        Ok(true)
    }

    pub(super) fn fits(&self, free: i128) -> bool {
        self.reserve
            .checked_add(self.last)
            .is_some_and(|required| free >= required)
    }
}

#[pyfunction]
pub(super) fn disk_account<'py>(
    rows: &Value<'py>,
    fingerprint: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    for row in rows.try_iter()? {
        let row = row?;
        if fingerprint.eq(sha256_hex(&row.get_item("secret_enc")?)?)? {
            return Ok(Some(row));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn disk_upload_path<'py>(
    encoded: &Value<'py>,
    limit: usize,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let Some(path) = encoded.extract::<&str>().ok().and_then(decode) else {
        return Ok(None);
    };
    disk_parts(encoded.py(), &path, false, limit)
}

#[pyfunction]
pub(super) fn disk_collections<'py>(tree: &Value<'py>) -> PyResult<List<'py>> {
    let folders = PyList::empty(tree.py());
    for row in dav_resources(tree)? {
        if dav_kind(row.get_item(1)?.cast::<PyDict>()?)? == Some("folder") {
            folders.append(row.get_item(0)?)?;
        }
    }
    Ok(folders)
}

#[pyfunction]
pub(super) fn disk_root_error(
    status: u16,
    tree: &Value<'_>,
) -> PyResult<Option<(u16, &'static str, &'static str)>> {
    Ok(match status {
        401 => Some((
            403,
            "yandex_disk_credentials",
            "Яндекс не принял логин или пароль приложения WebDAV",
        )),
        403 => Some((
            403,
            "yandex_disk_access",
            "Яндекс запретил доступ к Диску по WebDAV. Проверьте тариф Яндекс 360",
        )),
        207 => {
            if disk_collections(tree)?.contains(PyTuple::empty(tree.py()))? {
                None
            } else {
                Some((
                    502,
                    "yandex_disk_upstream",
                    "Яндекс Диск не подтвердил доступ к корневой папке",
                ))
            }
        }
        _ => Some(disk_failure(status)),
    })
}

fn properties<'py>(tree: &Value<'py>) -> PyResult<Dict<'py>> {
    let resources = PyDict::new(tree.py());
    for item in dav_resources(tree)? {
        resources.set_item(item.get_item(0)?, item.get_item(1)?)?;
    }
    Ok(resources)
}

fn kind(entries: &Dict<'_>, parts: &Value<'_>) -> PyResult<Option<&'static str>> {
    if let Some(props) = entries.get_item(parts)? {
        dav_kind(props.cast::<PyDict>()?)
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn disk_folder<'py>(
    tree: &Value<'py>,
    parent: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let entries = properties(tree)?;
    if kind(&entries, parent)? == Some("folder") {
        dav_listing(&entries, parent.extract()?).map(Some)
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn disk_matches(tree: &Value<'_>, parts: &Value<'_>, folder: bool) -> PyResult<bool> {
    Ok(kind(&properties(tree)?, parts)? == Some(if folder { "folder" } else { "file" }))
}

#[pyfunction]
pub(super) fn disk_public(
    tree: &Value<'_>,
    parts: &Value<'_>,
    name: &str,
    hosts: &Value<'_>,
) -> PyResult<(u16, Option<String>)> {
    let Some(props) = properties(tree)?.get_item(parts)? else {
        return Ok((0, None));
    };
    let props = props.cast::<PyDict>()?;
    let Some(property) = props.get_item(name)? else {
        return Ok((0, None));
    };
    let status = property.get_item(0)?.extract::<u16>()?;
    let link = if status == 200 {
        disk_link(&dav_text(props, name)?, hosts)?
    } else {
        None
    };
    Ok((status, link))
}

#[pyfunction]
pub(super) fn disk_resource_properties<'py>(
    parts: Vec<String>,
    folder: bool,
    depth: usize,
    details: &Value<'py>,
    basic: &Value<'py>,
) -> PyResult<(String, Value<'py>, Dict<'py>)> {
    let fields = obj!(details.py(),"Depth"=>depth.to_string(),"Content-Type"=>"application/xml");
    Ok((
        disk_url(parts, folder),
        if depth == 0 {
            basic.clone()
        } else {
            details.clone()
        },
        fields,
    ))
}

pub(super) fn disk_archive_member<'py>(
    item: &Value<'py>,
    prefix: usize,
) -> PyResult<(Value<'py>, bool, String)> {
    let parts = item.get_item(0)?;
    let folder = item.get_item(1)?.is_truthy()?;
    let mut name = String::new();
    for (index, part) in parts.try_iter()?.skip(prefix).enumerate() {
        if index > 0 {
            name.push('/');
        }
        name.push_str(part?.extract::<&str>()?);
    }
    if folder {
        name.push('/');
    }
    Ok((parts, folder, name))
}

#[pyfunction]
fn disk_archive_names<'py>(items: &List<'py>) -> PyResult<List<'py>> {
    let prefix = items.get_item(0)?.get_item(0)?.len()?.saturating_sub(1);
    let list = PyList::empty(items.py());
    for item in items {
        list.append(disk_archive_member(&item, prefix)?)?;
    }
    Ok(list)
}

#[pyfunction]
pub(super) fn disk_download_token<'py>(
    downloads: &Dict<'py>,
    token: &Value<'py>,
    uid: &Value<'py>,
    now: f64,
    ttl: f64,
    status: bool,
) -> PyResult<Option<Value<'py>>> {
    if let Some(held) = downloads.get_item(token)? {
        if held.is_truthy()?
            && held.getattr("uid")?.eq(uid)?
            && !held
                .call_method1("expired", (now, ttl, status))?
                .is_truthy()?
        {
            return Ok(Some(held));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn disk_download_headers<'py>(
    py: Python<'py>,
    name: &str,
    single: bool,
) -> PyResult<(&'static str, Dict<'py>)> {
    let kind = if single {
        "application/octet-stream"
    } else {
        "application/zip"
    };
    Ok((
        kind,
        obj!(py,"Cache-Control"=>"private, no-store","X-Content-Type-Options"=>"nosniff","Content-Disposition"=>media_disposition(name)),
    ))
}

#[pyfunction]
pub(super) fn disk_put_headers(py: Python<'_>, size: u64) -> PyResult<Dict<'_>> {
    Ok(
        obj!(py,"Content-Length"=>size.to_string(),"Content-Type"=>"application/octet-stream","If-None-Match"=>"*"),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(disk_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_upload_path, m)?)?;
    m.add_function(wrap_pyfunction!(disk_collections, m)?)?;
    m.add_function(wrap_pyfunction!(disk_root_error, m)?)?;
    m.add_function(wrap_pyfunction!(disk_folder, m)?)?;
    m.add_function(wrap_pyfunction!(disk_matches, m)?)?;
    m.add_function(wrap_pyfunction!(disk_public, m)?)?;
    m.add_function(wrap_pyfunction!(disk_resource_properties, m)?)?;
    m.add_function(wrap_pyfunction!(disk_archive_names, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_token, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_headers, m)?)?;
    m.add_function(wrap_pyfunction!(disk_put_headers, m)?)?;
    m.add_class::<TransferBudget>()?;
    Ok(())
}
