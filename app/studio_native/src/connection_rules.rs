//! Правила для разобранных адресов, переходы настроек и выдача разделов.
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Problem = Option<(&'static str, &'static str)>;

#[pyfunction]
pub(super) fn connection_secret(text: &str) -> Option<&str> {
    let v = trim(text);
    ((1..=512).contains(&v.len()) && v.bytes().all(|c| (b' '..=b'~').contains(&c))).then_some(v)
}

#[pyfunction]
pub(super) fn endpoint_problem(
    raw: &str,
    url: &Value<'_>,
    ports: &Value<'_>,
    cleaner: bool,
) -> PyResult<Problem> {
    if url.is_none()
        || !ports.contains(url.getattr("scheme")?)?
        || !url.getattr("host")?.is_truthy()?
        || url.getattr("userinfo")?.is_truthy()?
        || raw.contains(['?', '#'])
        || (cleaner && !matches!(url.getattr("path")?.extract::<&str>()?, "" | "/"))
    {
        return Ok(Some((
            "url",
            if cleaner {
                "адрес Cleaner — http(s)://хост[:порт], без пути, логина, ? и #"
            } else {
                "адрес — http(s)://хост[:порт][/путь], без логина, ? и #"
            },
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn provider_problem(
    kind: &str,
    url: &Value<'_>,
    listed: bool,
    named: bool,
    paths: &Dict<'_>,
    local_hosts: &Value<'_>,
) -> PyResult<Problem> {
    if listed {
        if !named {
            let path = url.getattr("path")?;
            let allowed = match paths.get_item(kind)? {
                Some(p) => p.contains(&path)?,
                None => path.eq("/")?,
            };
            if !allowed {
                return Ok(Some((
                    "path",
                    if kind == "openai" {
                        "адрес через сервер — без пути или с /v1"
                    } else {
                        "адрес через сервер — без пути"
                    },
                )));
            }
        }
    } else if kind == "srvllm" {
        return Ok(Some((
            "srvllm",
            "подключение srvllm — только к адресу из списка администратора",
        )));
    } else if !url.getattr("scheme")?.eq("https")? && !local_hosts.contains(url.getattr("host")?)? {
        return Ok(Some((
            "https",
            "адрес без https браузер не откроет; внутренний адрес должен быть в списке администратора",
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn gateway_problem(
    kind: &str,
    cleaner: bool,
    s06: bool,
    listed: bool,
    path: &str,
    unsupported: bool,
) -> Problem {
    if s06 {
        if kind != "openai" || cleaner {
            return Some((
                "s06",
                "шлюз s06 — отдельный вид OpenAI-совместимого подключения",
            ));
        }
        if !listed {
            return Some(("s06", "адрес шлюза s06 должен быть в списке администратора"));
        }
        if path != "/" {
            return Some(("path", "адрес шлюза s06 — без пути /v1"));
        }
    } else {
        if kind != "openai" || unsupported {
            return Some(("cleaner", "Cleaner поддерживает чат и перевод"));
        }
        if !listed {
            return Some((
                "cleaner",
                "адрес Cleaner должен быть в списке администратора; запросы идут только через сервер",
            ));
        }
        if path != "/" {
            return Some(("path", "адрес Cleaner — без пути /api/v1"));
        }
    }
    None
}

#[pyfunction]
pub(super) fn via_problem(
    kind: &str,
    cleaner: bool,
    s06: bool,
    external: bool,
    unsupported: bool,
) -> Problem {
    if kind != "openai" || cleaner || s06 || !external {
        Some((
            "via_cleaner",
            "«Через Cleaner» — только для внешних подключений вида openai; внутренним (srvllm, s06, Cleaner, частный адрес из списка) он не нужен",
        ))
    } else if unsupported {
        Some((
            "via_cleaner",
            "через Cleaner работают чат и перевод — уберите подключение из прочих разделов",
        ))
    } else {
        None
    }
}

#[pyfunction]
pub(super) fn connection_flags(
    conn: &Value<'_>,
    body: &Value<'_>,
    kind: &str,
    base: &str,
    chosen: Vec<String>,
    kept: bool,
) -> PyResult<(bool, bool, bool, bool, bool)> {
    let flag = |name: &str| -> PyResult<(bool, bool)> {
        let old = conn.getattr(name)?.extract::<bool>()?;
        let new = body
            .getattr(name)?
            .extract::<Option<bool>>()?
            .unwrap_or(old);
        Ok((new, new != old))
    };
    let (s06, new_s06) = flag("s06")?;
    let (cleaner, new_cleaner) = flag("cleaner")?;
    let (via, new_via) = flag("via_cleaner")?;
    let previous = conn.getattr("sections")?;
    let mut added = false;
    for section in chosen {
        if !previous.contains(section)? {
            added = true;
            break;
        }
    }
    Ok((
        cleaner,
        via,
        s06 && (new_s06 || new_cleaner || !kept),
        cleaner
            && (new_cleaner
                || added
                || !conn.getattr("kind")?.eq(kind)?
                || !conn.getattr("base_url")?.eq(base)?),
        via && (new_via || !kept || new_cleaner || new_s06 || added),
    ))
}

#[pyfunction]
pub(super) fn connection_effects(
    conn: &Value<'_>,
    after: &Value<'_>,
    listed_before: bool,
    same_address: bool,
    kept: bool,
    token: bool,
) -> PyResult<(bool, bool, bool, bool)> {
    let changed = |name: &str| after.getattr(name)?.ne(conn.getattr(name)?);
    let same_protocol = !(changed("kind")? || changed("cleaner")? || changed("s06")?);
    let moved = !same_protocol || after.getattr("proxied")?.ne(listed_before)? || !same_address;
    let reset = !same_protocol || changed("via_cleaner")?;
    Ok((
        moved,
        same_protocol,
        token || reset || changed("base_url")?,
        reset || !kept,
    ))
}

#[pyfunction]
pub(super) fn section_changes(
    sections: Vec<String>,
    have: &Value<'_>,
    wanted: &Value<'_>,
) -> PyResult<(Vec<String>, Vec<String>)> {
    let (mut drop, mut add) = (Vec::new(), Vec::new());
    for name in sections {
        match (have.contains(&name)?, wanted.contains(&name)?) {
            (true, false) => drop.push(name),
            (false, true) => add.push(name),
            _ => {}
        }
    }
    Ok((drop, add))
}

#[pyfunction]
pub(super) fn section_overview<'py>(
    section: &str,
    names: &Dict<'py>,
    links: &Bound<'py, PyList>,
    chosen: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = names.py();
    let default = if chosen.is_truthy()? {
        Some(
            obj!(py,"connection_id"=>chosen.get_item(0)?.getattr("id")?, "model"=>chosen.get_item(1)?),
        )
    } else {
        None
    };
    Ok(
        obj!(py,"id"=>section,"name"=>names.as_any().get_item(section)?,"links"=>links,"default"=>default),
    )
}

#[pyfunction]
pub(crate) fn cleaner_policy<'py>(policy: &Value<'py>, digest: &str) -> PyResult<Dict<'py>> {
    let out = PyDict::new(policy.py());
    if let Ok(d) = policy.cast::<PyDict>() {
        if let (Some(hash), Some(forced), Some(web)) = (
            d.get_item("digest")?,
            d.get_item("forced")?,
            d.get_item("web")?,
        ) {
            if hash.eq(digest)?
                && forced.is_exact_instance_of::<PyBool>()
                && web.is_exact_instance_of::<PyBool>()
            {
                out.set_item("forced", forced)?;
                out.set_item("web", web)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn cleaner_config<'py>(saved: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(saved.py());
    for key in ["base_url", "key", "forced", "web"] {
        if let Some(value) = saved.get_item(key)? {
            out.set_item(key, value)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn cleaner_public<'py>(config: &Dict<'py>) -> PyResult<Dict<'py>> {
    let d = config.as_any();
    Ok(
        obj!(d.py(),"base_url"=>d.get_item("base_url")?,"key_set"=>d.get_item("key")?.is_truthy()?,
        "forced"=>d.get_item("forced")?,"web"=>d.get_item("web")?,"reenter"=>d.get_item("reenter")?),
    )
}

#[pyfunction]
pub(super) fn ntfy_origin(url: &Value<'_>) -> PyResult<bool> {
    Ok(url.getattr("scheme")?.eq("https")?
        && url.getattr("host")?.is_truthy()?
        && !url.getattr("userinfo")?.is_truthy()?
        && !url.getattr("query")?.is_truthy()?
        && !url.getattr("fragment")?.is_truthy()?
        && url.getattr("path")?.eq("/")?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(connection_secret, m)?)?;
    m.add_function(wrap_pyfunction!(endpoint_problem, m)?)?;
    m.add_function(wrap_pyfunction!(provider_problem, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_problem, m)?)?;
    m.add_function(wrap_pyfunction!(via_problem, m)?)?;
    m.add_function(wrap_pyfunction!(connection_flags, m)?)?;
    m.add_function(wrap_pyfunction!(connection_effects, m)?)?;
    m.add_function(wrap_pyfunction!(section_changes, m)?)?;
    m.add_function(wrap_pyfunction!(section_overview, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_policy, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_config, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_public, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_origin, m)?)?;
    Ok(())
}
