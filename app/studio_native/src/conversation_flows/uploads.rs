//! Приём и отзыв черновых вложений. После ожидания хранилища и очереди
//! решение об удалении принимает UPDATE/DELETE по текущей привязке к сообщению.
use super::Reply;
use crate::async_task::{Io, Task, Value};
use crate::dialog_attachment_rules::dialog_scan_route;
use crate::dialog_uploads::{
    chat_upload_commit, chat_upload_plan, chat_upload_read, chat_upload_removal,
    dialog_drop_upload, dialog_sweep_empty, dialog_sweep_uploads,
};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn drop_files(io: &Io, rows: Vec<Value>) -> PyResult<usize> {
    let mut count = 0;
    for row in rows {
        let delete = Python::attach(|py| -> PyResult<_> {
            let row = row.bind(py);
            if dialog_drop_upload(&py.import("state")?.getattr("DB")?, &row.get_item("id")?)? != 1 {
                return Ok(None);
            }
            count += 1;
            let ids = (row.get_item("user_id")?, row.get_item("media_id")?);
            let media = py.import("media")?;
            if media.call_method1("referenced", ids.clone())?.is_truthy()? {
                return Ok(None);
            }
            Ok(Some(media.call_method1("delete_async", ids)?.unbind()))
        })?;
        if let Some(delete) = delete {
            io.wait(|py| Ok(delete.into_bound(py))).await?;
        }
    }
    Ok(count)
}

#[pyfunction]
fn chat_remove_upload(uid: Value, att: Value) -> Task {
    Task::new(move |io| async move {
        let (row, pending) = Python::attach(|py| -> PyResult<_> {
            let (row, pending) = chat_upload_removal(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                att.bind(py),
                &py.import("ocr")?.getattr("pending")?,
                &py.import("chat_uploads")?.getattr("_gone")?,
                &py.import("fastapi")?.getattr("HTTPException")?,
            )?;
            let pending = pending
                .try_iter()?
                .map(|v| v.map(Bound::unbind))
                .collect::<PyResult<Vec<_>>>()?;
            Ok((row.unbind(), pending))
        })?;
        for scan in pending {
            io.wait(|py| {
                py.import("ocr")?
                    .call_method1("request_cancel", (&uid, scan))
            })
            .await?;
        }
        drop_files(&io, vec![row]).await?;
        Ok(Python::attach(|py| py.None()))
    })
}

async fn sweep(io: &Io) -> PyResult<()> {
    let rows = Python::attach(|py| {
        let app = py.import("chat_uploads")?;
        dialog_sweep_uploads(
            &py.import("state")?.getattr("DB")?,
            &py.import("clock")?.getattr("NOW")?,
            app.getattr("ORPHAN_SEC")?.extract()?,
        )?
        .extract::<Vec<Value>>()
    })?;
    let count = drop_files(io, rows).await?;
    Python::attach(|py| {
        let app = py.import("chat_uploads")?;
        let log = app.getattr("log")?;
        if count != 0 {
            log.call_method1(
                "info",
                ("уборка: удалено неотправленных вложений — %d", count),
            )?;
        }
        let edge = py
            .import("clock")?
            .call_method0("NOW")?
            .sub(app.getattr("ORPHAN_SEC")?)?;
        let count = dialog_sweep_empty(&py.import("state")?.getattr("DB")?, &edge)?;
        if count != 0 {
            log.call_method1("info", ("уборка: удалено пустых диалогов — %d", count))?;
        }
        Ok(())
    })
}

#[pyfunction]
fn chat_sweep_uploads(repeat: bool) -> Task {
    Task::new(move |io| async move {
        if !repeat {
            sweep(&io).await?;
            return Ok(Python::attach(|py| py.None()));
        }
        loop {
            let expiry = Python::attach(|py| {
                py.import("chat_projects")?
                    .call_method1("expire", (py.import("clock")?.call_method0("NOW")?,))
                    .map(|_| ())
            });
            let result = match expiry {
                Ok(()) => sweep(&io).await,
                err => err,
            };
            io.wait(|py| {
                let app = py.import("chat_uploads")?;
                if let Err(err) = result {
                    if !err.is_instance_of::<PyException>(py) {
                        return Err(err);
                    }
                    app.getattr("log")?.call_method1(
                        "warning",
                        ("уборка вложений: сбой (%s)", err.get_type(py).name()?),
                    )?;
                }
                py.import("clock")?
                    .call_method1("SLEEP", (app.getattr("SWEEP_SEC")?,))
            })
            .await?;
        }
    })
}

struct Upload {
    uid: Value,
    chat: Value,
    protected: bool,
    reader: Value,
}

impl Upload {
    fn new(request: &Bound<'_, PyAny>) -> PyResult<Self> {
        let py = request.py();
        let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
        let chat = request
            .getattr("headers")?
            .call_method1("get", ("x-studio-chat",))?;
        let route = py.import("cleaner_route")?;
        let dialog = if chat.is_none() {
            py.None().into_bound(py)
        } else {
            route.call_method1("chat_connection", (&uid, &chat))?
        };
        let protected = route
            .call_method1("dialog_routed", (&uid, dialog))?
            .is_truthy()?;
        Ok(Self {
            uid: uid.unbind(),
            chat: chat.unbind(),
            protected,
            reader: py.None(),
        })
    }

    async fn read(&mut self, io: &Io, request: Value) -> PyResult<(Value, Value)> {
        let input = io
            .wait(|py| {
                py.import("documents")?
                    .call_method1("read_upload", (request,))
            })
            .await?;
        let name = Python::attach(|py| input.bind(py).get_item(0).map(Bound::unbind))?;
        let material = io
            .wait(|py| {
                let data = input.bind(py).get_item(1)?;
                let plan = chat_upload_plan(self.uid.bind(py), name.bind(py), &data)?;
                self.reader = plan.1.clone().unbind();
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        wrap_pyfunction!(chat_upload_read, py)?,
                        &name,
                        data,
                        plan,
                        py.import("ocr")?,
                    ),
                )
            })
            .await?;
        Ok((name, material))
    }

    fn failure(&self, py: Python<'_>, err: PyErr) -> PyResult<(Value, Value)> {
        let docs = py.import("documents")?;
        let app = py.import("chat_uploads")?;
        let error = err.value(py);
        let mut message = error.str()?.into_any();
        let code = if err.is_instance(py, &docs.getattr("DocumentError")?) {
            if message.eq(docs.getattr("SCAN")?)? {
                message = if self.reader.is_none(py) {
                    app.getattr("NO_OCR")?
                } else {
                    py.import("sections")?
                        .call_method1("unlisted", (self.reader.bind(py).get_item(0)?,))?
                };
            }
            "document"
        } else if err.is_instance(py, &app.getattr("UploadError")?) {
            "image"
        } else {
            return Err(err);
        };
        let detail = obj!(py, "code"=>code, "message"=>message);
        Err(PyErr::from_value(py.import("fastapi")?.call_method1(
            "HTTPException",
            (error.getattr("status")?, detail),
        )?))
    }

    async fn save(&mut self, io: &Io, material: &Value) -> Reply {
        let saved = io
            .wait(|py| {
                let item = material.bind(py);
                let uid = self.uid.bind(py);
                if !item.get_item(5)?.is_none() {
                    self.protected = dialog_scan_route(
                        uid,
                        self.chat.bind(py),
                        self.reader.bind(py),
                        self.protected,
                        py.import("cleaner_route")?.as_any(),
                    )?;
                }
                py.import("operations")?.call_method1("check", (uid,))?;
                let args = (uid, item.get_item(2)?, item.get_item(1)?, item.get_item(3)?);
                py.import("media")?.call_method(
                    "save_async",
                    args,
                    Some(&obj!(py,"thumb"=>item.get_item(0)?.eq("image")?)),
                )
            })
            .await;
        Python::attach(|py| match saved {
            Err(err) if err.is_instance(py, &py.import("media")?.getattr("StorageError")?) => {
                let detail = obj!(py,"code"=>"storage","message"=>err.value(py).str()?);
                Err(PyErr::from_value(
                    py.import("fastapi")?
                        .call_method1("HTTPException", (503, detail))?,
                ))
            }
            other => other,
        })
    }

    async fn commit(self, io: &Io, name: Value, material: Value, media: Value) -> Reply {
        let (result, cleanup) = Python::attach(|py| -> PyResult<_> {
            let item = material.bind(py);
            let id = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
            let result = chat_upload_commit(
                &py.import("state")?.getattr("DB")?,
                self.uid.bind(py),
                &id,
                (
                    item.get_item(0)?,
                    name.into_bound(py),
                    media.bind(py).clone(),
                ),
                (
                    item.get_item(4)?,
                    py.import("clock")?.call_method0("NOW")?,
                    self.protected,
                ),
                (
                    self.chat.into_bound(py),
                    self.reader.into_bound(py),
                    item.get_item(5)?,
                ),
                (
                    py.import("ocr")?.into_any(),
                    py.import("cleaner_route")?.into_any(),
                    py.import("chat_uploads")?.getattr("log")?,
                ),
            );
            match result {
                Ok(card) => Ok((Ok(card.into_any().unbind()), None)),
                Err(err)
                    if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) =>
                {
                    let row = obj!(py,"id"=>id,"user_id"=>self.uid,"media_id"=>media);
                    Ok((Err(err), Some(row.into_any().unbind())))
                }
                Err(err) => Err(err),
            }
        })?;
        if let Some(row) = cleanup {
            drop_files(io, vec![row]).await?;
        }
        result
    }
}

#[pyfunction]
fn chat_receive_upload(request: Value) -> Task {
    Task::new(move |io| async move {
        let mut upload = Python::attach(|py| Upload::new(request.bind(py)))?;
        let (name, material) = upload
            .read(&io, request)
            .await
            .or_else(|err| Python::attach(|py| upload.failure(py, err)))?;
        let media = upload.save(&io, &material).await?;
        upload.commit(&io, name, material, media).await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_receive_upload, m)?)?;
    m.add_function(wrap_pyfunction!(chat_remove_upload, m)?)?;
    m.add_function(wrap_pyfunction!(chat_sweep_uploads, m)?)?;
    Ok(())
}
