//! Паспорт подключения и параметры проб. Авторизация и сетевой обмен остаются у сервера.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::{
    models::with_probes,
    schema::{at, is},
};
use regex::Regex;
use std::sync::LazyLock;

#[pyfunction]
pub fn passport_view<'py>(
    checked: &Value<'py>,
    source: &str,
    profile: &str,
    routes: &List<'py>,
    models: &List<'py>,
    probes: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = routes.py();
    Ok(
        obj!(py,"checked"=>checked,"source"=>source,"profile"=>profile,"routes"=>routes,
 "models"=>with_probes(py,models,probes)?,"probes"=>probes),
    )
}

#[pyfunction]
pub fn passport_probe<'py>(
    base: Option<&Dict<'py>>,
    source: &str,
    profile: &str,
    fresh: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = fresh.py();
    let Some(base) = base.filter(|d| !d.is_empty()) else {
        return passport_view(
            &py.None().into_bound(py),
            source,
            profile,
            &PyList::empty(py),
            &PyList::empty(py),
            fresh,
        );
    };
    let out = base.copy()?;
    let probes = match base.get_item("probes")? {
        Some(old) if old.is_truthy()? => old.cast::<PyDict>()?.copy()?,
        _ => PyDict::new(py),
    };
    probes.update(fresh.as_mapping())?;
    let models = base.as_any().get_item("models")?.cast_into::<PyList>()?;
    out.set_item("models", with_probes(py, &models, &probes)?)?;
    out.set_item("probes", probes)?;
    Ok(out)
}

#[pyfunction]
pub fn probe_request<'py>(
    params: &Dict<'py>,
    model: &Value<'py>,
    text: &str,
    tokens: usize,
) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let py = params.py();
    let kept = params.copy()?;
    for name in ["max_tokens", "max_completion_tokens"] {
        if kept.contains(name)? {
            kept.del_item(name)?;
        }
    }
    let message = obj!(py,"role"=>"user","content"=>text);
    let body = obj!(py,"model"=>model,"messages"=>PyList::new(py,[message])?);
    body.update(kept.as_mapping())?;
    body.set_item("max_tokens", tokens)?;
    body.set_item("stream", false)?;
    Ok((kept, body))
}

#[pyfunction]
pub fn retry_probe<'py>(
    error: &Value<'py>,
    body: &Dict<'py>,
    tokens: usize,
) -> PyResult<Option<Dict<'py>>> {
    static PARAM: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?i)unsupported parameter:[\s\x1c-\x1f]*['"]?max_tokens\b"#).unwrap()
    });
    let reason = match at(error, &["message"]) {
        Some(v) if v.is_truthy()? => v.str()?.to_string_lossy().into_owned(),
        _ => String::new(),
    };
    if (is(error, &["code"], "unsupported_parameter") && is(error, &["param"], "max_tokens"))
        || PARAM.is_match(&reason)
        || (reason.contains("max_tokens") && reason.contains("max_completion_tokens"))
    {
        let retry = body.copy()?;
        if retry.contains("max_tokens")? {
            retry.del_item("max_tokens")?;
        }
        retry.set_item("max_completion_tokens", tokens)?;
        return Ok(Some(retry));
    }
    Ok(None)
}

#[pyfunction]
pub fn probe_snapshot<'py>(probes: Option<&Dict<'py>>, now: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(now.py());
    if let Some(probes) = probes {
        for (model, probe) in probes {
            let data = probe.call_method0("model_dump")?;
            data.set_item("at", now.call0()?)?;
            data.set_item("source", "browser")?;
            out.set_item(model, data)?;
        }
    }
    Ok(out)
}
