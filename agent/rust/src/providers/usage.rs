//! Счётчики CLI и граница контекста. Учитываем кэш только там, где он вынесен из входа.
use super::*;
use pyo3::types::PyFloat;

#[pyfunction]
pub(super) fn token_usage<'py>(raw: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let Ok(data) = raw.cast::<PyDict>() else {
        return Ok(None);
    };
    let keys: &[(&str, &[&str])] = &[
        ("total", &["total_tokens", "totalTokens"]),
        ("input", &["input_tokens", "inputTokens"]),
        ("output", &["output_tokens", "outputTokens"]),
        (
            "cached",
            &[
                "cache_read_input_tokens",
                "cached_input_tokens",
                "cachedInputTokens",
                "cachedReadTokens",
            ],
        ),
        (
            "cache_write",
            &["cache_creation_input_tokens", "cachedWriteTokens"],
        ),
        (
            "reasoning",
            &["reasoning_output_tokens", "reasoningOutputTokens"],
        ),
    ];
    let values = PyDict::new(raw.py());
    for &(name, fields) in keys {
        for &key in fields {
            let v = data.field(key)?;
            if v.is_exact_instance_of::<PyInt>() && v.ge(0)? {
                values.set_item(name, v)?;
                break;
            }
        }
    }
    if !values.contains("total")? && values.contains("input")? && values.contains("output")? {
        let mut total = values.field("input")?.add(values.field("output")?)?;
        // Python хранит счётчики как целые произвольной разрядности.
        if data.contains("cache_read_input_tokens")?
            || data.contains("cache_creation_input_tokens")?
            || data.contains("cachedReadTokens")?
            || data.contains("cachedWriteTokens")?
        {
            for key in ["cached", "cache_write"] {
                if let Some(v) = values.get_item(key)? {
                    total = total.add(v)?;
                }
            }
        }
        values.set_item("total", total)?;
    }
    Ok((!values.is_empty()).then_some(values))
}

#[pyfunction(signature=(used, limit, usage=None))]
pub(super) fn provider_context<'py>(
    used: &Obj<'py>,
    limit: &Obj<'py>,
    usage: Option<&Obj<'py>>,
) -> PyResult<Option<Dict<'py>>> {
    if !used.is_exact_instance_of::<PyInt>()
        || !limit.is_exact_instance_of::<PyInt>()
        || used.lt(0)?
        || limit.le(0)?
    {
        return Ok(None);
    }
    let py = used.py();
    let percent = used.mul(100)?.div(limit)?.call_method1("__round__", (1,))?;
    let result = row!(py,"used"=>used,"limit"=>limit);
    if percent.ge(100)? {
        result.set_item("percent", 100)?;
    } else {
        result.set_item("percent", percent)?;
    }
    if usage
        .map(PyAnyMethods::is_truthy)
        .transpose()?
        .unwrap_or(false)
    {
        result.set_item("usage", usage)?;
    }
    Ok(Some(result))
}

#[pyfunction]
fn claude_cache_ttl(usage: &Obj<'_>) -> PyResult<Option<u32>> {
    let Ok(data) = usage.cast::<PyDict>() else {
        return Ok(None);
    };
    let cache = data.object("cache_creation")?;
    for (name, ttl) in [
        ("ephemeral_5m_input_tokens", 300),
        ("ephemeral_1h_input_tokens", 3600),
    ] {
        let v = cache.field(name)?;
        if v.is_exact_instance_of::<PyInt>() && v.gt(0)? {
            return Ok(Some(ttl));
        }
    }
    Ok(None)
}

#[pyfunction]
fn acp_usage<'py>(raw: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let Ok(data) = raw.cast::<PyDict>() else {
        return Ok(None);
    };
    let fields = data.copy()?;
    fields.set_item("reasoningOutputTokens", data.field("thoughtTokens")?)?;
    token_usage(&fields)
}

#[pyfunction(signature=(update, previous=None))]
pub(super) fn acp_context<'py>(
    update: &Dict<'py>,
    previous: Option<&Dict<'py>>,
) -> PyResult<Option<Dict<'py>>> {
    let Some(current) = provider_context(&update.field("used")?, &update.field("size")?, None)?
    else {
        return Ok(previous.cloned());
    };
    let merged = match previous {
        Some(prev) => {
            let merged = prev.copy()?;
            merged.update(current.as_mapping())?;
            merged
        }
        None => current,
    };
    let cost = update.object("cost")?;
    let amount = cost.field("amount")?;
    if (amount.is_exact_instance_of::<PyInt>() || amount.is_exact_instance_of::<PyFloat>())
        && amount.extract::<f64>()?.is_finite()
        && amount.ge(0)?
        && cost.field("currency")?.eq("USD")?
    {
        merged.set_item("cost", row!(update.py(),"amount"=>amount,"currency"=>"USD"))?;
    }
    Ok(Some(merged))
}

// В первом событии для хода есть последнее приращение и итог всего потока.
// Предыдущее значение далее монотонно даже при запоздалых и повторных событиях.
#[pyfunction]
pub(super) fn codex_increment<'py>(
    usage: &Dict<'py>,
    total: Option<&Dict<'py>>,
    accounted: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let increment = PyDict::new(usage.py());
    let Some(total) = total else {
        return Ok(increment);
    };
    let latest = token_usage(&usage.field("last")?)?;
    for key in ["total", "output"] {
        let Some(count) = total.get_item(key)? else {
            continue;
        };
        if let Some(prev) = accounted.get_item(key)? {
            if count.lt(&prev)? {
                continue;
            }
            increment.set_item(key, count.sub(prev)?)?;
        } else {
            let Some(ref recent) = latest else { continue };
            let Some(delta) = recent.get_item(key)? else {
                continue;
            };
            if count.lt(&delta)? {
                continue;
            }
            increment.set_item(key, delta)?;
        }
        accounted.set_item(key, count)?;
    }
    Ok(increment)
}

#[pyfunction]
fn codex_rollout<'py>(lines: &List<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = lines.py();
    let loads = py.import("json")?.getattr("loads")?;
    let parse = py
        .import("datetime")?
        .getattr("datetime")?
        .getattr("fromisoformat")?;
    let mut result: Option<Dict<'py>> = None;
    let mut collecting = true;
    let mut model = py.None().into_bound(py);
    let mut updated = None;
    for line in lines.iter().rev() {
        let row = match loads.call1((line,)) {
            Ok(value) => value,
            Err(error) if error.is_instance_of::<pyo3::exceptions::PyValueError>(py) => continue,
            Err(error) => return Err(error),
        };
        let Ok(row) = row.cast::<PyDict>() else {
            continue;
        };
        let payload = row.object("payload")?;
        if payload.field("type")?.eq("token_count")? {
            if !collecting {
                continue;
            }
            let info = payload.object("info")?;
            let usage = token_usage(&info.field("total_token_usage")?)?;
            let Some(current) = provider_context(
                &info.object("last_token_usage")?.field("total_tokens")?,
                &info.field("model_context_window")?,
                usage.as_ref().map(Bound::as_any),
            )?
            else {
                continue;
            };
            if result.is_some() && !current.eq(&result)? {
                if !model.is_none() {
                    break;
                }
                collecting = false;
                continue;
            }
            // Повторная сводка не продлевает кэш. Важна первая запись последнего изменения.
            result = Some(current);
            model = py.None().into_bound(py);
            updated = None;
            let stamp = row.field("timestamp")?;
            if !stamp.is_instance_of::<PyString>() {
                continue;
            }
            let parsed = match parse.call1((stamp,)) {
                Ok(date) => date,
                Err(error) if error.is_instance_of::<pyo3::exceptions::PyValueError>(py) => {
                    continue;
                }
                Err(error) => return Err(error),
            };
            if !parsed.getattr("tzinfo")?.is_none() {
                updated = Some(parsed.call_method0("timestamp")?.extract::<f64>()?);
            }
        } else if row.field("type")?.eq("turn_context")? && result.is_some() && model.is_none() {
            model = payload.field("model")?;
            if !collecting {
                break;
            }
        }
    }
    if let (Some(row), Some(time)) = (
        &result,
        updated.filter(|&t| t > 0. && model.is_instance_of::<PyString>()),
    ) {
        row.set_item("cache", row!(py,"updated_at"=>time,"model"=>model))?;
    }
    Ok(result)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        token_usage,
        provider_context,
        claude_cache_ttl,
        acp_usage,
        acp_context,
        codex_increment,
        codex_rollout
    )
}
