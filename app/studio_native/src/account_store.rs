//! Atomic parts of profile and session management. Disconnect clients only after commit.
use crate::account_changes::{emergency_deletions, history_deletions};
use crate::account_view::{profile_defaults, profile_views};
use crate::agent_json::default_json;
use crate::async_task::{Task, Value};
use crate::session_store::session_remove;
use crate::sqlite::{Db, Obj, write_in};
use crate::user_settings::profile_patch;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
pub(super) fn account_session_list<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: f64,
    current: &Obj<'py>,
    handle: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let rows = db.all(
        "SELECT s.digest, s.created, COALESCE(s.active, s.seen) AS active, s.device, s.mobile, \
        s.browser, s.os, s.model, s.label, s.ip, \
        EXISTS (SELECT 1 FROM push_subs p WHERE p.digest = s.digest) AS push, \
        EXISTS (SELECT 1 FROM ntfy_devices n WHERE n.digest = s.digest AND n.enabled = 1) AS ntfy \
        FROM sessions s WHERE s.user_id = ? AND s.expires > ?",
        (uid, now),
    )?;
    let cards = crate::delivery_rules::session_cards(rows.cast::<PyList>()?, current, handle)?;
    Ok(obj!(db.py(),"items"=>cards))
}

#[pyfunction]
pub(super) fn account_session_key<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: f64,
    sid: &str,
    handle: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let rows = db.run(
        "SELECT digest FROM sessions WHERE user_id = ? AND expires > ?",
        (uid, now),
    )?;
    for row in rows.try_iter()? {
        let digest = row?.get_item("digest")?;
        if handle.call1((&digest,))?.eq(sid)? {
            return Ok(Some(digest));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn account_emergency<'py>(
    db: &Obj<'py>,
    uid: i64,
    agents: bool,
) -> PyResult<(Vec<Obj<'py>>, Obj<'py>)> {
    for (sql, args) in emergency_deletions(uid) {
        db.run(&sql, args)?;
    }
    let digests = session_remove(db, uid, db.py().None().bind(db.py()))?;
    db.run(
        "DELETE FROM chat_shares WHERE agent_id IN (SELECT id FROM agents WHERE user_id = ?)",
        (uid,),
    )?;
    db.run(
        "UPDATE users SET password_reset = NULL WHERE id = ?",
        (uid,),
    )?;
    let revoked = if agents {
        db.all(
            "DELETE FROM agents WHERE user_id = ? RETURNING id, name",
            (uid,),
        )?
    } else {
        PyList::empty(db.py()).into_any()
    };
    Ok((digests, revoked))
}

#[pyfunction]
pub(super) fn account_change_password<'py>(
    db: &Obj<'py>,
    uid: i64,
    pw_hash: &Obj<'py>,
    confirmed: &Obj<'py>,
    keep: &Obj<'py>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    let result = db.run(
        "UPDATE users SET pw_hash = ? WHERE id = ? AND pw_hash = ? AND disabled = 0",
        (pw_hash, uid, confirmed),
    )?;
    if result.getattr("rowcount")?.is_truthy()? {
        Ok(Some(session_remove(db, uid, keep)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn account_save_profile<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    changes: &Bound<'py, PyDict>,
    views: Option<&Bound<'py, PyDict>>,
    order: &Obj<'py>,
    choices: Option<&Bound<'py, PyDict>>,
    engines: &Obj<'py>,
) -> PyResult<bool> {
    if let Some(views) = views {
        let old = db
            .one("SELECT views FROM users WHERE id = ?", (uid,))?
            .get_item("views")?;
        let merged = profile_views(&old, views, order)?;
        changes.set_item("views", default_json(merged.as_any())?)?;
    }
    if let Some(choices) = choices {
        let old = db
            .one("SELECT code_defaults FROM users WHERE id = ?", (uid,))?
            .get_item(0)?;
        let Some(merged) = profile_defaults(&old, choices, engines)? else {
            return Ok(false);
        };
        changes.set_item("code_defaults", default_json(merged.as_any())?)?;
    }
    if !changes.is_empty() {
        let (sql, args) = crate::record_pages::section_update(
            "users",
            changes,
            uid,
            db.py().None().bind(db.py()),
        )?;
        db.run(&sql, args)?;
    }
    Ok(true)
}

/// Настройки разделов и порядок помощников объединяются с текущими значениями
/// под блокировкой записи. Язык сессии обновляется только после успешной записи.
#[pyfunction]
fn account_update_profile<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let app = py.import("account_profile")?;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let form = profile_patch(
        body,
        &app.getattr("THEMES")?,
        &app.getattr("ACCENTS")?,
        &app.getattr("VIEW_SECTIONS")?,
        &app.getattr("VIEWS")?,
    );
    let fields = match form {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let args = e.value(py).getattr("args")?;
            let detail = obj!(py, "code"=>args.get_item(0)?, "message"=>args.get_item(1)?);
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (422, detail))?,
            ));
        }
        other => other?,
    };
    let changes = fields.get_item(0)?.cast_into::<PyDict>()?;
    let views = fields.get_item(1)?.extract::<Option<Bound<'_, PyDict>>>()?;
    let choices = fields.get_item(2)?.extract::<Option<Bound<'_, PyDict>>>()?;
    let merge = views.is_some() || choices.is_some();
    if merge || !changes.is_empty() {
        write_in(db, merge, || {
            let engines = PyTuple::new(
                py,
                [
                    "claude",
                    "codex",
                    "opencode",
                    "deepseek",
                    "antigravity",
                    "pi",
                    "studio",
                ],
            )?;
            if !account_save_profile(
                db,
                &uid,
                &changes,
                views.as_ref(),
                &body.getattr("model_source_order")?,
                choices.as_ref(),
                &engines,
            )? {
                return Err(crate::chat_submission::rejected(
                    &app,
                    422,
                    "priority",
                    "укажите разные приоритеты агентов по порядку",
                )?);
            }
            Ok(())
        })?;
    }
    let lang = body.getattr("notify_lang")?;
    if !lang.is_none() {
        app.getattr("ntfy")?
            .call_method1("set_session_lang", (state.getattr("digest")?, lang))?;
    }
    app.call_method1("_me", (request,))
}

#[pyfunction]
fn account_clear_history(
    db: &Obj<'_>,
    uid: i64,
    queue: &Obj<'_>,
    preserve: &Obj<'_>,
) -> PyResult<()> {
    queue.call1((
        uid,
        db.run("SELECT id, rel_path FROM media WHERE user_id = ?", (uid,))?,
    ))?;
    let (before, after) = history_deletions(uid);
    for (sql, args) in before {
        db.run(&sql, args)?;
    }
    // Move members' files while their project records still exist.
    preserve.call1((uid,))?;
    for (sql, args) in after {
        db.run(&sql, args)?;
    }
    Ok(())
}

#[pyfunction]
fn account_erase_history(uid: i64, authorize: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            if !authorize.is_none(py) {
                authorize.call0(py)?;
            }
            py.import("history")?.call_method1("_stop_user", (uid,))
        })
        .await?;
        Python::attach(|py| {
            if !authorize.is_none(py) {
                authorize.call0(py)?;
            }
            let db = py.import("state")?.getattr("DB")?;
            crate::sqlite::write(&db, false, || {
                db.run("DELETE FROM work_items WHERE user_id=?", (uid,))?;
                account_clear_history(
                    &db,
                    uid,
                    &py.import("media")?.getattr("queue")?,
                    &py.import("chat_project_files")?
                        .getattr("preserve_member_files")?,
                )
            })
        })?;
        io.wait(|py| {
            py.import("asyncio")?.call_method(
                "to_thread",
                (py.import("media_workbench")?.getattr("stop_user")?, uid),
                Some(&obj!(py,"purge"=>true)),
            )
        })
        .await?;
        io.wait(|py| py.import("media")?.call_method1("purge", (uid,)))
            .await?;
        Python::attach(|py| {
            py.import("history")?
                .getattr("log")?
                .call_method1("info", ("история пользователя %d удалена", uid))?;
            py.import("media")?
                .call_method1("pending", (uid,))
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(account_erase_history, m)?)?;
    m.add_function(wrap_pyfunction!(account_update_profile, m)?)?;
    m.add_function(wrap_pyfunction!(account_session_list, m)?)?;
    m.add_function(wrap_pyfunction!(account_session_key, m)?)?;
    m.add_function(wrap_pyfunction!(account_emergency, m)?)?;
    m.add_function(wrap_pyfunction!(account_change_password, m)?)?;
    m.add_function(wrap_pyfunction!(account_save_profile, m)?)?;
    m.add_function(wrap_pyfunction!(account_clear_history, m)?)?;
    Ok(())
}
