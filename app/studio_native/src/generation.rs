//! Параметры запроса, сообщения потока и сборка вызовов инструментов одного круга.
use crate::schema::{at, items, string};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyString};
use regex::Regex;
use std::collections::BTreeMap;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn profile_params<'py>(saved: &Dict<'py>, provider: &str) -> PyResult<Dict<'py>> {
    let out = PyDict::new(saved.py());
    for name in [
        "temperature",
        "top_p",
        "presence_penalty",
        "max_tokens",
        "top_k",
    ] {
        let wire = match (provider, name) {
            ("openai", "max_tokens") => "max_completion_tokens",
            ("openai", "top_k") => continue,
            _ => name,
        };
        if let Some(value) = saved.get_item(name)? {
            out.set_item(wire, value)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn thinking_mode(
    model: &str,
    host: &str,
    profile: &str,
    s06: bool,
    local: bool,
) -> &'static str {
    static ALWAYS: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"^(?:gpt-6|o[134](?:-|$|\n$)|gemini-[34]|glm-5\.3|kimi-k2\.7-code|gpt-5\.[0-9]+-pro)",
        )
        .unwrap()
    });
    static TOGGLE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^gpt-5\.[1245](?:-\d{4}-\d{2}-\d{2})?$").unwrap());
    if local
        || (s06
            && matches!(
                model.to_lowercase().as_str(),
                "qwen-flash-next" | "qwen-27b" | "qwen-27b-fast"
            ))
    {
        return "template";
    }
    let id = model.rsplit('/').next().unwrap_or_default().to_lowercase();
    let starts = |prefixes: &[&str]| prefixes.iter().any(|prefix| id.starts_with(prefix));
    if ALWAYS.is_match(&id) {
        return "";
    }
    if profile == "openrouter"
        && starts(&["gpt-5.", "deepseek-", "qwen", "gemini-2.5", "kimi-k2.5"])
    {
        return "router";
    }
    if profile == "openai" && TOGGLE.is_match(&id) {
        return "effort";
    }
    match host {
        "api.deepseek.com" if id.starts_with("deepseek-") => "native",
        "api.moonshot.ai" | "api.moonshot.cn" if starts(&["kimi-k2.5", "kimi-k2.6"]) => "native",
        "generativelanguage.googleapis.com" if id.starts_with("gemini-2.5-flash") => "effort",
        _ if matches!(profile, "srvllm" | "s06")
            && starts(&["ocg-deepseek-v4", "deepseek-v4", "deepseek-flash"]) =>
        {
            "deepseek_effort"
        }
        _ => "",
    }
}

#[pyfunction]
pub fn thinking_params<'py>(
    py: Python<'py>,
    mode: &str,
    enabled: bool,
    level: Option<&str>,
) -> PyResult<Dict<'py>> {
    let effort = if !enabled {
        "none"
    } else if mode == "deepseek_effort" {
        if level == Some("low") { "low" } else { "high" }
    } else {
        level.filter(|v| !v.is_empty()).unwrap_or("medium")
    };
    Ok(match mode {
        "template" => obj!(py,"chat_template_kwargs"=>obj!(py,"enable_thinking"=>enabled)),
        "native" => obj!(py,"thinking"=>obj!(py,"type"=>if enabled {"enabled"} else {"disabled"})),
        "router" => obj!(py,"reasoning"=>obj!(py,"effort"=>effort)),
        "effort" | "deepseek_effort" => obj!(py,"reasoning_effort"=>effort),
        _ => PyDict::new(py),
    })
}

#[pyfunction]
pub fn rejected_param(text: &str, params: &Dict<'_>, markers: Vec<String>) -> Option<String> {
    let lower = text.to_lowercase();
    if !markers.iter().any(|m| lower.contains(m)) {
        return None;
    }
    params
        .iter()
        .filter_map(|(k, _)| string(k))
        .find(|k| lower.contains(k))
}

const FIELDS: [&str; 6] = [
    "temperature",
    "top_p",
    "reasoning_effort",
    "top_k",
    "min_p",
    "thinking_token_budget",
];

fn reported<'py>(key: &str, v: Value<'py>) -> Option<Value<'py>> {
    match key {
        "temperature" | "top_p" | "min_p"
            if v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>() =>
        {
            let x = v.extract::<f64>().ok()?;
            let valid = match key {
                "temperature" => (0.0..=2.0).contains(&x),
                "top_p" => x > 0.0 && x <= 1.0,
                _ => (0.0..=1.0).contains(&x),
            };
            valid.then(|| PyFloat::new(v.py(), x).into_any())
        }
        "reasoning_effort"
            if matches!(
                v.extract::<&str>().ok()?,
                "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max"
            ) =>
        {
            Some(v)
        }
        "top_k" | "thinking_token_budget"
            if v.is_exact_instance_of::<PyInt>()
                && v.ge(if key == "top_k" { -1 } else { 0 }).ok()? =>
        {
            Some(v)
        }
        _ => None,
    }
}

/// Retain only well-typed parameter values explicitly reported by a provider.
#[pyfunction]
pub fn reported_params<'py>(raw: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(raw.py());
    for key in FIELDS {
        if let Some(v) = at(raw, &[key]).and_then(|v| reported(key, v)) {
            out.set_item(key, v)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn sampling_catalog<'py>(raw: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = raw.py();
    let out = PyDict::new(py);
    for key in FIELDS {
        let Some(spec) = at(raw, &[key]).filter(|v| v.is_instance_of::<PyDict>()) else {
            continue;
        };
        let supported = match at(&spec, &["supported"]).filter(|v| !v.is_none()) {
            None => None,
            Some(v) if v.is_exact_instance_of::<PyBool>() => Some(v.is_truthy()?),
            _ => continue,
        };
        let default = at(&spec, &["default"])
            .filter(|_| supported != Some(false))
            .and_then(|v| reported(key, v));
        let field = obj!(py, "supported"=>supported,"default"=>&default);
        if default.is_none() && supported == Some(true) {
            if let Some(mode) = at(&spec, &["default_mode"]).and_then(string) {
                if matches!(
                    (key, mode.as_str()),
                    ("thinking_token_budget", "automatic" | "unlimited")
                        | ("reasoning_effort", "template")
                ) {
                    field.set_item("default_mode", mode)?;
                }
            }
        }
        out.set_item(key, field)?;
    }
    Ok(out)
}

type Choice<'py> = (
    Option<Value<'py>>,
    Option<Value<'py>>,
    Option<Value<'py>>,
    Option<Value<'py>>,
);
fn nonempty<'py>(row: &Value<'py>, path: &[&str]) -> Option<Value<'py>> {
    at(row, path).filter(|v| v.is_instance_of::<PyString>() && v.len().unwrap_or_default() != 0)
}

#[pyfunction]
pub fn stream_choices<'py>(chunk: &Dict<'py>) -> PyResult<Vec<Choice<'py>>> {
    Ok(items(chunk.get_item("choices")?)
        .filter(|row| row.is_instance_of::<PyDict>())
        .map(|row| {
            let thought = nonempty(&row, &["delta", "reasoning_content"])
                .or_else(|| nonempty(&row, &["delta", "reasoning"]));
            (
                thought,
                nonempty(&row, &["delta", "content"]),
                at(&row, &["delta", "tool_calls"]),
                nonempty(&row, &["finish_reason"]),
            )
        })
        .collect())
}

#[derive(Default)]
struct Call {
    id: String,
    name: String,
    arguments: String,
}

#[derive(Default)]
#[pyclass]
pub struct ToolCalls {
    calls: BTreeMap<u8, Call>,
    // Лимит общий для всех индексов. Не пересчитываем длину накопленных строк на каждом фрагменте.
    chars: usize,
}

#[pymethods]
impl ToolCalls {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    pub(super) fn extend(&mut self, rows: &Value<'_>) -> PyResult<bool> {
        for row in items(Some(rows.clone())).filter(|v| v.is_instance_of::<PyDict>()) {
            let index = match at(&row, &["index"]).filter(|v| v.is_instance_of::<PyInt>()) {
                Some(v) => match v.extract::<u8>() {
                    Ok(i) if i < 64 => i,
                    _ => return Ok(false),
                },
                None => 0,
            };
            let id = at(&row, &["id"]);
            let name = at(&row, &["function", "name"]);
            for v in [&id, &name].into_iter().flatten() {
                if v.str()?.len()? > 256 {
                    return Ok(false);
                }
            }
            let piece =
                at(&row, &["function", "arguments"]).filter(|s| s.is_instance_of::<PyString>());
            let added = piece.as_ref().map(|s| s.len()).transpose()?.unwrap_or(0);
            if added > 256 * 1024 - self.chars {
                return Ok(false);
            }
            let call = self.calls.entry(index).or_default();
            if call.id.is_empty() {
                call.id = id.and_then(string).unwrap_or_default();
            }
            if call.name.is_empty() {
                call.name = name.and_then(string).unwrap_or_default();
            }
            if let Some(piece) = piece {
                call.arguments.push_str(piece.extract()?);
                self.chars += added;
            }
        }
        Ok(true)
    }

    fn finish(&mut self) -> Vec<(String, String, String)> {
        self.chars = 0;
        std::mem::take(&mut self.calls)
            .into_values()
            .map(|c| (c.id, c.name, c.arguments))
            .collect()
    }
}

#[pyfunction]
pub fn stream_json<'py>(py: Python<'py>, data: &str) -> PyResult<Value<'py>> {
    crate::mcp::rpc_json(py, data.as_bytes(), 512)
}
