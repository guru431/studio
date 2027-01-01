//! Общие проверки HTTP, получения сертификата и WebSocket. DNS и ввод-вывод остаются в asyncio.
use crate::{
    gateway_settings::{gateway_options, gateway_same_origin},
    sqlite::Obj,
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::net::Ipv6Addr;

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type SocketHooks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type SocketPlan<'py> = (Obj<'py>, Option<Obj<'py>>, Option<Obj<'py>>);

/// WebSocket connects to the checked address, retaining the original Host and SNI.
#[pyclass(module = "studio_native._core", frozen, get_all)]
struct WsTarget {
    host: String,
    port: u16,
    path: String,
    ssl: Py<PyAny>,
    server_hostname: Option<String>,
    host_header: String,
}

#[pymethods]
impl WsTarget {
    #[new]
    fn new(
        host: String,
        port: u16,
        path: String,
        ssl: Py<PyAny>,
        server_hostname: Option<String>,
        host_header: String,
    ) -> Self {
        Self {
            host,
            port,
            path,
            ssl,
            server_hostname,
            host_header,
        }
    }
}

#[pyfunction]
pub(super) fn gateway_allowlist<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    let key = pyo3::types::PyString::new(db.py(), "allowlist");
    let row = crate::service_records::service_setting(db, &key)?;
    crate::agent_json::json_decode(&row.get_item("value")?)
}

#[pyfunction]
pub(super) fn gateway_refusal(
    error: &Obj<'_>,
    conn: &Obj<'_>,
    changed_type: &Obj<'_>,
) -> PyResult<String> {
    let changed = error.is_instance(changed_type)?;
    Ok(crate::endpoints::upstream_words(
        conn.getattr("name")?.extract()?,
        error.getattr("reason")?.extract()?,
        changed,
        changed && error.getattr("route")?.is_truthy()?,
        changed && error.getattr("deleted")?.is_truthy()?,
    ))
}

/// The certificate-only handshake never sends application data and cannot be
/// reused by the verified HTTP or WebSocket clients.
#[pyfunction]
pub(crate) fn gateway_certificate_probe<'py>(
    parsed: &Obj<'py>,
    name: &Obj<'py>,
    ssl: &Obj<'py>,
) -> PyResult<(Obj<'py>, u16, Dict<'py>)> {
    let context = ssl.call_method1("SSLContext", (ssl.getattr("PROTOCOL_TLS_CLIENT")?,))?;
    context.setattr("check_hostname", false)?;
    context.setattr("verify_mode", ssl.getattr("CERT_NONE")?)?;
    let port = parsed
        .getattr("port")?
        .extract::<Option<u16>>()?
        .filter(|&p| p != 0)
        .unwrap_or(443);
    let options = obj!(parsed.py(), "ssl" => context, "server_hostname" => name);
    Ok((parsed.getattr("host")?, port, options))
}

// Дополнительно к классификации ipaddress исключаем адреса NAT64 и SIIT.
fn translated(ip: Ipv6Addr) -> bool {
    let [a, b, c, d, e, f, _, _] = ip.segments();
    matches!(
        (a, b, c, d, e, f),
        (0x64, 0xff9b, 0, 0, 0, 0) | (0x64, 0xff9b, 1, _, _, _) | (0, 0, 0, 0, 0xffff, 0)
    )
}

#[pyfunction]
pub(super) fn gateway_public_ip(address: &Obj<'_>, parse: &Obj<'_>) -> PyResult<bool> {
    let ip = match parse.call1((address,)) {
        Ok(ip) => ip,
        Err(err) if err.is_instance_of::<PyValueError>(address.py()) => return Ok(false),
        Err(err) => return Err(err),
    };
    if !ip.getattr("is_global")?.is_truthy()? || ip.getattr("is_multicast")?.is_truthy()? {
        return Ok(false);
    }
    if ip.getattr("version")?.eq(6)? {
        let packed = ip.getattr("packed")?;
        let octets = packed.cast::<PyBytes>()?.as_bytes();
        let Ok(raw) = <&[u8; 16]>::try_from(octets) else {
            return Ok(false);
        };
        return Ok(!translated(Ipv6Addr::from(*raw)));
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn gateway_parse_url<'py>(
    url: &Obj<'py>,
    parse: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = url.py();
    let parsed = parse.call1((url,)).and_then(|value| {
        // httpx проверяет IDNA при первом чтении host.
        value.getattr("host")?;
        Ok(value)
    });
    match parsed {
        Ok(value) => Ok(Some(value)),
        Err(err)
            if err.matches(py, invalid)?
                || err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyTypeError>(py) =>
        {
            Ok(None)
        }
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(super) fn gateway_listed_url<'py>(
    conn: &Obj<'py>,
    url: &Obj<'py>,
    parse: &Obj<'py>,
    allowed: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let parsed = parse.call1((url,))?;
    if parsed.is_none() || !allowed.call1((&parsed,))?.is_truthy()? {
        let text = format!(
            "подключение {}: адрес не из списка администратора",
            conn.getattr("id")?
        );
        return Err(PyErr::from_value(refused.call1((text,))?));
    }
    Ok(parsed)
}

#[pyfunction]
pub(super) fn gateway_cleaner_guard<'py>(
    conn: &Obj<'py>,
    url: &Obj<'py>,
    settings: &Obj<'py>,
    parse: &Obj<'py>,
    ports: &Dict<'py>,
    refused: &Obj<'py>,
) -> PyResult<()> {
    if !conn.hasattr("routed")? || !conn.getattr("routed")?.is_truthy()? {
        return Ok(());
    }
    let mut address = settings.call0()?.get_item("base_url")?;
    if !address.is_truthy()? {
        address = conn.py().None().into_bound(conn.py());
    }
    let base = parse.call1((address,))?;
    if !gateway_same_origin(&base, &parse.call1((url,))?, ports)? {
        let text = format!(
            "подключение {}: идёт только через Cleaner",
            conn.getattr("id")?
        );
        return Err(PyErr::from_value(refused.call1((text, "cleaner"))?));
    }
    Ok(())
}

fn port<'py>(url: &Obj<'py>, ports: &Obj<'py>) -> PyResult<Obj<'py>> {
    let value = url.getattr("port")?;
    if value.is_truthy()? {
        Ok(value)
    } else {
        ports.get_item(url.getattr("scheme")?)
    }
}

#[pyfunction]
pub(crate) fn gateway_resolve_target<'py>(
    url: &Obj<'py>,
    ports: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    Ok((
        url.getattr("raw_host")?
            .call_method1("decode", ("ascii",))?,
        port(url, ports)?,
    ))
}

#[pyfunction]
pub(crate) fn gateway_pin_url<'py>(
    conn: &Obj<'py>,
    url: &Obj<'py>,
    addresses: &Obj<'py>,
    public: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let mut valid = addresses.is_truthy()?;
    if valid {
        for address in addresses.try_iter()? {
            if !public.call1((address?,))?.is_truthy()? {
                valid = false;
                break;
            }
        }
    }
    if !valid {
        let text = format!(
            "подключение {}: имя разрешается во внутренний адрес",
            conn.getattr("id")?
        );
        return Err(PyErr::from_value(refused.call1((text, "internal"))?));
    }
    url.call_method(
        "copy_with",
        (),
        Some(&obj!(url.py(),"host"=>addresses.get_item(0)?)),
    )
}

#[pyfunction]
pub(crate) fn gateway_http_plan<'py>(
    conn: &Obj<'py>,
    url: &Obj<'py>,
    options: &Dict<'py>,
    keyless: bool,
    auth: &Obj<'py>,
    ports: &Dict<'py>,
    hooks: Triple<'py>,
) -> PyResult<(Obj<'py>, bool, Dict<'py>)> {
    let (guard, listed, token) = hooks;
    guard.call1((conn, url))?;
    let parsed = listed.call1((conn, url))?;
    let (pin, fields) = gateway_options(&parsed, options, ports)?;
    if !keyless {
        let headers = fields.as_any().get_item("headers")?;
        if auth.is_none() {
            headers.set_item("Authorization", format!("Bearer {}", token.call1((conn,))?))?;
        } else {
            headers.set_item("Authorization", auth)?;
        }
    }
    Ok((parsed, pin, fields))
}

#[pyfunction]
pub(super) fn gateway_select_client<'py>(conn: &Obj<'py>, state: &Obj<'py>) -> PyResult<Obj<'py>> {
    if conn.hasattr("cert_pem")? {
        let pem = conn.getattr("cert_pem")?;
        if pem.is_truthy()? {
            return state.call_method1("pinned_http", (pem,));
        }
    }
    if conn.hasattr("cleaner")? && conn.getattr("cleaner")?.is_truthy()? {
        state.getattr("CLEANER_HTTP")
    } else {
        state.getattr("HTTP")
    }
}

#[pyfunction]
pub(crate) fn gateway_socket_plan<'py>(
    conn: &Obj<'py>,
    url: &Obj<'py>,
    certificate: bool,
    hooks: SocketHooks<'py>,
) -> PyResult<SocketPlan<'py>> {
    let (guard, listed, named, header) = hooks;
    guard.call1((conn, url))?;
    let parsed = listed.call1((conn, url))?;
    if certificate && parsed.getattr("scheme")?.ne("https")? {
        return Err(PyValueError::new_err("сертификат есть только у https"));
    }
    let name = if named.call1((&parsed,))?.is_truthy()? {
        Some(
            parsed
                .getattr("raw_host")?
                .call_method1("decode", ("ascii",))?,
        )
    } else {
        None
    };
    let host = if certificate {
        None
    } else {
        Some(header.call1((&parsed,))?)
    };
    Ok((parsed, name, host))
}

#[pyfunction]
pub(crate) fn gateway_ws_target<'py>(
    conn: &Obj<'py>,
    parsed: &Obj<'py>,
    name: &Obj<'py>,
    host_header: &Obj<'py>,
    ports: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (pinned, default, target) = hooks;
    let context = if parsed.getattr("scheme")?.eq("https")? {
        let pem = if conn.hasattr("cert_pem")? {
            Some(conn.getattr("cert_pem")?)
        } else {
            None
        };
        Some(match pem {
            Some(cert) if cert.is_truthy()? => pinned.call1((cert,))?,
            _ => default.call0()?,
        })
    } else {
        None
    };
    let path = parsed
        .getattr("raw_path")?
        .call_method1("decode", ("ascii",))?;
    let options = obj!(parsed.py(),"host"=>parsed.getattr("host")?,"port"=>port(parsed,ports)?,"path"=>path,
                      "ssl"=>context,"server_hostname"=>name,"host_header"=>host_header);
    target.call((), Some(&options))
}

#[pyfunction]
pub(super) fn gateway_pinned_context<'py>(pem: &Obj<'py>, ssl: &Obj<'py>) -> PyResult<Obj<'py>> {
    let context = ssl.call_method(
        "create_default_context",
        (),
        Some(&obj!(pem.py(),"cadata"=>pem)),
    )?;
    context.setattr("check_hostname", false)?;
    let flags = context
        .getattr("verify_flags")?
        .call_method1("__or__", (ssl.getattr("VERIFY_X509_PARTIAL_CHAIN")?,))?;
    context.setattr("verify_flags", flags)?;
    let mask = ssl
        .getattr("VERIFY_X509_STRICT")?
        .call_method0("__invert__")?;
    context.setattr(
        "verify_flags",
        context
            .getattr("verify_flags")?
            .call_method1("__and__", (mask,))?,
    )?;
    Ok(context)
}

#[pyfunction]
fn gateway_http_client<'py>(
    verify: &Obj<'py>,
    client: &Obj<'py>,
    jar: &Obj<'py>,
    policy: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = verify.py();
    let rules = policy.call((), Some(&obj!(py,"allowed_domains"=>PyList::empty(py))))?;
    let cookies = jar.call((), Some(&obj!(py,"policy"=>rules)))?;
    let options = obj!(py,"timeout"=>30,"trust_env"=>false,"cookies"=>cookies,"verify"=>verify);
    client.call((), Some(&options))
}

#[pyfunction]
fn gateway_cleaner_client<'py>(
    ca: &Obj<'py>,
    shared: &Obj<'py>,
    context: &Obj<'py>,
    client: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if ca.is_none() {
        return Ok(shared.clone());
    }
    let trust = context.call0()?;
    trust.call_method(
        "load_verify_locations",
        (),
        Some(&obj!(ca.py(),"cafile"=>ca)),
    )?;
    client.call1((trust,))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WsTarget>()?;
    m.add_function(wrap_pyfunction!(gateway_allowlist, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_certificate_probe, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_public_ip, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_parse_url, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_listed_url, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_cleaner_guard, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_resolve_target, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_pin_url, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_http_plan, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_select_client, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_socket_plan, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_ws_target, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_pinned_context, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_http_client, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_cleaner_client, m)?)?;
    Ok(())
}
