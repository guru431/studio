//! Ответы моста для терминала, рабочего стола и снимка переписки.
use crate::schema::{at, is};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PySet, PyString};
use regex::Regex;
use std::net::{Ipv4Addr, Ipv6Addr};
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

struct Address {
    host: String,
    authority: String,
    port: Option<u16>,
    user: String,
    path: String,
}

fn address(raw: &Value<'_>, ssh: bool) -> PyResult<Address> {
    static SSH: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^ssh://(?:(?<user>[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63})@)?(?<host>\[[0-9a-fA-F:]+\]|[a-zA-Z0-9.-]+):(?<port>[0-9]{1,5})$").unwrap()
    });
    static WEB: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^https://(?<host>\[[0-9a-fA-F:]+\]|[a-zA-Z0-9.-]+)(?::(?<port>[0-9]{1,5}))?(?<path>/[a-zA-Z0-9._~/-]*)?$").unwrap()
    });
    let re = if ssh { &SSH } else { &WEB };
    let m = raw
        .extract::<&str>()
        .ok()
        .filter(|s| s.len() <= 1024)
        .and_then(|s| re.captures(s))
        .ok_or_else(|| PyValueError::new_err("address"))?;
    let name = m["host"].to_ascii_lowercase();
    let (host, authority) = if name.starts_with('[') {
        let addr = name[1..name.len() - 1]
            .parse::<Ipv6Addr>()
            .map_err(|_| PyValueError::new_err("host"))?;
        // Вид IPv4-mapped адресов менялся между версиями CPython.
        let host = if addr.to_ipv4_mapped().is_some() {
            raw.py()
                .import("ipaddress")?
                .getattr("IPv6Address")?
                .call1((&name[1..name.len() - 1],))?
                .str()?
                .to_string()
        } else {
            addr.to_string()
        };
        let authority = format!("[{host}]");
        (host, authority)
    } else {
        let last = name.rsplit('.').next().unwrap_or_default();
        let numeric = last.bytes().all(|c| c.is_ascii_digit())
            || last
                .strip_prefix("0x")
                .is_some_and(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_hexdigit()));
        if name.parse::<Ipv4Addr>().is_err()
            && (name.len() > 253
                || numeric
                || name.split('.').any(|s| {
                    s.is_empty() || s.len() > 63 || s.starts_with('-') || s.ends_with('-')
                }))
        {
            return Err(PyValueError::new_err("host"));
        }
        (name.clone(), name)
    };
    let port = m
        .name("port")
        .map(|v| {
            v.as_str()
                .parse::<u16>()
                .ok()
                .filter(|&p| p != 0)
                .ok_or_else(|| PyValueError::new_err("port"))
        })
        .transpose()?;
    Ok(Address {
        host,
        authority,
        port,
        user: m
            .name("user")
            .map_or_else(String::new, |u| format!("{}@", u.as_str())),
        path: m.name("path").map_or("/", |v| v.as_str()).to_string(),
    })
}

#[pyfunction]
pub fn terminal_links<'py>(data: &Dict<'py>) -> PyResult<Dict<'py>> {
    let (mut uri, mut command, mut web) = (None, None, None);
    if let Some(v) = data.get_item("ssh_uri")?.filter(|v| !v.is_none()) {
        let a = address(&v, true)?;
        let port = a.port.ok_or_else(|| PyValueError::new_err("port"))?;
        uri = Some(format!("ssh://{}{}:{port}", a.user, a.authority));
        command = Some(format!("ssh -p {port} {}{}", a.user, a.host));
    }
    if let Some(v) = data.get_item("web_url")?.filter(|v| !v.is_none()) {
        let a = address(&v, false)?;
        let port = a.port.map_or_else(String::new, |p| format!(":{p}"));
        web = Some(format!("https://{}{port}{}", a.authority, a.path));
    }
    Ok(obj!(data.py(), "ssh_uri" => uri, "ssh_command" => command, "web_url" => web))
}

fn index(item: &Value<'_>, key: &str) -> Option<usize> {
    at(item, &[key])
        .filter(|v| v.is_exact_instance_of::<PyInt>())?
        .extract()
        .ok()
}

#[pyfunction]
pub fn clean_monitors<'py>(items: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let bad = || PyValueError::new_err("monitor");
    let items = items.cast::<PyList>().map_err(|_| bad())?;
    if !(1..=32).contains(&items.len()) {
        return Err(bad());
    }
    let mut seen = [false; 32];
    let out = PyList::empty(items.py());
    for item in items {
        let id = index(&item, "id")
            .filter(|&v| v < 32 && !seen[v])
            .ok_or_else(bad)?;
        let side = |key| {
            index(&item, key)
                .filter(|v| (1..=32768).contains(v))
                .ok_or_else(bad)
        };
        let primary = at(&item, &["primary"])
            .and_then(|v| v.extract::<bool>().ok())
            .ok_or_else(bad)?;
        seen[id] = true;
        out.append(obj!(items.py(),
            "id" => id,
            "width" => side("width")?,
            "height" => side("height")?,
            "primary" => primary,
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn timeline_parts<'py>(
    item: &Dict<'py>,
    text: &Bound<'py, PyString>,
    steps: &Bound<'py, PyList>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let Some(timeline) = item
        .get_item("timeline")?
        .and_then(|v| v.cast_into::<PyList>().ok())
    else {
        return Ok(None);
    };
    if !(1..=2000).contains(&timeline.len()) || steps.len() > timeline.len() {
        return Ok(None);
    }
    let py = item.py();
    let ids = PyDict::new(py);
    for (n, step) in steps.iter().enumerate() {
        let Some(id) = at(&step, &["id"]).filter(|v| !v.is_none()) else {
            return Ok(None);
        };
        if id.hash().is_err() || ids.contains(&id)? {
            return Ok(None);
        }
        ids.set_item(id, n)?;
    }
    let parts = PyList::empty(py);
    let seen = PySet::empty(py)?;
    let units = text.call_method1("encode", ("utf-16-le", "surrogatepass"))?;
    let raw = units.cast::<PyBytes>()?.as_bytes();
    let mut position = 0;
    for part in timeline {
        if is(&part, &["kind"], "step") {
            let Some(id) = at(&part, &["id"]).filter(|v| v.hash().is_ok()) else {
                return Ok(None);
            };
            let Some(n) = ids.get_item(&id)? else {
                return Ok(None);
            };
            if seen.contains(&id)? {
                return Ok(None);
            }
            seen.add(id)?;
            parts.append(obj!(py, "step" => n))?;
        } else if is(&part, &["kind"], "text") && index(&part, "start") == Some(position) {
            let Some(end) = index(&part, "end").filter(|v| (position..=raw.len() / 2).contains(v))
            else {
                return Ok(None);
            };
            let value = PyBytes::new(py, &raw[position * 2..end * 2])
                .call_method1("decode", ("utf-16-le", "surrogatepass"))?;
            parts.append(obj!(py, "text" => value))?;
            position = end;
        } else {
            return Ok(None);
        }
    }
    Ok((position == raw.len() / 2 && seen.len() == steps.len()).then_some(parts))
}
