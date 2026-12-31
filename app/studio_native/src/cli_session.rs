//! Профиль Studio CLI, результат пробы и порционная выдача ответов Messages и count_tokens.
use crate::{
    cli::cli_warning,
    schema::at,
    tool_models::{cli_android_profile, cli_profile},
};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use pyo3::exceptions::{PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cli_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cli_valid_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(cli_bind_profile, m)?)?;
    m.add_function(wrap_pyfunction!(cli_target_model, m)?)?;
    m.add_function(wrap_pyfunction!(cli_probe_result, m)?)?;
    m.add_function(wrap_pyfunction!(cli_check_plan, m)?)?;
    m.add_function(wrap_pyfunction!(cli_check_reply, m)?)?;
    m.add_function(wrap_pyfunction!(cli_response_status, m)?)?;
    m.add_class::<CliChunks>()
}

#[pyfunction]
pub(super) fn cli_settings<'py>(
    settings: &Value<'py>,
    enabled: bool,
    has_token: bool,
    reenter: bool,
    vision: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let result = crate::agent_json::json_decode(settings)?.cast_into::<PyDict>()?;
    result.set_item("enabled", enabled)?;
    result.set_item("token_set", has_token && !reenter)?;
    result.set_item("vision_model", vision)?;
    if reenter {
        result.set_item("reenter", true)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn cli_valid_endpoint(url: &str, target: &Value<'_>) -> PyResult<bool> {
    // Схема и путь должны совпадать с тем, как URL видит клиент httpx.
    Ok(url.is_empty()
        || matches!(
            target.getattr("scheme")?.extract::<&str>()?,
            "http" | "https"
        ) && target.getattr("host")?.is_truthy()?
            && !target.getattr("userinfo")?.is_truthy()?
            && target.getattr("path")?.eq("/")?
            && url
                .bytes()
                .all(|b| b.is_ascii_graphic() && !matches!(b, b'@' | b'?' | b'#')))
}

#[pyfunction]
pub(super) fn cli_bind_profile<'py>(
    args: &Dict<'py>,
    data: &Value<'py>,
    models: &Dict<'py>,
    efforts: &Bound<'py, PyTuple>,
    android: bool,
    vision: &Value<'py>,
) -> PyResult<()> {
    let model = data.get_item("model")?;
    let choice = args.call_method1("get", ("model",))?;
    let effort = args.call_method1("get", ("effort",))?;
    if !choice.is_none() && !choice.eq(&model)?
        || !effort.is_none() && !efforts.contains(&effort)?
    {
        return Err(PyValueError::new_err("model"));
    }
    args.set_item("model", model)?;
    if android {
        args.set_item(
            "android_profile",
            cli_android_profile(data, &effort, vision)?,
        )?;
    } else {
        args.set_item("studio_settings", cli_profile(data, models)?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cli_target_model<'py>(
    model: &Value<'py>,
    android: bool,
    owner: bool,
    purpose: &Value<'py>,
    vision: &Value<'py>,
) -> PyResult<Value<'py>> {
    if android {
        if !owner || !(purpose.eq("agent")? || purpose.eq("vision")?) {
            return Err(PyPermissionError::new_err(()));
        }
        if purpose.eq("vision")? {
            if !vision.is_truthy()? {
                return Err(PyPermissionError::new_err(()));
            }
            if !vision.eq("main")? {
                return Ok(vision.clone());
            }
        }
    } else if !purpose.is_none() {
        return Err(PyPermissionError::new_err(()));
    }
    Ok(model.clone())
}

#[pyfunction]
pub(super) fn cli_probe_result<'py>(
    content: &Value<'py>,
    kind: Option<&str>,
    changed: bool,
    model: &Value<'py>,
    context: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = content.py();
    if content.is_instance_of::<PyString>() {
        return Ok(obj!(py,"warning"=>content));
    }
    let warning = if changed {
        Some("changed")
    } else {
        cli_warning(content.cast()?, kind)
    };
    if let Some(reason) = warning {
        return Ok(obj!(py,"warning"=>reason));
    }
    Ok(obj!(py,"model"=>model,"context"=>context))
}

#[pyfunction]
pub(super) fn cli_check_plan<'py>(
    link: &Value<'py>,
    info: &Value<'py>,
    probe: bool,
    now: f64,
) -> PyResult<(bool, Value<'py>)> {
    let py = link.py();
    if !info.is_truthy()? {
        link.setattr("studio_warning", py.None())?;
        link.setattr("studio_verified", py.None())?;
    } else if probe {
        if at(&link.getattr("hello")?, &["studio"]).is_some_and(|s| s.is_truthy().unwrap_or(false))
            && !link.getattr("studio_checking")?.is_truthy()?
            && now - link.getattr("last_studio_probe")?.extract::<f64>()? >= 30.0
        {
            link.setattr("studio_checking", true)?;
            link.setattr("last_studio_probe", now)?;
            return Ok((true, info.clone()));
        }
        let cached = link.getattr("studio_verified")?;
        if cached.is_truthy()? {
            return Ok((false, cached));
        }
        let warning = link.getattr("studio_warning")?;
        if warning.is_truthy()? {
            return Ok((false, obj!(py,"warning"=>warning).into_any()));
        }
    }
    Ok((false, info.clone()))
}

#[pyfunction]
pub(super) fn cli_check_reply<'py>(
    link: &Value<'py>,
    rid: &Value<'py>,
    info: &Value<'py>,
    checked: bool,
) -> PyResult<Dict<'py>> {
    if checked {
        link.setattr("studio_warning", at(info, &["warning"]))?;
        link.setattr(
            "studio_verified",
            (info.is_truthy()? && info.contains("model")?).then_some(info),
        )?;
    }
    Ok(obj!(link.py(),"t"=>"studio_info","id"=>rid,"info"=>info))
}

#[pyfunction]
pub(super) fn cli_response_status(status: i64, content_type: &str) -> (i64, bool) {
    match status {
        200 => (200, content_type.starts_with("text/event-stream")),
        400..=599 => (status, false),
        _ => (502, false),
    }
}

// Не держим рядом с входным блоком все его кодированные части. Следующая нужна только после await send.
#[pyclass]
pub(super) struct CliChunks {
    data: Py<PyBytes>,
    offset: usize,
}

#[pymethods]
impl CliChunks {
    #[new]
    pub(super) fn new(data: Py<PyBytes>) -> Self {
        Self { data, offset: 0 }
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__(&mut self, py: Python<'_>) -> Option<String> {
        let data = self.data.bind(py).as_bytes();
        if self.offset >= data.len() {
            return None;
        }
        let next = (self.offset + 65536).min(data.len());
        let block = &data[self.offset..next];
        self.offset = next;
        Some(if block.len() >= 65536 {
            py.detach(|| STANDARD.encode(block))
        } else {
            STANDARD.encode(block)
        })
    }
}
