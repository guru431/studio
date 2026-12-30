//! Передача входов раздела MCP, повторная авторизация и выбор способа выдачи результата.
use crate::async_task::{Io, Task, Value};
use crate::mcp_pipeline::mcp_job_id;
use crate::mcp_task_flow::{mcp_gallery_inputs, mcp_task_plan, mcp_task_ready};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

struct Submission {
    session: Value,
    section: String,
    body: Value,
    item: Value,
    saved: Py<PyList>,
}

impl Submission {
    async fn pair(
        &self,
        io: &Io,
        file: Value,
        mask: &Value,
        options: &Py<PyDict>,
        args: &Py<PyDict>,
    ) -> PyResult<Py<PyDict>> {
        let session = &self.session;
        let (uid, flags, transfer) = Python::attach(|py| {
            let flags = options.bind(py).copy()?;
            let transfer = flags.call_method1("pop", ("transfer",))?;
            Ok::<_, PyErr>((
                session.getattr(py, "uid")?,
                flags.unbind(),
                obj!(py, "transfer" => transfer).unbind(),
            ))
        })?;
        let prepared = io
            .wait(|py| {
                py.import("mcp_sections")?.call_method(
                    "prepare_upload",
                    (session, "image", &file),
                    Some(flags.bind(py)),
                )
            })
            .await?;
        let (image, mime, name): (Value, Value, Value) = Python::attach(|py| prepared.extract(py))?;
        let mask = if Python::attach(|py| mask.is_none(py)) {
            None
        } else {
            Some(
                io.wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("prepare_photo_mask", (&uid, mask, &image, &self.item))
                })
                .await?,
            )
        };
        // Не передаём фото, если маска не подошла к его размеру.
        let uploaded = io
            .wait(|py| {
                py.import("mcp_sections")?.call_method(
                    "upload_artifact",
                    (session, &image, &mime, name),
                    Some(transfer.bind(py)),
                )
            })
            .await?;
        Python::attach(|py| {
            args.bind(py)
                .set_item("artifact_id", uploaded.bind(py).get_item("id")?)
        })?;
        if let Some(raw) = &mask {
            let uploaded = io
                .wait(|py| {
                    py.import("mcp_sections")?.call_method(
                        "upload_artifact",
                        (session, raw, "image/png"),
                        Some(transfer.bind(py)),
                    )
                })
                .await?;
            Python::attach(|py| {
                args.bind(py)
                    .set_item("mask_artifact_id", uploaded.bind(py).get_item("id")?)
            })?;
        }
        let (gallery, pending) = Python::attach(|py| {
            let (gallery, pending) = mcp_gallery_inputs(
                uid.bind(py),
                self.body.bind(py),
                file.bind(py),
                image.bind(py),
                mime.bind(py),
                &mask.into_pyobject(py)?,
                &py.import("operations")?.getattr("check")?,
            )?;
            let pending = pending.extract::<Vec<(Value, Value, Value, Value, bool)>>()?;
            Ok::<_, PyErr>((gallery.unbind(), pending))
        })?;
        for (field, bytes, kind, filename, thumb) in pending {
            let id = io
                .wait(|py| {
                    py.import("media")?.call_method(
                        "save_async",
                        (&uid, bytes, kind, filename),
                        Some(&obj!(py, "thumb" => thumb)),
                    )
                })
                .await?;
            Python::attach(|py| {
                self.saved.bind(py).append(&id)?;
                gallery.bind(py).set_item(field, id)
            })?;
        }
        Ok(gallery)
    }
}

#[pyfunction]
pub(crate) fn mcp_submit(
    session: Value,
    section: String,
    body: Value,
    item: Value,
    listed: Value,
    flags: (bool, bool),
    saved: Py<PyList>,
) -> Task {
    let run = Submission {
        session,
        section,
        body,
        item,
        saved,
    };
    Task::new(move |io| async move {
        let Submission {
            session,
            section,
            body,
            item,
            ..
        } = &run;
        let tools = io
            .wait(|py| {
                py.import("mcp_sections")?.call_method1(
                    "tools_for_run",
                    (section, session, &listed, session.getattr(py, "uid")?, item),
                )
            })
            .await?;
        let (tool, args, parts, opts, uploads, mut gallery) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let limits = (
                app.getattr("speeches")?.getattr("TEXT_MAX")?.extract()?,
                app.getattr("SPEECH_PARTS_MAX")?.extract()?,
            );
            let upload = (
                app.getattr("ARTIFACT_PREPARE_UPLOAD")?,
                section.clone(),
                app.getattr("VIDEO_TOOLS")?,
                app.getattr("PHOTO_SOURCE_TOOLS")?,
            );
            let checks = (
                app.getattr("selected_model_argument")?,
                app.getattr("mcp")?.getattr("refused")?,
                app.getattr("check_bounds")?,
            );
            let (plan, named, transfer, uploads) = mcp_task_plan(
                tools.bind(py),
                listed.bind(py),
                body.bind(py),
                flags,
                limits,
                upload,
                checks,
            )?;
            let (tool, args, parts) = plan.extract::<(Value, Py<PyDict>, Value)>()?;
            let opts = obj!(py, "transfer" => transfer);
            let uploads = if let Some((files, mask, original)) = uploads {
                opts.set_item("named", named)?;
                opts.set_item("original_size", original)?;
                Some((files.extract::<Vec<(Value, Value, bool)>>()?, mask.unbind()))
            } else {
                None
            };
            Ok::<_, PyErr>((
                tool,
                args,
                parts,
                opts.unbind(),
                uploads,
                PyDict::new(py).unbind(),
            ))
        })?;
        if let Some((files, mask)) = uploads {
            for (key, file, paired) in files {
                if paired {
                    gallery = run.pair(&io, file, &mask, &opts, &args).await?;
                } else {
                    let id = io
                        .wait(|py| {
                            let kind = tool.bind(py).get_item("files")?.get_item(&key)?;
                            py.import("mcp_sections")?.call_method(
                                "upload",
                                (session, kind, file),
                                Some(opts.bind(py)),
                            )
                        })
                        .await?;
                    Python::attach(|py| args.bind(py).set_item(key, id))?;
                }
            }
        } else {
            let voice = io
                .wait(|py| {
                    py.import("mcp_sections")?.call_method(
                        "voice_arguments",
                        (
                            session,
                            section,
                            &tool,
                            body.getattr(py, "voice_id")?,
                            body.getattr(py, "files")?,
                            &args,
                        ),
                        Some(opts.bind(py)),
                    )
                })
                .await?;
            Python::attach(|py| args.call_method1(py, "update", (voice,)))?;
        }
        let (command, batch) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let checks = (
                app.getattr("check_bounds")?,
                app.getattr("access")?.getattr("tool_allowed")?,
                app.getattr("operations")?.getattr("check")?,
                app.getattr("_check_read_source")?,
            );
            let batch = mcp_task_ready(
                session.bind(py),
                body.bind(py),
                tool.bind(py),
                args.bind(py),
                parts.bind(py),
                &app.getattr("mcp")?,
                checks,
            )?;
            Ok::<_, PyErr>((body.getattr(py, "tool")?, batch.map(Bound::unbind)))
        })?;
        if let Some(batch) = batch {
            return io
                .wait(|py| {
                    let app = py.import("mcp_sections")?;
                    app.call_method(
                        "record_result",
                        (
                            session,
                            section,
                            item.bind(py).get_item("name")?,
                            command,
                            args,
                            py.None(),
                            app.getattr("SPEECH_QUEUE")?,
                        ),
                        Some(&obj!(py, "speech_batch" => batch)),
                    )
                })
                .await;
        }
        let reply = io
            .wait(|py| {
                py.import("mcp_sections")?.call_method(
                    "call",
                    (session, &command, &args),
                    Some(&obj!(py, "section_tool" => true)),
                )
            })
            .await?;
        let (job, record) = Python::attach(|py| {
            let job = if tool.bind(py).get_item("jobs")?.is_truthy()? {
                mcp_job_id(reply.bind(py).cast()?)
            } else {
                None
            };
            Ok::<_, PyErr>((job, body.bind(py).getattr("record")?.is_truthy()?))
        })?;
        if record {
            io.wait(|py| {
                py.import("mcp_sections")?.call_method(
                    "record_result",
                    (
                        session,
                        section,
                        item.bind(py).get_item("name")?,
                        command,
                        args,
                        reply,
                        job,
                    ),
                    Some(gallery.bind(py)),
                )
            })
            .await
        } else if let Some(job) = job {
            Python::attach(|py| {
                let ticket = py
                    .import("mcp_sections")?
                    .call_method1("ticket", (session, section, "job", job))?;
                Ok(obj!(py, "job" => ticket, "status" => "queued")
                    .into_any()
                    .unbind())
            })
        } else {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("shown", (session, section, reply))
            })
            .await
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_submit, m)?)
}
