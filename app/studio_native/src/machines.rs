//! Явный набор полей списка компьютеров. Сервер дополнительно ограничивает карточку участника проекта.
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

const FLAGS: &[&str] = &[
    "agent_update",
    "agent_update_cancel",
    "images",
    "chat_state",
    "mcp",
    "chat_control",
    "attachments",
    "large_attachments",
    "project_activity",
    "project_summary",
    "metadata_cache",
    "visualizations",
    "visualization_images",
    "history_images",
    "computer_info",
    "software_versions",
    "software_update_all",
    "software_installations",
    "self_check",
    "agent_log",
    "desktop",
    "file_stats",
    "file_operations",
    "file_suggestions",
    "file_upload",
    "file_search",
    "skills",
    "chat_search",
    "queue_edit",
    "unsent_recovery",
    "chat_fork",
    "subagents",
    "worktrees",
    "project_create",
    "project_mirror",
    "subscription_usage",
    "usage_reset",
    "claude_usage_reset",
    "opencode_usage",
    "opencode_features",
    "deepseek_usage",
    "answer_takeover",
    "chat_manage",
    "project_sharing",
];

#[pyfunction]
pub fn machine_card<'py>(
    row: &Value<'py>,
    hello: &Dict<'py>,
    online: bool,
    owned: bool,
    version: &Value<'py>,
    limits: &Dict<'py>,
    engines: Vec<String>,
) -> PyResult<Dict<'py>> {
    let py = hello.py();
    let platform = match hello.get_item("platform")? {
        Some(p) if p.is_truthy()? => p,
        _ => row.get_item("platform")?,
    };
    let flag = |name: &str| hello.call_method1("get", (name, false));
    let terminal = hello.call_method1("get", ("platform",))?.eq("linux")?
        && flag("terminal")?.is(PyBool::new(py, true));
    let card = obj!(py, "online"=>online,"has_pin"=>row.get_item("has_pin")?.is_truthy()?,
        "platform"=>platform,"terminal"=>terminal,"agent_version"=>hello.get_item("agent_version")?,
        "latest_version"=>version,"limits"=>limits,"defaults"=>hello.call_method1("get",("defaults",PyDict::new(py)))?);
    for key in [
        "id",
        "name",
        "cc_version",
        "projects_root",
        "created",
        "last_seen",
    ] {
        card.set_item(key, row.get_item(key)?)?;
    }
    for key in ["models", "efforts"] {
        card.set_item(key, hello.call_method1("get", (key, PyList::empty(py)))?)?;
    }
    for &key in FLAGS {
        card.set_item(key, flag(key)?)?;
    }
    if owned && flag("bridge_terminal")?.is(PyBool::new(py, true)) {
        card.set_item("bridge_terminal", true)?;
    }
    card.set_item(
        "codex_prompt_revert",
        owned && flag("codex_prompt_revert")?.is_truthy()?,
    )?;
    if flag("antigravity_usage")?.is_truthy()? {
        card.set_item("antigravity_usage", true)?;
    }
    for key in std::iter::once("claude_installed").chain(engines.iter().map(String::as_str)) {
        if let Some(value) = hello.get_item(key)? {
            card.set_item(key, value)?;
        }
    }
    Ok(card)
}
