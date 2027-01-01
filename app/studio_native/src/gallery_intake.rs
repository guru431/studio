//! Приём фото и видео. Доступ и выбор модели проверяются до чтения тела,
//! повторные проверки после ввода-вывода защищают запись от смены владельца.
use super::prefix;
use crate::{
    async_task::{Io, Task, Value},
    gallery_history::gallery_purge,
    gallery_operations::video_edit_frame,
    gallery_runtime::{
        photo_check_files, photo_launch_series, photo_launch_text, photo_mask_source,
        photo_request_body, photo_series_plan, photo_start_upscale,
    },
    photo_execution::photo_upscale_request,
    processing_api::request,
    translation_intake::fail,
    video_flow::video_parse_request,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[derive(Clone, Copy, PartialEq)]
enum Form {
    Series,
    Description,
    Upscale,
    Video,
}

struct Input {
    fields: Value,
    upload: Value,
    mask: Value,
}

impl Form {
    fn submit<F>(self, run: impl FnOnce(Io) -> F) -> Task
    where
        F: std::future::Future<Output = PyResult<Value>> + Send + Sync + 'static,
    {
        request(run, move |py, e| {
            let app = py.import(self.module())?;
            let error = app.getattr("HTTPException")?;
            if e.is_instance(py, &app.getattr("UploadError")?) {
                let value = e.value(py);
                let detail = obj!(py, "code"=>"image", "message"=>value.str()?);
                return Err(PyErr::from_value(
                    error.call1((value.getattr("status")?, detail))?,
                ));
            }
            if self == Self::Description {
                return Err(e);
            }
            if e.is_instance(py, &app.getattr("ValidationError")?)
                || (self == Self::Series
                    && e.is_instance(py, &py.import("json")?.getattr("JSONDecodeError")?))
            {
                let message = match self {
                    Self::Series => "проверьте промпт, модель, размер, seed и силу изменения",
                    Self::Video => {
                        "проверьте промпт (до 4000 знаков), длительность (целые 1–30 с), качество, дорисовку и seed"
                    }
                    Self::Upscale => "Выберите режим и масштаб от 1 до 4",
                    Self::Description => return Err(e),
                };
                return fail(&error, 422, "input", message);
            }
            if self == Self::Upscale && e.is_instance(py, &app.getattr("JobError")?) {
                return fail(&error, 400, "image", "Нужен PNG, JPEG или WebP до 16 Мп");
            }
            Err(e)
        })
    }

    fn module(self) -> &'static str {
        if self == Self::Video {
            "videos"
        } else {
            "images"
        }
    }

    async fn read(self, io: &Io, request: &Value) -> PyResult<Input> {
        let (limit, content_type, multipart) = Python::attach(|py| -> PyResult<_> {
            let app = py.import(self.module())?;
            let content_type = request
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("content-type", ""))?;
            let multipart = self != Self::Series
                || content_type
                    .extract::<&str>()?
                    .to_ascii_lowercase()
                    .starts_with("multipart/form-data");
            let limit = match self {
                Self::Series if !multipart => app.getattr("JSON_MAX")?,
                Self::Series | Self::Description => {
                    app.getattr("MAX_BODY")?.add(app.getattr("MAX_UPLOAD")?)?
                }
                Self::Upscale => app.getattr("MAX_BODY")?,
                Self::Video => app.getattr("BODY_MAX")?,
            };
            Ok((limit.unbind(), content_type.unbind(), multipart))
        })?;
        let data = io
            .wait(|py| {
                py.import("forms")?
                    .call_method1("read_body", (request, limit))
            })
            .await?;
        if !multipart {
            return Ok(Python::attach(|py| Input {
                fields: data,
                upload: py.None(),
                mask: py.None(),
            }));
        }
        let decoded = io
            .wait(|py| {
                let options = PyDict::new(py);
                if self == Self::Series {
                    options.set_item("with_mask", true)?;
                }
                if self != Self::Upscale {
                    options.set_item(
                        "max_upload",
                        py.import(self.module())?.getattr("VIDEO_UPLOAD")?,
                    )?;
                }
                py.import("asyncio")?.call_method(
                    "to_thread",
                    (py.import("forms")?.getattr("decode")?, data, content_type),
                    Some(&options),
                )
            })
            .await?;
        let (fields, upload, mask) = Python::attach(|py| decoded.extract(py))?;
        Ok(Input {
            fields,
            upload,
            mask,
        })
    }
}

async fn photo(io: &Io, uid: i64, upload: &Value, source: &Value, kind: Form) -> PyResult<Value> {
    io.wait(|py| {
        py.import("forms")?.call_method1(
            "photo",
            (
                uid,
                upload,
                source,
                py.import(kind.module())?.getattr("VIDEO_PIXELS")?,
            ),
        )
    })
    .await
}

async fn save(
    io: &Io,
    uid: i64,
    image: &Value,
    mime: &str,
    name: &str,
    thumb: bool,
) -> PyResult<Value> {
    let result = io
        .wait(|py| {
            py.import("media")?.call_method(
                "save_async",
                (uid, image, mime, name),
                Some(&obj!(py,"thumb"=>thumb)),
            )
        })
        .await;
    super::processing_uploads::storage(result)
}

async fn discard(io: &Io, uid: i64, saved: &Py<PyList>) -> PyResult<()> {
    let ids: Vec<Value> = Python::attach(|py| saved.extract(py))?;
    for id in ids {
        io.wait(|py| py.import("media")?.call_method1("delete_async", (uid, id)))
            .await?;
    }
    Ok(())
}

#[pyfunction]
fn photo_submit_series(uid: i64, request: Value) -> Task {
    Form::Series.submit(move |io| async move {
        Python::attach(|py| -> PyResult<()> {
            py.import("sections")?
                .call_method1("resolve", (uid, "photo", py.None(), py.None()))?;
            py.import("images")?.call_method1("ensure_idle", (uid,))?;
            Ok(())
        })?;
        let Input {
            fields,
            upload,
            mut mask,
        } = Form::Series.read(&io, &request).await?;
        let (body, source) = Python::attach(|py| -> PyResult<_> {
            let body = photo_request_body(fields.bind(py), !mask.is_none(py))?;
            let source = body.getattr("source_media_id")?;
            Ok((body.unbind(), source.unbind()))
        })?;
        let image = photo(&io, uid, &upload, &source, Form::Series).await?;
        let mask_id = Python::attach(|py| {
            photo_mask_source(body.bind(py), image.bind(py), mask.bind(py)).map(Bound::unbind)
        })?;
        if !Python::attach(|py| mask_id.is_none(py)) {
            mask = io
                .wait(|py| {
                    py.import("forms")?
                        .call_method1("history_file", (uid, mask_id))
                })
                .await?;
        }
        if !Python::attach(|py| mask.is_none(py)) {
            mask = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            py.import("images")?.getattr("prepare_brush_mask")?,
                            mask,
                            &image,
                        ),
                    )
                })
                .await?;
        }
        let (fields, seeds, strengths, label, uploads, saved) =
            Python::attach(|py| -> PyResult<_> {
                let (fields, (seeds, strengths, label), uploads) = photo_series_plan(
                    uid,
                    body.bind(py),
                    image.bind(py),
                    mask.bind(py),
                    !upload.is_none(py),
                )?;
                let uploads: Vec<(String, Value, String, bool)> = uploads.extract()?;
                Ok((
                    fields.unbind(),
                    seeds.unbind(),
                    strengths.unbind(),
                    label.unbind(),
                    uploads,
                    PyList::empty(py).unbind(),
                ))
            })?;
        let preflight = async {
            for (key, data, name, thumb) in uploads {
                let id = save(&io, uid, &data, "image/png", &name, thumb).await?;
                Python::attach(|py| {
                    fields.bind(py).set_item(key, &id)?;
                    saved.bind(py).append(id)
                })?;
            }
            // Исходник или маска могли исчезнуть во время записи на шару.
            Python::attach(|py| photo_check_files(uid, saved.bind(py), fields.bind(py)))
        }
        .await;
        if let Err(e) = preflight {
            if super::processing_uploads::http(&e)? {
                discard(&io, uid, &saved).await?;
            }
            return Err(e);
        }
        Python::attach(|py| {
            photo_launch_series(
                body.bind(py),
                fields.bind(py),
                (
                    seeds.into_bound(py),
                    strengths.into_bound(py),
                    label.into_bound(py),
                ),
            )
            .map(|value| value.into_any().unbind())
        })
    })
}

#[pyfunction]
fn photo_submit_upscale(uid: i64, request: Value) -> Task {
    Form::Upscale.submit(move |io| async move {
        Python::attach(|py| {
            py.import("images")?
                .call_method1("ensure_idle", (uid,))
                .map(|_| ())
        })?;
        let Input { fields, upload, .. } = Form::Upscale.read(&io, &request).await?;
        let (conn, model, body, mut source) = Python::attach(|py| -> PyResult<_> {
            let (conn, model, body) = photo_upscale_request(uid, fields.bind(py))?;
            let source = body.getattr("source_media_id")?;
            Ok((
                conn.unbind(),
                model.unbind(),
                body.unbind(),
                source.unbind(),
            ))
        })?;
        let owned = !Python::attach(|py| upload.is_none(py));
        let image = if owned {
            upload
        } else {
            io.wait(|py| {
                py.import("forms")?
                    .call_method1("history_file", (uid, &source))
            })
            .await?
        };
        let details = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("images")?.getattr("_upscale_source")?,
                        &image,
                        &body,
                    ),
                )
            })
            .await?;
        let (mime, size, saved): (String, Value, _) = Python::attach(|py| -> PyResult<_> {
            let (mime, size) = details.extract(py)?;
            py.import("images")?.call_method1("ensure_idle", (uid,))?;
            Ok((mime, size, PyList::empty(py).unbind()))
        })?;
        if owned {
            let name = Python::attach(|py| -> PyResult<_> {
                let ext = py.import("media")?.getattr("EXT")?.get_item(&mime)?;
                Ok(format!("studio-upscale-source{ext}"))
            })?;
            source = save(&io, uid, &image, &mime, &name, true).await?;
            Python::attach(|py| saved.bind(py).append(&source))?;
        }
        let result = Python::attach(|py| {
            photo_start_upscale(
                uid,
                (conn.into_bound(py), model.into_bound(py)),
                (
                    source.into_bound(py),
                    image.into_bound(py),
                    size.into_bound(py),
                ),
                &body.bind(py).getattr("scale")?,
                saved.bind(py),
            )
            .map(Bound::unbind)
        });
        let job = match result {
            Err(e) if Python::attach(|py| e.is_instance_of::<PyException>(py)) => {
                discard(&io, uid, &saved).await?;
                return Err(e);
            }
            result => result?,
        };
        Python::attach(|py| {
            let run = py.import("images")?.call_method1("run_job", (&job,))?;
            job.bind(py).setattr(
                "task",
                py.import("asyncio")?.call_method1("create_task", (run,))?,
            )?;
            Ok(obj!(py,"id"=>job.getattr(py,"id")?).into_any().unbind())
        })
    })
}

#[pyfunction]
fn photo_submit_description(uid: i64, request: Value) -> Task {
    Form::Description.submit(move |io| async move {
        let (conn, model): (Value, Value) = Python::attach(|py| {
            let app = py.import("images")?;
            let pair = app.call_method1("_photo_operation", (uid, "description", "describe"))?;
            app.call_method1("ensure_idle", (uid,))?;
            pair.extract()
        })?;
        let Input { fields, upload, .. } = Form::Description.read(&io, &request).await?;
        let source = Python::attach(|py| -> PyResult<_> {
            let source = fields.bind(py).call_method1("get", ("source_media_id",))?;
            let policy = py.import("protected_policy")?;
            policy.call_method1(
                "require_media",
                (
                    uid,
                    policy.call_method1("api_model_trusted", (&conn,))?,
                    &source,
                ),
            )?;
            Ok(source.unbind())
        })?;
        let image = photo(&io, uid, &upload, &source, Form::Description).await?;
        Python::attach(|py| {
            let prompt = "".into_py_any(py)?;
            let data = (image, upload, fields).into_py_any(py)?;
            photo_launch_text(
                uid,
                (conn.into_bound(py), model.into_bound(py)),
                prompt.bind(py),
                data.bind(py),
            )
            .map(|value| value.into_any().unbind())
        })
    })
}

#[pyfunction]
fn video_submit_frame(uid: i64, request: Value) -> Task {
    Form::Video.submit(move |io| async move {
        Python::attach(|py| {
            py.import("videos")?
                .call_method1("_video_connection", (uid,))
                .map(|_| ())
        })?;
        let Input { fields, upload, .. } = Form::Video.read(&io, &request).await?;
        let (mut source, body, conn) = Python::attach(|py| -> PyResult<_> {
            let (source, body, conn) = video_parse_request(uid, fields.bind(py).cast()?)?;
            Ok((
                source.map_or_else(|| py.None(), Bound::unbind),
                body.unbind(),
                conn.unbind(),
            ))
        })?;
        let mut image = photo(&io, uid, &upload, &source, Form::Video).await?;
        let mut owned = !Python::attach(|py| upload.is_none(py));
        if Python::attach(|py| {
            video_edit_frame(
                uid,
                source.bind(py),
                body.bind(py),
                &py.import("protected_policy")?
                    .getattr("media_is_protected")?,
                &py.import("videos")?.getattr("UploadError")?,
            )
        })? {
            let changed = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("videos")?.getattr("prepare_frame")?, image, &body),
                    )
                })
                .await?;
            image = Python::attach(|py| -> PyResult<_> {
                let body = body.bind(py);
                body.setattr("prompt", changed.bind(py).get_item(1)?)?;
                owned |= !body.getattr("orientation")?.eq("source")?;
                Ok(changed.bind(py).get_item(0)?.unbind())
            })?;
        }
        Python::attach(|py| -> PyResult<()> {
            py.import("auth")?.call_method1("recheck", (&request,))?;
            py.import("operations")?.call_method1("check", (uid,))?;
            Ok(())
        })?;
        if owned {
            source = save(
                &io,
                uid,
                &image,
                "image/png",
                "studio-video-source.png",
                true,
            )
            .await?;
        }
        let id = io
            .wait(|py| {
                py.import("videos")?.call_method(
                    "_send",
                    (uid, conn, image, source, body),
                    Some(&obj!(py,"owned"=>owned)),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("videos")?;
            app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn gallery_delete_files(uid: i64, id: Value, photo: bool) -> Task {
    Task::new(move |io| async move {
        let app = if photo { "images" } else { "videos" };
        let files = Python::attach(|py| -> PyResult<_> {
            let Some(files) =
                gallery_purge(&py.import("state")?.getattr("DB")?, uid, id.bind(py), photo)?
            else {
                return Ok(None);
            };
            if photo {
                py.import(app)?
                    .getattr("JOBS")?
                    .call_method1("pop", (&id, py.None()))?;
            }
            Ok(Some(files.iter().map(Bound::unbind).collect::<Vec<_>>()))
        })?;
        if let Some(files) = files {
            for file in files {
                if !Python::attach(|py| {
                    py.import("media")?
                        .call_method1("referenced", (uid, &file))?
                        .is_truthy()
                })? {
                    io.wait(|py| {
                        py.import("media")?
                            .call_method1("delete_async", (uid, file))
                    })
                    .await?;
                }
            }
            Python::attach(|py| {
                let label = if photo {
                    "картинка %s: удалена"
                } else {
                    "ролик %s: удалён"
                };
                py.import(app)?
                    .getattr("log")?
                    .call_method1("info", (label, prefix(id.bind(py))?))
                    .map(|_| ())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_submit_series, m)?)?;
    m.add_function(wrap_pyfunction!(photo_submit_upscale, m)?)?;
    m.add_function(wrap_pyfunction!(photo_submit_description, m)?)?;
    m.add_function(wrap_pyfunction!(video_submit_frame, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_delete_files, m)?)
}
