//! Настройки и каталог моделей Claude Code. Используем порядок уровней
//! протокола и сохраняем явный выбор пользователя поверх настроек проекта.
use super::{Row, Value, get, head};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

const LIMITS: [&str; 2] = [
    "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS",
    "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH",
];

#[pyfunction]
fn cli_drop_session_env(
    environ: &Value<'_>,
    names: &Value<'_>,
    prefixes: &Value<'_>,
    git: &Value<'_>,
    marks: &Value<'_>,
) -> PyResult<usize> {
    let mut drop = Vec::new();
    for item in environ.call_method0("items")?.try_iter()? {
        let item = item?;
        let key = item.get_item(0)?;
        let name = key.call_method0("upper")?;
        let mut foreign =
            names.contains(&name)? || name.call_method1("startswith", (prefixes,))?.is_truthy()?;
        if name.eq("TERM_PROGRAM")? {
            foreign = item.get_item(1)?.call_method0("lower")?.eq("vscode")?;
        } else if git.contains(&name)? {
            let path = item
                .get_item(1)?
                .call_method0("lower")?
                .call_method1("replace", ("/", "\\"))?;
            for mark in marks.try_iter()? {
                if path.contains(mark?)? {
                    foreign = true;
                    break;
                }
            }
        }
        if foreign {
            drop.push(key);
        }
    }
    for key in &drop {
        environ.del_item(key)?;
    }
    Ok(drop.len())
}

type Models<'py> = (Bound<'py, PyList>, Bound<'py, PyList>);

#[pyfunction]
fn cli_models<'py>(
    info: &Value<'py>,
    pattern: &Value<'py>,
    levels: &Value<'py>,
    limit: usize,
    label_max: usize,
) -> PyResult<Models<'py>> {
    let py = info.py();
    let models = PyList::empty(py);
    let efforts = PySet::empty(py)?;
    if let Ok(rows) = get(info, "models")?.cast::<PyList>() {
        for row in rows {
            let id = get(&row, "value")?;
            if !id.is_instance_of::<PyString>()
                || id.eq("default")?
                || !pattern.call_method1("fullmatch", (&id,))?.is_truthy()?
            {
                continue;
            }
            if models.len() < limit {
                let display = get(&row, "displayName")?;
                let label = if display.is_instance_of::<PyString>() && display.is_truthy()? {
                    &display
                } else {
                    &id
                };
                models.append(row!(py,"id"=>&id,"label"=>head(label,label_max)?))?;
            }
            if let Ok(supported) = get(&row, "supportedEffortLevels")?.cast::<PyList>() {
                for level in supported {
                    if level.is_instance_of::<PyString>() {
                        efforts.add(level)?;
                    }
                }
            }
        }
    }
    let ordered = PyList::empty(py);
    for level in levels.try_iter()? {
        let level = level?;
        if efforts.contains(&level)? {
            ordered.append(level)?;
        }
    }
    Ok((models, ordered))
}

#[pyfunction]
fn cli_subagent_limits<'py>(
    environment: &Value<'py>,
    documents: &Value<'py>,
) -> PyResult<Row<'py>> {
    let py = environment.py();
    let values = PyDict::new(py);
    for name in LIMITS {
        values.set_item(name, environment.call_method1("get", (name,))?)?;
    }
    for document in documents.try_iter()? {
        let env = get(&document?, "env")?;
        if let Ok(env) = env.cast::<PyDict>() {
            for name in LIMITS {
                if let Some(value) = env.get_item(name)? {
                    values.set_item(name, value)?;
                }
            }
        }
    }
    let limits = PyDict::new(py);
    for (name, value) in values {
        if let Ok(text) = value.extract::<String>()
            && (1..=9).contains(&text.len())
            && text.bytes().all(|c| c.is_ascii_digit())
            && text.bytes().any(|c| c != b'0')
        {
            limits.set_item(name, value)?;
        }
    }
    Ok(limits)
}

#[pyfunction]
fn cli_coding_prompt<'py>(limits: &Row<'py>) -> PyResult<Row<'py>> {
    let py = limits.py();
    let prompt = row!(py,"type"=>"preset","preset"=>"claude_code");
    let mut parts = Vec::new();
    let int = py.import("builtins")?.getattr("int")?;
    if let Some(n) = limits.get_item(LIMITS[0])? {
        let n = int.call1((n,))?;
        parts.push(format!("Run at most {n} subagents concurrently. When all slots are occupied, wait for an existing subagent to finish before spawning another; do not treat the limit as a reason to skip the remaining work or increase it."));
    }
    if let Some(n) = limits.get_item(LIMITS[1])? {
        let n = int.call1((n,))?;
        parts.push(format!("The maximum subagent spawn depth is {n} below the main agent. Include this limit when delegating; agents at the limit must do their work directly."));
    }
    if !parts.is_empty() {
        prompt.set_item("append", parts.join("\n"))?;
    }
    Ok(prompt)
}

#[pyfunction]
fn cli_settings<'py>(
    info: &Value<'py>,
    context: &Value<'py>,
    documents: &Value<'py>,
    model: &Value<'py>,
    effort: &Value<'py>,
    access: &Value<'py>,
    env_effort: &Value<'py>,
) -> PyResult<Row<'py>> {
    let py = info.py();
    let mut actual = get(context, "model")?;
    if !actual.is_truthy()? {
        let selected = if model.is_truthy()? {
            model.clone()
        } else {
            PyString::new(py, "default").into_any()
        };
        if let Ok(rows) = get(info, "models")?.cast::<PyList>() {
            for row in rows {
                if get(&row, "value")?.eq(&selected)? {
                    actual = get(&row, "resolvedModel")?;
                    break;
                }
            }
        }
        if !actual.is_truthy()? {
            actual = model.clone();
        }
    }
    let mut level = if effort.is_truthy()? {
        effort.clone()
    } else {
        env_effort.clone()
    };
    if !level.is_truthy()? {
        for document in documents.try_iter()? {
            let value = get(&document?, "effortLevel")?;
            if value.is_instance_of::<PyString>() {
                level = value;
            }
        }
        if !level.is_truthy()? {
            level = PyString::new(py, "auto").into_any();
        }
    }
    let mode = get(info, "current_permission_mode")?;
    Ok(
        row!(py,"model"=>actual,"effort"=>level,"access"=>if mode.is_truthy()? {mode} else {access.clone()}),
    )
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("SUBAGENT_LIMITS", (LIMITS[0], LIMITS[1]))?;
    module.add_function(wrap_pyfunction!(cli_drop_session_env, module)?)?;
    module.add_function(wrap_pyfunction!(cli_models, module)?)?;
    module.add_function(wrap_pyfunction!(cli_subagent_limits, module)?)?;
    module.add_function(wrap_pyfunction!(cli_coding_prompt, module)?)?;
    module.add_function(wrap_pyfunction!(cli_settings, module)?)
}
