//! Серверный каталог полей hello, прав движков и HTTP-статусов протокола.
//! Страница настроек и разбор входящего кадра используют одни ограничения.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyTuple};

const FLAGS: &[&str] = &[
    "images",
    "chat_state",
    "chat_control",
    "attachments",
    "large_attachments",
    "project_activity",
    "subscription_usage",
    "usage_reset",
    "claude_usage_reset",
    "opencode_usage",
    "project_summary",
    "metadata_cache",
    "file_stats",
    "file_operations",
    "mcp",
    "file_suggestions",
    "chat_search",
    "queue_edit",
    "steer_receipts",
    "unsent_recovery",
    "chat_fork",
    "subagents",
    "worktrees",
    "project_create",
    "project_mirror",
    "project_mirror_discovery",
    "mirror_exclude",
    "mirror_groups",
    "mirror_file_revisions",
    "mirror_exclude_patterns",
    "pin_timeout",
    "agent_update",
    "agent_update_cancel",
    "computer_info",
    "software_versions",
    "software_update_all",
    "desktop",
    "terminal",
    "bridge_terminal",
    "visualizations",
    "passive_requests",
    "history_images",
    "project_sharing",
    "completions",
    "visualization_scope",
    "visualization_images",
    "opencode_features",
    "codex_models",
    "opencode_models",
    "account_disabled",
    "git_compare",
    "file_upload",
    "file_search",
    "software_installations",
    "deepseek_models",
    "antigravity_models",
    "pi_models",
    "deepseek_usage",
    "antigravity_usage",
    "self_check",
    "agent_log",
    "open_asks",
    "answer_takeover",
    "chat_manage",
    "file_upload_parts",
    "file_read_parts",
    "codex_prompt_revert",
    "claude_models",
    "claude_installed",
    "chat_search_all",
    "skills",
    "android_v1",
    "desktop_touch",
    "android_system",
    "android_projects",
];
const EVENTS: &[&str] = &[
    "text",
    "step",
    "result",
    "ask",
    "asked",
    "snapshot",
    "done",
    "settings",
    "context",
    "activity",
    "input_accepted",
    "followup",
    "followup_sent",
    "followup_removed",
    "queue",
    "ownership",
    "step_update",
    "progress",
];

fn fields<'py>(py: Python<'py>, values: &[(&str, &[&str])]) -> PyResult<Bound<'py, PyDict>> {
    let output = PyDict::new(py);
    for &(key, items) in values {
        output.set_item(key, PyTuple::new(py, items)?)?;
    }
    Ok(output)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    let access = fields(
        py,
        &[
            (
                "codex",
                &["read-only", "workspace-write", "danger-full-access"],
            ),
            (
                "claude",
                &[
                    "default",
                    "auto",
                    "acceptEdits",
                    "plan",
                    "bypassPermissions",
                    "dontAsk",
                ],
            ),
            ("opencode", &["default", "auto"]),
            (
                "deepseek",
                &[
                    "default",
                    "read-only",
                    "workspace-write",
                    "danger-full-access",
                ],
            ),
            ("antigravity", &["default", "danger-full-access"]),
            ("pi", &["default", "read-only", "danger-full-access"]),
        ],
    )?;
    access.set_item("studio", access.as_any().get_item("claude")?)?;
    m.add("BRIDGE_ACCESS", access)?;
    let status = PyDict::new(py);
    for (code, value) in [
        ("closed", 409),
        ("pin", 403),
        ("pin_locked", 403),
        ("pin_needed", 409),
        ("not_found", 404),
        ("outside", 403),
        ("stale_frame", 409),
        ("permission_revoked", 403),
        ("phone_locked", 409),
        ("too_large", 413),
        ("binary", 415),
        ("conflict", 409),
        ("busy", 409),
        ("running", 409),
        ("idle", 409),
        ("gone", 410),
        ("not_git", 409),
        ("git_unavailable", 409),
        ("invalid", 422),
        ("read_only", 409),
        ("unsupported", 409),
        ("owned", 409),
        ("exists", 409),
        ("desktop_disabled", 409),
        ("desktop_unavailable", 409),
        ("writer_active", 409),
        ("file_access", 403),
        ("error", 502),
    ] {
        status.set_item(code, value)?;
    }
    m.add("BRIDGE_STATUS", status)?;
    m.add("BRIDGE_EVENTS", PyFrozenSet::new(py, EVENTS)?)?;
    m.add("BRIDGE_FLAGS", PyTuple::new(py, FLAGS)?)?;
    m.add(
        "BRIDGE_FEATURES",
        fields(
            py,
            &[
                (
                    "antigravity",
                    &[
                        "rights",
                        "directories",
                        "mcp",
                        "fork",
                        "rename",
                        "delete",
                        "subagents",
                    ],
                ),
                (
                    "pi",
                    &[
                        "rights",
                        "mcp",
                        "fork",
                        "fork_point",
                        "rename",
                        "delete",
                        "steer",
                    ],
                ),
            ],
        )?,
    )?;
    let engines = ["opencode", "antigravity", "pi"];
    m.add("BRIDGE_ACP", PyTuple::new(py, engines)?)?;
    m.add(
        "BRIDGE_SKIPPED",
        ("unknown", "acp_own", "env_key", "unreadable"),
    )?;
    let patterns = py.import("re")?;
    let basic = patterns.call_method1("compile", (r"[A-Za-z0-9._:\[\]-]{1,100}",))?;
    let extended = patterns.call_method1("compile", (r"[A-Za-z0-9._:\[\]/@+-]{1,300}",))?;
    let effort = patterns.call_method1("compile", (r"[A-Za-z0-9._-]{1,64}",))?;
    let deepseek = patterns.call_method1(
        "compile",
        (r#"\["[^"\\\x00-\x1f]{1,150}","[^"\\\x00-\x1f]{1,150}"\]"#,),
    )?;
    let common = ["low", "medium", "high", "xhigh", "max"];
    let codex = ["none", "minimal"]
        .into_iter()
        .chain(common)
        .chain(["ultra", "persistent"])
        .collect::<Vec<_>>();
    let catalogs = PyDict::new(py);
    catalogs.set_item("claude", (50, &basic, PyTuple::new(py, common)?, 100))?;
    catalogs.set_item("codex", (50, basic, PyTuple::new(py, codex)?, 100))?;
    for engine in engines {
        catalogs.set_item(engine, (500, &extended, &effort, 300))?;
    }
    catalogs.set_item("deepseek", (500, deepseek, effort, 310))?;
    m.add("BRIDGE_CATALOGS", catalogs)?;
    Ok(())
}
