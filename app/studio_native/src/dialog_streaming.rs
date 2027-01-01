//! Сеанс SSE, защита диалога, сохранение пересказа, запросов Cleaner и картинок результата.
use crate::cleaner_tickets::cleaner_identifier;
use crate::sqlite::{Db, Obj, write_nested};
use crate::stream_round::compacted_dialog;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
pub(super) fn dialog_update_summary<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    boundary: usize,
    ids: &Obj<'py>,
    summary: &Obj<'py>,
    head: &str,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let messages = task.getattr("messages")?;
    task.setattr(
        "messages",
        compacted_dialog(messages.cast()?, boundary, head)?,
    )?;
    task.setattr(
        "history_end",
        task.getattr("history_end")?.extract::<i64>()? - boundary as i64 + 1,
    )?;
    let upto = ids.get_item(boundary as isize - 2)?.get_item(-1)?;
    db.run(
        "UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
        (summary, &upto, now.call0()?, task.getattr("chat_id")?),
    )?;
    Ok(upto)
}

#[pyfunction]
pub(super) fn dialog_store_request<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    found: &Obj<'py>,
    value: &Obj<'py>,
) -> PyResult<()> {
    let remote = task.getattr("cleaner_chat")?;
    if remote.is_truthy()? && cleaner_identifier(found, 64) {
        let request = value.call1((remote, found, task.getattr("conn")?))?;
        db.run(
            "UPDATE messages SET cleaner_request = ? WHERE id = ?",
            (request, task.getattr("message_id")?),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_can_search<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    conn: &Obj<'py>,
    allowed: &Obj<'py>,
) -> PyResult<bool> {
    let row = db.one(
        "SELECT web, protected_used FROM chats WHERE id = ?",
        (chat,),
    )?;
    Ok(!row.is_none()
        && row.get_item(0)?.is_truthy()?
        && !row.get_item(1)?.is_truthy()?
        && allowed.call1((conn,))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn dialog_protect<'py>(db: &Obj<'py>, chat: &Obj<'py>, task: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE chats SET protected_used = 1, web = 0 WHERE id = ?",
        (chat,),
    )?;
    if !task.is_none() {
        task.setattr("protected", true)?;
        task.setattr("tools", PyList::empty(db.py()))?;
        task.getattr("mcp")?.call_method0("lock")?;
    }
    Ok(())
}

#[pyfunction]
fn dialog_result_image<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    id: &Obj<'py>,
    pair: (Obj<'py>, Obj<'py>),
    now: &Obj<'py>,
    saved: &Bound<'py, PyList>,
    sees: bool,
) -> PyResult<()> {
    let (name, media) = pair;
    db.run(
        "INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, chars, created) \
        VALUES (?, ?, ?, 'image', ?, ?, 0, ?)",
        (
            id,
            task.getattr("user_id")?,
            task.getattr("message_id")?,
            &name,
            &media,
            now,
        ),
    )?;
    saved.append((name, &media))?;
    if sees {
        task.getattr("round_images")?
            .call_method1("append", (media,))?;
    }
    Ok(())
}

/// Сквозная нумерация по ответу, включая вложения части и продолжение после паузы.
#[pyclass(module = "studio_native._core")]
pub(super) struct ChatPictures {
    stem: String,
    count: usize,
    maximum: usize,
    visible: bool,
    saved: Py<PyList>,
}

#[pymethods]
impl ChatPictures {
    #[new]
    pub(super) fn new(
        db: &Obj<'_>,
        task: &Obj<'_>,
        step: &Bound<'_, PyDict>,
        maximum: usize,
    ) -> PyResult<Self> {
        let py = db.py();
        let stem = crate::tool_execution::turn_image_name(step)?;
        let visible = py
            .import("chat_core")?
            .call_method1(
                "_sees_images",
                (task.getattr("conn")?, task.getattr("model")?),
            )?
            .is_truthy()?
            && !step.contains("error")?;
        let count = dialog_image_count(db, &task.getattr("message_id")?)?
            .get_item(0)?
            .extract()?;
        Ok(Self {
            stem,
            count,
            maximum,
            visible,
            saved: PyList::empty(py).unbind(),
        })
    }

    pub(super) fn name(&self) -> Option<String> {
        (self.count < self.maximum).then(|| format!("{}-{}.png", self.stem, self.count + 1))
    }

    pub(super) fn record<'py>(
        &mut self,
        db: &Obj<'py>,
        task: &Obj<'py>,
        name: &Obj<'py>,
        media: &Obj<'py>,
        now: &Obj<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        let id = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
        dialog_result_image(
            db,
            task,
            &id,
            (name.clone(), media.clone()),
            now,
            self.saved.bind(py),
            self.visible,
        )?;
        self.count += 1;
        Ok(())
    }

    pub(super) fn finish<'py>(
        &self,
        db: &Obj<'py>,
        task: &Obj<'py>,
        step: &Bound<'py, PyDict>,
        limits: &Obj<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        let saved = self.saved.bind(py);
        // Защита могла включиться в ходе вызова. В проект такие результаты не копируются.
        if !saved.is_empty() && !task.getattr("protected")?.is_truthy()? {
            let files = py.import("chat_project_files")?;
            let result = write_nested(db, || {
                files.call_method(
                    "save_chat_results",
                    (task.getattr("user_id")?, task.getattr("chat_id")?, saved),
                    Some(&obj!(py, "server_id" => step.get_item("sid")?)),
                )
            });
            if let Err(e) = result {
                if !e.matches(py, py.import("fastapi")?.getattr("HTTPException")?)?
                    && !e.matches(py, py.import("sqlite3")?.getattr("Error")?)?
                {
                    return Err(e);
                }
                step.set_item(
                    "artifact_store_warning",
                    py.import("mcp_files")?.getattr("RESULT_COPY_FAILED")?,
                )?;
            }
        }
        step.set_item("pictures", saved.len())?;
        crate::chat_execution::log(
            task,
            limits,
            "чат %s: ответ %s — картинок результата %d",
            Some(saved.len().into_pyobject(py)?.into_any()),
        )
    }
}

#[pyfunction]
pub(super) fn dialog_session_open<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    now: &Obj<'py>,
    locked: &Obj<'py>,
) -> PyResult<bool> {
    let row=db.one("SELECT u.disabled, s.expires FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = ?",(digest,))?;
    Ok(!row.is_none()
        && !row.get_item("disabled")?.is_truthy()?
        && row.get_item("expires")?.gt(now.call0()?)?
        && !locked.call1((digest, "chat"))?.is_truthy()?)
}

#[pyfunction]
fn dialog_image_count<'py>(db: &Obj<'py>, message: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT count(*) FROM attachments WHERE message_id = ? AND kind = 'image'",
        (message,),
    )
}

#[pyfunction]
pub(super) fn dialog_scan_state<'py>(db: &Obj<'py>, scan: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT state FROM scans WHERE id = ?", (scan,))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ChatPictures>()?;
    m.add_function(wrap_pyfunction!(dialog_update_summary, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_store_request, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_can_search, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_protect, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_result_image, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_session_open, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_image_count, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_scan_state, m)?)?;
    Ok(())
}
