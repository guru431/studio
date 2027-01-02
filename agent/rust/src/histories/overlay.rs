//! Перевод строк Web/Desktop в профиль ACP. Содержимое ключей и пути остаются
//! у адаптера, ядро запрашивает только признак наличия переменной у провайдера.
use super::get;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PyString};

const CLIENT: &str = "@deepseek-ai/dsh-mcp-client";
const MANAGER: &str = "@deepseek-ai/dsh-mcp-manager";
const JS: &str = "\0js";

struct Entry<'py> {
    row: Bound<'py, PyDict>,
    name: Bound<'py, PyAny>,
    inserted: bool,
}

impl<'py> Entry<'py> {
    fn new(raw: Bound<'py, PyAny>, inserted: bool) -> PyResult<Self> {
        let py = raw.py();
        let row = raw
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(py));
        let mut name = get(&row, "id")?;
        if inserted && !name.is_instance_of::<PyString>() {
            name = get(&row, "name")?;
        }
        if !name.is_instance_of::<PyString>() || !name.is_truthy()? {
            name = PyString::new(py, "?").into_any();
        }
        Ok(Self {
            row,
            name,
            inserted,
        })
    }

    fn config(&self) -> PyResult<Bound<'py, PyDict>> {
        Ok(get(&self.row, "config")?
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(self.row.py())))
    }

    fn kind(&self) -> PyResult<Option<&'static str>> {
        if self.inserted {
            return Ok(get(&self.row, "name")?.eq(CLIENT)?.then_some(CLIENT));
        }
        for kind in [
            "llm-pi-ai",
            "llm-deepseek",
            "llm-deepseek-account",
            "agent-default-model",
            "mcp-manager",
            "permission",
        ] {
            if self.name.eq(kind)? {
                return Ok(Some(kind));
            }
        }
        Ok(None)
    }

    fn owned(&self, own: &Bound<'py, PySet>, kind: &str) -> PyResult<bool> {
        if self.inserted {
            let id = get(&self.row, "id")?;
            return Ok(id.is_instance_of::<PyString>() && own.contains(id)?);
        }
        Ok(own.contains(&self.name)? || (kind == "agent-default-model" && own.contains("acp")?))
    }
}

fn entries<'py>(document: &Bound<'py, PyAny>) -> PyResult<Vec<Entry<'py>>> {
    let mut result = Vec::new();
    if let Ok(rows) = document.cast::<PyList>() {
        for row in rows {
            if let Ok(dict) = row.cast::<PyDict>()
                && let Some(inserts) = dict.get_item("insert")?
            {
                if let Ok(items) = inserts.cast::<PyList>() {
                    for item in items {
                        result.push(Entry::new(item, true)?);
                    }
                } else {
                    result.push(Entry::new(inserts, true)?);
                }
            } else {
                result.push(Entry::new(row, false)?);
            }
        }
    }
    Ok(result)
}

// Помощник Node помечает !!js на любом уровне. Строки с вычислениями
// пропускаем целиком, не подставляя значения из недоверенного документа.
fn has_js(entry: &Bound<'_, PyDict>) -> PyResult<bool> {
    let mut pending = vec![entry.clone().into_any()];
    while let Some(value) = pending.pop() {
        if let Ok(dict) = value.cast::<PyDict>() {
            if dict.contains(JS)? {
                return Ok(true);
            }
            pending.extend(dict.iter().map(|(_, value)| value));
        } else if let Ok(list) = value.cast::<PyList>() {
            pending.extend(list.iter());
        }
    }
    Ok(false)
}

type Overlay<'py> = (Bound<'py, PyList>, Bound<'py, PyList>);

#[pyfunction]
#[pyo3(signature=(documents, keys, presets, summary, *, mcp, permission))]
fn deepseek_overlay<'py>(
    documents: &Bound<'py, PyAny>,
    keys: &Bound<'py, PyAny>,
    presets: Option<&Bound<'py, PyDict>>,
    summary: &Bound<'py, PyAny>,
    mcp: bool,
    permission: bool,
) -> PyResult<Overlay<'py>> {
    let py = documents.py();
    let own = PySet::empty(py)?;
    let urls = PyList::empty(py);
    let mut source = Vec::new();
    for (index, document) in documents.try_iter()?.enumerate() {
        let rows = entries(&document?)?;
        for entry in &rows {
            let id = get(&entry.row, "id")?;
            if index > 0 && id.is_instance_of::<PyString>() {
                own.add(&id)?;
            }
            if !entry.inserted && id.eq("llm-deepseek")? {
                let value = get(entry.config()?.as_any(), "baseURL")?;
                if value.is_instance_of::<PyString>() {
                    let url = value.call_method0("strip")?;
                    if url.is_truthy()? {
                        urls.append(url)?;
                    }
                }
            }
        }
        if index == 0 {
            source = rows;
        }
    }

    // Модель может предшествовать объявлению провайдера. Сначала определяем,
    // какие провайдеры недоступны, затем формируем наложение в исходном порядке.
    let dropped = PySet::empty(py)?;
    let unavailable = PySet::empty(py)?;
    for (index, entry) in source.iter().enumerate() {
        if entry.kind()? != Some("llm-pi-ai") || own.contains(&entry.name)? || has_js(&entry.row)? {
            continue;
        }
        let config = entry.config()?;
        if let Ok(providers) = get(&config, "providers")?.cast::<PyDict>() {
            for (provider, spec) in providers {
                let env = get(&spec, "apiKeyEnv")?;
                if env.is_instance_of::<PyString>()
                    && env.is_truthy()?
                    && !keys.call1((env,))?.is_truthy()?
                {
                    dropped.add((index, &provider))?;
                    unavailable.add(provider)?;
                }
            }
        }
    }

    let rows = PyList::empty(py);
    for (index, entry) in source.iter().enumerate() {
        let skip = |reason: &str| summary.call_method1("skip", (&entry.name, reason));
        let Some(kind) = entry.kind()? else {
            skip("unknown")?;
            continue;
        };
        if has_js(&entry.row)? {
            skip("unreadable")?;
            continue;
        }
        if entry.owned(&own, kind)? {
            skip("acp_own")?;
            continue;
        }
        let config = entry.config()?;
        match kind {
            "llm-pi-ai" => {
                let mut row = entry.row.clone();
                if let Ok(providers) = get(&config, "providers")?.cast::<PyDict>() {
                    let kept = PyDict::new(py);
                    for (provider, spec) in providers {
                        if dropped.contains((index, &provider))? {
                            let name = entry.name.add(":")?.add(provider)?;
                            summary.call_method1("skip", (name, "env_key"))?;
                        } else {
                            kept.set_item(provider, spec)?;
                        }
                    }
                    if !providers.is_empty() && kept.is_empty() && config.len() == 1 {
                        continue;
                    }
                    row = row.copy()?;
                    let config = config.copy()?;
                    config.set_item("providers", kept)?;
                    row.set_item("config", config)?;
                }
                rows.append(row)?;
            }
            "agent-default-model" => {
                let provider = get(&config, "provider")?;
                let model = get(&config, "model")?;
                if provider.is_instance_of::<PyString>() && unavailable.contains(&provider)? {
                    skip("env_key")?;
                    continue;
                }
                rows.append(&entry.row)?;
                if provider.is_instance_of::<PyString>() && model.is_instance_of::<PyString>() {
                    let settings = row!(py, "provider" => provider, "model" => model);
                    rows.append(row!(py, "id" => "acp", "config" => settings))?;
                }
            }
            "mcp-manager" | CLIENT => {
                if mcp {
                    let item = if kind == CLIENT {
                        entry.row.clone()
                    } else {
                        let item = row!(py, "id" => "mcp-manager", "name" => MANAGER, "inject" => vec!["credentials"], "config" => config);
                        let disabled = get(&entry.row, "disabled")?;
                        if disabled.is_instance_of::<PyBool>() {
                            item.set_item("disabled", disabled)?;
                        }
                        item
                    };
                    rows.append(row!(py, "insert" => PyList::new(py, [item])?))?;
                }
            }
            "permission" => {
                let settings = if get(&config, "presets")?.is_instance_of::<PyDict>() {
                    config
                } else {
                    let key = get(&config, "defaultPreset")?;
                    let Some(presets) = presets else {
                        skip("unreadable")?;
                        continue;
                    };
                    if !key.is_instance_of::<PyString>() || !presets.contains(&key)? {
                        skip("unreadable")?;
                        continue;
                    }
                    row!(py, "presets" => presets, "defaultPreset" => key)
                };
                if permission {
                    rows.append(row!(py, "id" => "permission", "config" => settings))?;
                }
            }
            _ => rows.append(&entry.row)?,
        }
        summary.call_method1("apply", (&entry.name,))?;
    }
    Ok((rows, urls))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("DEEPSEEK_JS", JS)?;
    module.add_function(wrap_pyfunction!(deepseek_overlay, module)?)
}
