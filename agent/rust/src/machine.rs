//! Разбор локальных снимков ОС. Вызовы системных утилит и чтение дисков — в рабочем потоке.
use crate::values::field;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString};
use regex::Regex;
use std::collections::BTreeMap;
use std::sync::LazyLock;

fn kib(value: &str) -> Option<u64> {
    if value.is_empty() || !value.bytes().all(|c| c.is_ascii_digit()) {
        return None;
    }
    value.parse::<u64>().ok()?.checked_mul(1024)
}

fn linux_values(data: &str) -> Option<(u64, u64)> {
    let (mut total, mut available) = (None, None);
    for line in data.lines() {
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        let Some(value) = value.strip_suffix(" kB") else {
            continue;
        };
        if !value.starts_with(char::is_whitespace) {
            continue;
        }
        let Some(n) = kib(value.trim_start()) else {
            continue;
        };
        match key {
            "MemTotal" => total = Some(n),
            "MemAvailable" => available = Some(n),
            _ => {}
        }
    }
    let (total, available) = (total?, available?);
    (total > 0 && available <= total).then_some((total, available))
}

#[pyfunction]
fn linux_memory<'py>(py: Python<'py>, data: &str) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some((total, free)) = linux_values(data) else {
        return Ok(None);
    };
    Ok(Some(row!(py,"total"=>total,"available"=>free)))
}

fn mount_name(path: &[u8]) -> Vec<u8> {
    let mut name = Vec::new();
    let mut i = 0;
    while i < path.len() {
        if path[i] == b'\\'
            && let Some(s) = path.get(i + 1..i + 4)
            && s.iter().all(|b| matches!(b, b'0'..=b'7'))
        {
            let code = s.iter().fold(0u32, |n, b| n * 8 + u32::from(b - b'0'));
            if let Some(c) = char::from_u32(code) {
                name.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes());
                i += 4;
                continue;
            }
        }
        name.push(path[i]);
        i += 1;
    }
    name
}

#[pyfunction]
fn linux_mounts<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyList>> {
    let paths = PyList::empty(py);
    paths.append("/")?;
    for line in data.split(|&c| c == b'\n') {
        let Some(pos) = line.windows(3).position(|s| s == b" - ") else {
            continue;
        };
        let mut fields = line[..pos]
            .split(u8::is_ascii_whitespace)
            .filter(|s| !s.is_empty());
        if fields.nth(3) != Some(&b"/"[..]) {
            continue;
        }
        let Some(mount) = fields.next() else {
            continue;
        };
        let mut detail = line[pos + 3..]
            .split(u8::is_ascii_whitespace)
            .filter(|s| !s.is_empty());
        if fields.next().is_none() || !detail.nth(1).is_some_and(|s| s.starts_with(b"/dev/")) {
            continue;
        }
        let raw = PyBytes::new(py, &mount_name(mount));
        let path = raw.call_method1("decode", ("utf-8", "surrogateescape"))?;
        if !paths.contains(&path)? {
            paths.append(path)?;
        }
    }
    Ok(paths)
}

#[pyfunction]
fn mac_memory<'py>(py: Python<'py>, total: u64, vm: &str) -> PyResult<Option<Bound<'py, PyDict>>> {
    static PAGE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"page size of ([0-9]+) bytes").unwrap());
    static FREE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"Pages (?:free|inactive|speculative):\s+([0-9]+)\.").unwrap());
    let Some(page) = PAGE.captures(vm).and_then(|c| c[1].parse::<u64>().ok()) else {
        return Ok(None);
    };
    let pages = FREE
        .captures_iter(vm)
        .filter_map(|c| c[1].parse::<u64>().ok())
        .fold(0u64, u64::saturating_add);
    Ok(Some(
        row!(py,"total"=>total,"available"=>total.min(page.saturating_mul(pages))),
    ))
}

fn volumes(data: &str) -> BTreeMap<&str, (u64, u64)> {
    let mut disks = BTreeMap::new();
    for line in data.lines().skip(1) {
        let mut rest = line.trim_start();
        let mut column = || {
            let i = rest.find(char::is_whitespace)?;
            let value = &rest[..i];
            rest = rest[i..].trim_start();
            Some(value)
        };
        column();
        let total = column().and_then(kib);
        column();
        let free = column().and_then(kib);
        if column().is_none() || !(rest == "/" || rest.starts_with("/Volumes/")) {
            continue;
        }
        if let (Some(total), Some(free)) = (total, free)
            && free <= total
        {
            disks.insert(rest, (total, free));
        }
    }
    disks
}

#[pyfunction]
fn mac_volumes<'py>(py: Python<'py>, data: &str) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for (path, (total, free)) in volumes(data) {
        out.append(row!(py,"path"=>path,"total"=>total,"free"=>free))?;
    }
    Ok(out)
}

#[pyfunction]
fn mac_addresses(data: &str) -> Vec<String> {
    static IP: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\binet6?\s+([^\s%]+)").unwrap());
    IP.captures_iter(data).map(|c| c[1].to_owned()).collect()
}

fn capacity<'py>(row: &Bound<'py, PyDict>, name: &str) -> PyResult<Bound<'py, PyAny>> {
    let n = field(row, name)?;
    if n.is_exact_instance_of::<PyInt>() && n.ge(0)? {
        Ok(n)
    } else {
        Ok(row.py().None().into_bound(row.py()))
    }
}

#[pyfunction]
fn machine_snapshot<'py>(
    data: &Bound<'py, PyDict>,
    ip_address: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = data.py();
    let (total, free) = (
        capacity(data, "memory_total")?,
        capacity(data, "memory_free")?,
    );
    let memory = if !total.is_none() && total.gt(0)? && !free.is_none() && free.le(&total)? {
        Some(
            row!(py,"total"=>total.mul(1024)?,"available"=>free.mul(1024)?,"used"=>total.sub(&free)?.mul(1024)?),
        )
    } else {
        None
    };
    let ips = PyList::empty(py);
    if let Some(values) = data.get_item("internal_ips")? {
        for value in values.try_iter()? {
            let addr = match ip_address.call1((value?,)) {
                Ok(address) => address,
                Err(err) if err.is_instance_of::<pyo3::exceptions::PyValueError>(py) => continue,
                Err(err) => return Err(err),
            };
            if addr.getattr("is_loopback")?.is_truthy()?
                || addr.getattr("is_link_local")?.is_truthy()?
                || addr.getattr("is_unspecified")?.is_truthy()?
                || addr.getattr("is_multicast")?.is_truthy()?
            {
                continue;
            }
            let name = addr.str()?;
            if !ips.contains(&name)? {
                ips.append(name)?;
            }
        }
    }
    let disks = PyList::empty(py);
    if let Some(items) = data.get_item("disks")? {
        for disk in items.try_iter()? {
            let disk = disk?.cast_into::<PyDict>()?;
            let total = capacity(&disk, "total")?;
            let free = capacity(&disk, "free")?;
            let valid = !total.is_none() && !free.is_none() && free.le(&total)?;
            disks.append(row!(py,"path"=>disk.as_any().get_item("path")?,"total"=>total,"free"=>valid.then_some(free)))?;
        }
    }
    let parts = PyList::empty(py);
    for name in ["os", "version"] {
        let value = field(data, name)?;
        if value.is_truthy()? {
            parts.append(value)?;
        }
    }
    Ok(
        row!(py,"os"=>PyString::new(py," ").call_method1("join",(parts,))?,
        "internal_ips"=>ips,"memory"=>memory,"disks"=>disks),
    )
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(linux_memory, m)?)?;
    m.add_function(wrap_pyfunction!(linux_mounts, m)?)?;
    m.add_function(wrap_pyfunction!(mac_memory, m)?)?;
    m.add_function(wrap_pyfunction!(mac_volumes, m)?)?;
    m.add_function(wrap_pyfunction!(mac_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(machine_snapshot, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn memory_in_kib() {
        assert_eq!(
            linux_values("MemAvailable:  1 kB\nMemTotal: 7 kB\n"),
            Some((7168, 1024))
        );
        assert_eq!(linux_values("MemAvailable:  8 kB\nMemTotal: 7 kB\n"), None);
        assert_eq!(linux_values("MemTotal: 7 kB\n"), None);
    }
    #[test]
    fn volume_names_and_local_paths() {
        assert_eq!(mount_name(br"/media/Work\0401\134"), b"/media/Work 1\\");
        let text =
            "Header\n/dev/disk1 123 67 56 50% /System/a\n/dev/disk1 123 67 56 50% /Volumes/Disk 1";
        assert_eq!(
            volumes(text),
            BTreeMap::from([("/Volumes/Disk 1", (125952, 57344))])
        );
    }
}
