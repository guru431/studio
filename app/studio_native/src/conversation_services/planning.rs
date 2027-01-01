//! Расчёт места для документов, изображений и пересказа, общий для
//! предпросмотра, отправки хода и повторных запросов.
use super::db;
use crate::artifacts::answer_files;
use crate::assistant_tools::summary_fits;
use crate::chat_submission::rejected;
use crate::context::{cap_images, chat_document, summary_plan};
use crate::dialog_preferences::dialog_context_text;
use crate::dialog_queries_live::{dialog_pending_scans, dialog_turn_snapshot};
use crate::sqlite::Obj;
use crate::turn_acceptance::turn_current_dialog;
use crate::turn_history::TurnHistory;
use pyo3::prelude::*;
use pyo3::types::{PyList, PySet, PyString, PyTuple};

type Budget = (Option<i64>, f64, i64, i64);
type Document = (String, &'static str, Vec<u8>);

#[pyfunction]
pub(crate) fn chat_current<'py>(
    user: &Obj<'py>,
    chat: &Obj<'py>,
    write: bool,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("chat_core")?;
    let row = turn_current_dialog(
        &db(py)?,
        user,
        chat,
        write,
        &app.getattr("chat_projects")?,
        &app.getattr("clock")?.getattr("NOW")?,
    )?;
    if row.is_none() {
        return Err(PyErr::from_value(app.call_method0("_gone")?));
    }
    Ok(row)
}

#[pyfunction]
fn chat_unprotected<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    if row.get_item("protected_used")?.is_truthy()? {
        let app = row.py().import("chat_core")?;
        return Err(rejected(
            &app,
            409,
            "protected",
            app.getattr("PROTECTED_OUT")?,
        )?);
    }
    Ok(row.clone())
}

#[pyfunction]
pub(crate) fn chat_prompt_base<'py>(
    user: &Obj<'py>,
    conn: Obj<'py>,
    role: Obj<'py>,
    project: Obj<'py>,
) -> PyResult<String> {
    let py = user.py();
    let app = py.import("chat_system")?;
    app.getattr("operations")?.call_method1("check", (user,))?;
    let reminder = if project.is_truthy()? {
        app.getattr("ARTIFACT_NOTE")?
    } else {
        PyString::new(py, "").into_any()
    };
    let labels = (
        app.getattr("ROLE_HEAD")?,
        PyString::new(py, "Инструкции пользователя для проекта:\n").into_any(),
        reminder,
        app.getattr("CUT")?,
    );
    let limits = (
        app.getattr("PROFILE_MAX")?.extract()?,
        app.getattr("roles")?.getattr("NAME_MAX")?.extract()?,
        app.getattr("ROLE_MAX")?.extract()?,
        8000,
    );
    let hooks = (
        app.getattr("today_line")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("profiles")?.getattr("text_of")?,
        app.getattr("chat_projects")?.getattr("owned")?,
        app.getattr("memory_block")?,
    );
    dialog_context_text(&db(py)?, user, (conn, role, project), labels, limits, hooks)
}

#[pyfunction]
pub(crate) fn chat_document_text<'py>(file: &Obj<'py>, cut: Option<&str>) -> PyResult<String> {
    let name = file.get_item("name")?;
    let name = name.extract::<&str>()?;
    if let Some(excerpt) = cut {
        return Ok(chat_document(name, Some(excerpt), true, None));
    }
    let text = file.get_item("text")?;
    let last = name
        .rsplit('/')
        .find(|s| !s.is_empty() && *s != ".")
        .unwrap_or("");
    let extension = last.rfind('.').filter(|i| *i > 0);
    let language = if let Some(at) = extension {
        let app = file.py().import("chat_core")?;
        let suffix = if last[..at].bytes().all(|b| b == b'.') {
            // Для имён, начинающихся несколькими точками, правило suffix
            // отличается в поддерживаемых версиях Python.
            app.call_method1("PurePosixPath", (last.to_lowercase(),))?
                .getattr("suffix")?
                .extract()?
        } else {
            last[at..].to_lowercase()
        };
        app.getattr("documents")?
            .getattr("LANG")?
            .call_method1("get", (suffix,))?
            .extract::<Option<String>>()?
    } else {
        None
    };
    Ok(chat_document(
        name,
        text.extract()?,
        false,
        language.as_deref(),
    ))
}

#[pyfunction]
pub(crate) fn chat_answer_files(
    py: Python<'_>,
    answer: &str,
    requested: &str,
) -> PyResult<Vec<Document>> {
    let app = py.import("chat_artifacts")?;
    let files = answer_files(
        py,
        answer,
        requested,
        app.getattr("MAX_FILES")?.extract()?,
        app.getattr("WEB_PREVIEW_MAX")?.extract()?,
        &app.getattr("PARSER")?,
    )?;
    Ok(files
        .into_iter()
        .map(|(name, data)| (name, "text/plain", data))
        .collect())
}

fn image_limit(py: Python<'_>, limit: i64) -> PyResult<(usize, String)> {
    let app = py.import("chat_core")?;
    let notice = if app.getattr("NO_IMAGES")?.eq(limit)? {
        app.getattr("CLEANER_DROPPED")?
    } else {
        app.getattr("DROPPED")?.call_method1("format", (limit,))?
    };
    Ok((limit.max(0) as usize, notice.extract()?))
}

#[pyfunction]
fn chat_limit_images(messages: &Bound<'_, PyList>, limit: i64) -> PyResult<()> {
    let py = messages.py();
    let (cap, notice) = image_limit(py, limit)?;
    cap_images(py, messages, cap, &notice)
}

#[pyfunction]
pub(crate) fn chat_history_input<'py>(
    chat: &Obj<'py>,
    upto: &Obj<'py>,
    model: Option<&str>,
    limit: i64,
) -> PyResult<TurnHistory> {
    let py = chat.py();
    let app = py.import("chat_core")?;
    let (cap, notice) = image_limit(py, limit)?;
    let mut unsent = app.getattr("UNSENT")?.extract::<Vec<String>>()?;
    unsent.push(
        app.getattr("upstream")?
            .getattr("DEPLOYMENT_DOWN")?
            .extract()?,
    );
    let checks = (
        unsent,
        app.getattr("CONTEXT_WORDS")?.extract()?,
        app.getattr("REFUSED")?.extract()?,
        cap,
        notice,
    );
    let formatters = (
        app.getattr("_document")?.unbind(),
        app.getattr("_for_history")?.unbind(),
    );
    dialog_turn_snapshot(
        &db(py)?,
        chat,
        upto,
        model,
        checks,
        &app.getattr("SUMMARY_BLOCK")?,
        formatters,
    )
}

#[pyfunction]
pub(crate) fn chat_scan_queue<'py>(
    user: &Obj<'py>,
    chat: &Obj<'py>,
    uploads: &Obj<'py>,
    target: &Obj<'py>,
    edit: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let removed = if edit.is_truthy()? {
        edit.getattr("remove_attachment_ids")?
    } else {
        PyTuple::empty(py).into_any()
    };
    dialog_pending_scans(
        &db(py)?,
        user,
        chat,
        uploads,
        target,
        &removed,
        &py.import("ocr")?.getattr("pending")?,
    )
}

#[pyfunction]
fn chat_excerpt_limits(
    py: Python<'_>,
    limit: Option<i64>,
    ratio: f64,
    extra: i64,
) -> PyResult<Budget> {
    let context = py.import("chat_context")?;
    let reserve = context.getattr("RESERVE_TOKENS")?.extract::<i64>()?;
    let inline = context
        .getattr("knowledge")?
        .getattr("INLINE_TOKENS")?
        .extract()?;
    Ok((
        limit.map(|n| n.saturating_sub(reserve)),
        ratio,
        extra,
        inline,
    ))
}

#[pyfunction]
fn chat_choose_excerpts<'py>(
    user: &Obj<'py>,
    source: (Obj<'py>, Obj<'py>, Option<String>, i64),
    system: &str,
    budget: (Option<i64>, f64, i64),
    kbs: bool,
    vectors: bool,
) -> PyResult<(Bound<'py, PySet>, Obj<'py>)> {
    let py = user.py();
    let app = py.import("chat_context")?;
    let (chat, upto, model, cap) = source;
    let history = chat_history_input(&chat, &upto, model.as_deref(), cap)?;
    let guess = app.getattr("EXCERPT_GUESS")?.cast_into::<PyString>()?;
    let estimate = if kbs {
        guess.extract::<String>()?
    } else {
        String::new()
    };
    let knowledge = app.getattr("knowledge")?;
    let hooks = (
        knowledge.getattr("adopt")?,
        knowledge.getattr("release")?,
        vectors,
    );
    let limits = chat_excerpt_limits(py, budget.0, budget.1, budget.2)?;
    history.plan(user, system, limits, (estimate, guess), hooks)
}

#[pyfunction]
pub(crate) fn chat_can_summarize(
    conn: &Obj<'_>,
    messages: &Obj<'_>,
    limit: &Obj<'_>,
    ratio: f64,
    extra: i64,
    mcp: bool,
) -> PyResult<bool> {
    if !mcp
        && (conn.is_none()
            || !conn.getattr("proxied")?.is_truthy()?
            || conn.getattr("cleaner")?.is_truthy()?)
    {
        return Ok(false);
    }
    let limits = conn.py().import("chat_limits")?;
    summary_fits(
        messages.cast()?,
        limit.extract()?,
        ratio,
        extra,
        limits.getattr("RESERVE_TOKENS")?.extract()?,
        limits.getattr("SUMMARY_TOKENS")?.extract()?,
        limits.getattr("SUMMARY_THRESHOLD")?.extract()?,
    )
}

#[pyfunction]
pub(crate) fn chat_plan_summary(
    turns: &Obj<'_>,
    limit: i64,
    rate: f64,
    tool: &Obj<'_>,
    seed: &Obj<'_>,
) -> PyResult<Option<(String, i64)>> {
    let py = turns.py();
    let limits = py.import("chat_limits")?;
    let layout = if tool.is_truthy()? {
        py.import("mcp_sections")?
            .call_method1("chat_text_layout", (tool,))?
            .extract()?
    } else {
        (None, None, 0)
    };
    let ending = limits
        .getattr("SUMMARY_END")?
        .len()?
        .max(limits.getattr("SUMMARY_REPAIR")?.len()?);
    let budget = (
        limits.getattr("RESERVE_TOKENS")?.extract()?,
        limits.getattr("SUMMARY_TOKENS")?.extract()?,
        limits.getattr("SUMMARY_NOTE")?.len()? as i64,
        ending as i64,
        limits.getattr("SUMMARY_ROUNDS")?.extract()?,
        limits.getattr("RATIO_RANGE")?.get_item(0)?.extract()?,
    );
    summary_plan(py, turns, limit, rate, layout, seed.len()? as i64, budget)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_current, m)?)?;
    m.add_function(wrap_pyfunction!(chat_unprotected, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_base, m)?)?;
    m.add_function(wrap_pyfunction!(chat_document_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_answer_files, m)?)?;
    m.add_function(wrap_pyfunction!(chat_limit_images, m)?)?;
    m.add_function(wrap_pyfunction!(chat_history_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_scan_queue, m)?)?;
    m.add_function(wrap_pyfunction!(chat_excerpt_limits, m)?)?;
    m.add_function(wrap_pyfunction!(chat_choose_excerpts, m)?)?;
    m.add_function(wrap_pyfunction!(chat_can_summarize, m)?)?;
    m.add_function(wrap_pyfunction!(chat_plan_summary, m)?)?;
    Ok(())
}
