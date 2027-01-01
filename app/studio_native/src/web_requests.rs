//! План вызова инструментов и каталогов. Доступ и сетевые запросы выполняет сервер.
use crate::agent_json::json_decode;
use crate::catalogue_routes::catalogue_origin;
use crate::directory_data::{archive_books, catalogue_expire};
use crate::lookup_requests::web_destination;
use crate::media_retry::broker_target;
use crate::reader::web_request;
use crate::tool_view::{web_asked, web_label};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

/// One ordered catalogue for model declarations, tool routing and hold lists.
fn register_tools(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    let specs = PyDict::new(py);
    let names = PyDict::new(py);
    for (kind, function, description, parameter, hint) in [
        (
            "search",
            "web_search",
            "Найти в интернете свежие или внешние сведения. Вызывай, только когда для ответа нужны свежие данные или сведения, которых нет в разговоре, или пользователь просит поискать.",
            "query",
            "поисковый запрос",
        ),
        (
            "page",
            "read_page",
            "Прочитать веб-страницу по адресу: тот, что дал пользователь, или из результатов поиска.",
            "url",
            "адрес страницы, http или https",
        ),
        (
            "youtube",
            "youtube_subtitles",
            "Прочитать содержание ролика YouTube по его субтитрам: того, что дал пользователь, или из результатов поиска.",
            "url",
            "адрес ролика YouTube",
        ),
    ] {
        names.set_item(function, kind)?;
        specs.set_item(kind, (function, description, parameter, hint))?;
    }
    m.add("WEB_KINDS", specs.keys().to_tuple())?;
    m.add("WEB_NAMES", names)?;
    m.add("WEB_SPECS", specs)
}

#[pyfunction]
fn web_arguments<'py>(arguments: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = arguments.py();
    match json_decode(arguments) {
        Ok(value) => Ok(value.cast_into::<PyDict>().ok()),
        Err(error)
            if error.is_instance_of::<PyValueError>(py)
                || error.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(None)
        }
        Err(error) => Err(error),
    }
}

type Call<'py> = (Option<Dict<'py>>, Option<Value<'py>>);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn web_call_plan<'py>(
    name: &Value<'py>,
    arguments: &Value<'py>,
    kinds: &Value<'py>,
    known: Option<&Dict<'py>>,
    names: &Dict<'py>,
    specs: &Dict<'py>,
    hosts: &Value<'py>,
    limits: (usize, usize),
    not_offered: &Value<'py>,
    not_known: &Value<'py>,
) -> PyResult<Call<'py>> {
    let py = arguments.py();
    let kind = names.as_any().call_method1("get", (name,))?;
    if kind.is_none() || (!kinds.is_none() && !kinds.contains(&kind)?) {
        return Ok((Some(obj!(py,"kind"=>"unknown","error"=>not_offered)), None));
    }
    let kind = kind.extract::<&str>()?;
    let args = web_arguments(arguments)?;
    let param = specs.as_any().get_item(kind)?.get_item(2)?;
    let limit = if kind == "search" { limits.0 } else { limits.1 };
    let request = web_request(
        py,
        name.extract()?,
        kind,
        param.extract()?,
        args.as_ref(),
        limit,
    )?;
    if request.contains("error")? {
        return Ok((Some(request), None));
    }
    let raw = request.as_any().get_item(&param)?;
    let value = web_destination(kind, &raw, known, hosts)?;
    let Some(value) = value.filter(|v| !v.is_none()) else {
        request.set_item("error", not_known)?;
        return Ok((Some(request), None));
    };
    Ok((
        None,
        Some((kind, param, args, value).into_pyobject(py)?.into_any()),
    ))
}

#[pyfunction]
pub(super) fn web_call_arguments<'py>(
    kind: &Value<'py>,
    arguments: &Value<'py>,
    specs: &Dict<'py>,
    query_max: usize,
    url_max: usize,
) -> PyResult<Dict<'py>> {
    let Some(spec) = specs.get_item(kind)? else {
        return Ok(PyDict::new(arguments.py()));
    };
    let Some(args) = web_arguments(arguments)? else {
        return Ok(PyDict::new(arguments.py()));
    };
    web_asked(
        &args,
        spec.get_item(2)?.extract()?,
        if kind.eq("search")? {
            query_max
        } else {
            url_max
        },
    )
}

#[pyfunction]
pub(super) fn web_call_label(
    kind: &Value<'_>,
    args: &Value<'_>,
    specs: &Dict<'_>,
    limit: usize,
) -> PyResult<String> {
    let Some(spec) = specs.get_item(kind)? else {
        return Ok(String::new());
    };
    Ok(web_label(
        args,
        spec.get_item(2)?.extract()?,
        kind.eq("youtube")?,
        limit,
    ))
}

#[pyfunction]
pub(crate) fn web_exa_headers<'py>(key: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    if key
        .extract::<&str>()
        .is_ok_and(|s| !s.is_empty() && s.bytes().all(|c| (b' '..=b'~').contains(&c)))
    {
        Ok(Some(obj!(key.py(),"x-api-key"=>key)))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn web_page_target(py: Python<'_>, url: &str) -> PyResult<(String, u16)> {
    let (parts, host, port) = broker_target(py, url, None)?;
    let expected = if parts.getattr("scheme")?.eq("https")? {
        443
    } else {
        80
    };
    if port != expected {
        return Err(PyValueError::new_err("port"));
    }
    Ok((host, port))
}

#[pyfunction]
pub(super) fn web_page_headers<'py>(
    original: &Value<'py>,
    named: bool,
) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let headers = obj!(original.py(),"Host"=>original.getattr("netloc")?.call_method1("decode",("ascii",))?,"Accept-Encoding"=>"identity");
    let extensions = PyDict::new(original.py());
    if named {
        extensions.set_item(
            "sni_hostname",
            original
                .getattr("raw_host")?
                .call_method1("decode", ("ascii",))?,
        )?;
    }
    Ok((headers, extensions))
}

#[pyfunction]
pub(super) fn catalogue_setting(
    source: &str,
    books: &Value<'_>,
    env: &Value<'_>,
) -> PyResult<String> {
    if source != "jackett" && !books.contains(source)? {
        return Err(PyValueError::new_err(()));
    }
    let setting = if source == "jackett" {
        "STUDIO_JACKETT_URL".to_owned()
    } else {
        format!("STUDIO_BOOK_{}_URL", source.to_uppercase())
    };
    let default = if source == "archive" {
        "https://archive.org"
    } else {
        ""
    };
    let url = env.call_method1("get", (setting, default))?;
    catalogue_origin(env.py(), url.extract()?)
}

#[pyfunction]
pub(super) fn catalogue_search<'py>(
    py: Python<'py>,
    source: &str,
    query: &str,
    fmt: &str,
) -> PyResult<(&'static str, Dict<'py>)> {
    Ok(match source {
        "libgen" => (
            "/index.php",
            obj!(py,"params"=>obj!(py,"req"=>query,"res"=>25)),
        ),
        "flibusta" => (
            "/opds/search",
            obj!(py,"params"=>obj!(py,"searchType"=>"books","searchTerm"=>query)),
        ),
        "zlib" => (
            "/eapi/book/search",
            obj!(py,"form"=>obj!(py,"message"=>query,"limit"=>25,"extensions[]"=>fmt)),
        ),
        _ => (
            "/advancedsearch.php",
            obj!(py,"params"=>archive_books(query)),
        ),
    })
}

#[pyfunction]
pub(crate) fn catalogue_items<'py>(source: &str, data: &Value<'py>) -> PyResult<Value<'py>> {
    match source {
        "libgen" => {
            let tables = data.call_method1("xpath", ("//table[@id=\"tablelibgen\"]",))?;
            if tables.len()? != 1 {
                return Err(PyValueError::new_err(()));
            }
            tables.get_item(0)?.call_method1("xpath", (".//tr",))
        }
        "flibusta" => {
            if !data.getattr("tag")?.extract::<&str>()?.ends_with("}feed") {
                return Err(PyValueError::new_err(()));
            }
            data.call_method1("findall", ("{*}entry",))
        }
        "zlib" => data.get_item("books"),
        _ => data.get_item("response")?.get_item("docs"),
    }
}

#[pyfunction]
pub(super) fn catalogue_store<'py>(
    searches: &Value<'py>,
    uid: &Value<'py>,
    rows: &Value<'py>,
    now: f64,
    code: &Value<'py>,
) -> PyResult<Value<'py>> {
    catalogue_expire(searches, now)?;
    searches.set_item((uid, code), (now + 86400., rows))?;
    Ok(code.clone())
}

#[pyfunction]
pub(super) fn approved_files(metadata: &Value<'_>, size: u64) -> PyResult<bool> {
    for (index, info) in metadata.try_iter()?.enumerate() {
        let info = info?;
        let mode = info.getattr("st_mode")?.extract::<u32>()?;
        if !info.getattr("st_uid")?.eq(0)?
            || mode & 0o022 != 0
            || (index != 0 && mode & 0o170000 != 0o100000)
        {
            return Ok(false);
        }
    }
    Ok(size <= 128 << 20)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    register_tools(m)?;
    m.add_function(wrap_pyfunction!(web_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(web_call_plan, m)?)?;
    m.add_function(wrap_pyfunction!(web_call_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(web_call_label, m)?)?;
    m.add_function(wrap_pyfunction!(web_exa_headers, m)?)?;
    m.add_function(wrap_pyfunction!(web_page_target, m)?)?;
    m.add_function(wrap_pyfunction!(web_page_headers, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_setting, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_search, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_items, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_store, m)?)?;
    m.add_function(wrap_pyfunction!(approved_files, m)?)?;
    Ok(())
}
