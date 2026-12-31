//! Чтение и изменение файлов на компьютере. Мост повторно проверяет
//! сессию в ask. После декодирования в пуле сверяем её ещё раз.
use crate::{
    async_task::{Io, Task, Value},
    binary::base64_text,
    folder::path_search,
    remote_files::folder_skills,
    sqlite::Obj,
    workspace_documents::{workspace_visualization, workspace_web_document, workspace_web_kind},
    workspace_previews::{denied, workspace_upload},
};
use pyo3::exceptions::{PyOverflowError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn app(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("code_files")
}
fn files(py: Python<'_>) -> PyResult<Obj<'_>> {
    app(py)?.getattr("_files")
}
fn code(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("code_transport")
}
fn refuse(py: Python<'_>) -> PyResult<Obj<'_>> {
    app(py)?.getattr("_refuse")
}

struct Project {
    request: Value,
    aid: i64,
    pid: Value,
}
impl Project {
    fn authorize<'py>(
        &self,
        py: Python<'py>,
        edit: bool,
        capability: Option<&str>,
    ) -> PyResult<Obj<'py>> {
        let options = PyDict::new(py);
        if edit {
            options.set_item("edit", true)?;
        }
        if let Some(feature) = capability {
            options.set_item("capability", feature)?;
        }
        code(py)?.call_method(
            "project_request",
            (&self.request, self.aid, &self.pid),
            Some(&options),
        )
    }
    fn ready(&self, py: Python<'_>) -> PyResult<()> {
        code(py)?.call_method1("response_ready", (&self.request, self.aid))?;
        Ok(())
    }
    fn invalidate(&self, py: Python<'_>) -> PyResult<Value> {
        let state = self.request.bind(py).getattr("state")?;
        let tag = py
            .import("bridge")?
            .call_method1("tag", (state.getattr("digest")?,))?;
        app(py)?.call_method1("_forget_pdf", (state.getattr("user")?.getattr("id")?, tag))?;
        Ok(py.None())
    }
    async fn ask(
        &self,
        io: &Io,
        op: &str,
        fields: impl for<'py> FnOnce(Python<'py>) -> PyResult<Bound<'py, PyDict>>,
    ) -> PyResult<Value> {
        io.wait(|py| {
            let kwargs = fields(py)?;
            kwargs.set_item("project", &self.pid)?;
            code(py)?.call_method("ask", (&self.request, self.aid, op), Some(&kwargs))
        })
        .await
    }
    fn path(&self, py: Python<'_>, body: &Value) -> PyResult<Value> {
        self.authorize(py, false, None)?;
        app(py)?
            .call_method1("check_path", (body.getattr(py, "path")?,))
            .map(Bound::unbind)
    }
}

#[pyfunction]
fn workspace_read_file(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let project = Project { request, aid, pid };
        let (path, preview) = Python::attach(|py| -> PyResult<_> {
            let path = project.path(py, &body)?;
            let link = py
                .import("bridge")?
                .getattr("LINKS")?
                .call_method1("get", (aid,))?;
            let preview = body.bind(py).getattr("preview")?.is_truthy()?
                && !link.is_none()
                && link
                    .getattr("hello")?
                    .call_method1("get", ("file_read_parts",))?
                    .is_truthy()?;
            Ok((path, preview))
        })?;
        let reply = project
            .ask(&io, "read", |py| {
                Ok(obj!(py,"path"=>&path,"quiet"=>preview))
            })
            .await;
        match reply {
            Ok(data) => {
                return Python::attach(|py| {
                    files(py)?
                        .call_method1("strings", (data, ("text", "version")))
                        .map(Bound::unbind)
                });
            }
            Err(e) => Python::attach(|py| {
                let m = app(py)?;
                if !preview
                    || !e.is_instance(py, &m.getattr("HTTPException")?)
                    || !e.value(py).getattr("status_code")?.eq(413)?
                {
                    return Err(e);
                }
                if m.getattr("PREVIEW_SLOTS")?
                    .call_method0("locked")?
                    .is_truthy()?
                {
                    return Err(denied(
                        &refuse(py)?,
                        429,
                        "busy",
                        "Дождитесь завершения предпросмотра",
                    ));
                }
                Ok(())
            })?,
        }
        let preview = io
            .wait(|py| {
                let m = app(py)?;
                let scoped = py.import("studio_native")?.getattr("scoped")?;
                scoped.call1((
                    m.getattr("PREVIEW_SLOTS")?,
                    &scoped,
                    py.import("asyncio")?.call_method1("timeout", (90,))?,
                    m.getattr("_text_preview")?,
                    project.request,
                    aid,
                    project.pid,
                    path,
                ))
            })
            .await;
        Python::attach(|py| match preview {
            Err(e) if e.is_instance_of::<PyTimeoutError>(py) => Err(denied(
                &refuse(py)?,
                504,
                "timeout",
                "Подготовка предпросмотра заняла слишком много времени",
            )),
            Err(e)
                if e.is_instance(py, &app(py)?.getattr("HTTPException")?)
                    && e.value(py).getattr("status_code")?.eq(413)? =>
            {
                if let Ok(detail) = e.value(py).getattr("detail")?.cast::<PyDict>() {
                    detail.set_item("max_bytes", app(py)?.getattr("FILE_PREVIEW_MAX")?)?;
                }
                Err(e)
            }
            result => result,
        })
    })
}

#[pyfunction]
fn workspace_save_file(request: Value, aid: i64, pid: Value, upload: bool) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let path = Python::attach(|py| -> PyResult<_> {
            p.authorize(py, true, None)?;
            if upload {
                Ok(Some(
                    files(py)?
                        .call_method1(
                            "upload_path",
                            (&p.request, aid, app(py)?.getattr("require_capability")?),
                        )?
                        .unbind(),
                ))
            } else {
                Ok(None)
            }
        })?;
        let raw = io
            .wait(|py| {
                let m = app(py)?;
                m.getattr("auth")?.call_method1(
                    "small_body",
                    (
                        &p.request,
                        m.getattr(if upload { "RAW_MAX" } else { "FILE_BODY_MAX" })?,
                    ),
                )
            })
            .await?;
        if let Some(path) = path {
            p.ask(&io, "file_upload", |py| {
                let m = app(py)?;
                let opts = workspace_upload(
                    p.request.bind(py),
                    aid,
                    raw.bind(py),
                    &m.getattr("require_capability")?,
                    &m.getattr("own_agent")?,
                    &refuse(py)?,
                    (
                        m.getattr("TOO_LARGE_RAW")?.extract()?,
                        m.getattr("BAD_BODY")?.extract()?,
                    ),
                )?;
                opts.set_item("path", path)?;
                opts.set_item("data", base64_text(raw.bind(py))?)?;
                Ok(opts)
            })
            .await?;
            return Python::attach(|py| p.invalidate(py));
        }
        let result = p
            .ask(&io, "save", |py| {
                Ok(files(py)?
                    .call_method1("edit", (raw, app(py)?.getattr("FILE_MAX")?))?
                    .cast_into()?)
            })
            .await?;
        Python::attach(|py| {
            files(py)?
                .call_method1("strings", (result, ("version",)))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_file_operation(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        p.ask(&io, "file_operation", |py| {
            p.authorize(py, false, None)?;
            let m = app(py)?;
            Ok(files(py)?
                .call_method1(
                    "operation",
                    (
                        body,
                        &p.request,
                        aid,
                        &p.pid,
                        m.getattr("project_access")?.getattr("editable")?,
                        m.getattr("require_capability")?,
                    ),
                )?
                .cast_into()?)
        })
        .await?;
        Python::attach(|py| p.invalidate(py))
    })
}

#[pyfunction]
fn workspace_file_archive(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let archive = Python::attach(|py| -> PyResult<_> {
            p.authorize(py, false, None)?;
            Ok(files(py)?
                .call_method1("archive", (body, app(py)?.getattr("RAW_MAX")?))?
                .unbind())
        })?;
        let result = io
            .wait(|py| {
                let native = py.import("studio_native")?;
                let pack = native.getattr("core")?.call_method1(
                    "workspace_pack",
                    (&p.request, aid, &p.pid, archive, files(py)?),
                )?;
                let timeout = py.import("asyncio")?.call_method1("timeout", (45,))?;
                native.call_method1("scoped", (timeout, native.getattr("execute")?, pack))
            })
            .await;
        Python::attach(|py| match result {
            Err(e) if e.is_instance_of::<PyOverflowError>(py) => Err(denied(
                &refuse(py)?,
                413,
                "too_large",
                "Архив выбранных файлов больше 64 МиБ",
            )),
            Err(e) if e.is_instance_of::<PyTimeoutError>(py) => Err(denied(
                &refuse(py)?,
                504,
                "timeout",
                "Подготовка архива заняла слишком много времени",
            )),
            Err(e) => Err(e),
            Ok(output) => {
                p.ready(py)?;
                Ok(output)
            }
        })
    })
}

#[pyfunction]
fn workspace_read_image(
    request: Value,
    aid: i64,
    pid: Value,
    body: Value,
    chat: Option<Value>,
) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let history = chat.is_some();
        let reply = if let Some(chat) = chat {
            p.ask(&io,"history_image",|py|{
                code(py)?.call_method("project_request",(&p.request,aid,&p.pid,&chat),Some(&obj!(py,"capability"=>"history_images")))?;
                Ok(obj!(py,"chat"=>chat,"message_id"=>body.getattr(py,"message_id")?,"index"=>body.getattr(py,"index")?,"passive"=>true))
            }).await?
        } else {
            p.ask(&io, "raw", |py| Ok(obj!(py,"path"=>p.path(py,&body)?)))
                .await?
        };
        let image = io
            .wait(|py| {
                let input = if history {
                    app(py)?.call_method1("_image_payload", (reply,))?.unbind()
                } else {
                    reply
                };
                py.import("asyncio")?
                    .call_method1("to_thread", (app(py)?.getattr("_image_bytes")?, input))
            })
            .await?;
        Python::attach(|py| {
            if history
                && image.bind(py).get_item(0)?.len()?
                    > code(py)?.getattr("IMAGE_MAX")?.extract::<usize>()?
            {
                return Err(denied(
                    &refuse(py)?,
                    413,
                    "too_large",
                    "Изображение больше 10 МиБ",
                ));
            }
            p.ready(py)?;
            Ok(image)
        })
    })
}

#[pyfunction]
fn workspace_project_visual(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let raster = Python::attach(|py| {
            let agent = p.authorize(py, false, Some("visualizations"))?;
            let uid = p
                .request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            files(py)?
                .call_method1(
                    "visualization",
                    (
                        agent,
                        uid,
                        aid,
                        body.getattr(py, "source")?,
                        py.import("code_visualizations")?
                            .getattr("IMAGE_SUFFIXES")?,
                        app(py)?.getattr("require_capability")?,
                    ),
                )?
                .is_truthy()
        })?;
        let mut data = p
            .ask(&io, "visualization", |py| {
                Ok(obj!(py,"source"=>body.getattr(py,"source")?))
            })
            .await?;
        let mime = if raster {
            data = Python::attach(|py| {
                app(py)?
                    .call_method("_image_payload", (data,), Some(&obj!(py,"inline"=>true)))
                    .map(Bound::unbind)
            })?;
            let decoded = io
                .wait(|py| {
                    let options = obj!(py,"max_bytes"=>code(py)?.getattr("IMAGE_MAX")?);
                    py.import("asyncio")?.call_method(
                        "to_thread",
                        (app(py)?.getattr("_image_bytes")?, &data),
                        Some(&options),
                    )
                })
                .await?;
            Some(Python::attach(|py| {
                decoded.bind(py).get_item(1)?.extract::<String>()
            })?)
        } else {
            None
        };
        Python::attach(|py| {
            let result = workspace_visualization(
                p.request.bind(py),
                (aid, p.pid.into_bound(py)),
                body.bind(py),
                data.bind(py),
                mime.as_deref(),
                py.import("code_visualizations")?.as_any(),
                (
                    code(py)?.getattr("response_ready")?,
                    refuse(py)?,
                    app(py)?.getattr("ODD")?,
                ),
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_project_web(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let (path, kind) = Python::attach(|py| -> PyResult<_> {
            let path = p.path(py, &body)?;
            let kind = workspace_web_kind(path.bind(py).extract()?, &refuse(py)?)?;
            Ok((path, kind))
        })?;
        let reply = p.ask(&io, "read", |py| Ok(obj!(py,"path"=>path))).await?;
        Python::attach(|py| {
            let m = app(py)?;
            let limit = m.getattr("media")?.getattr("WEB_PREVIEW_MAX")?.extract()?;
            let result = workspace_web_document(
                p.request.bind(py),
                (aid, p.pid.into_bound(py)),
                kind.into_pyobject(py)?.as_any(),
                reply.bind(py).cast()?,
                (
                    limit,
                    m.getattr("TOO_LARGE")?.extract()?,
                    m.getattr("ODD")?.extract()?,
                ),
                (
                    code(py)?.getattr("response_ready")?,
                    py.import("my_files")?.getattr("web_document")?,
                    py.import("code_visualizations")?.getattr("keep")?,
                ),
                &refuse(py)?,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_download_file(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let path = Python::attach(|py| -> PyResult<String> {
            p.authorize(py, false, None)?;
            files(py)?
                .call_method1("path", (body.getattr(py, "path")?, true))?
                .extract()
        })?;
        let data = p.ask(&io, "raw", |py| Ok(obj!(py,"path"=>&path))).await?;
        let raw = io
            .wait(|py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (app(py)?.getattr("_raw_bytes")?, data))
            })
            .await?;
        Python::attach(|py| {
            p.ready(py)?;
            Ok((raw, path.rsplit('/').next().unwrap_or_default())
                .into_pyobject(py)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn workspace_skill_request(request: Value, aid: i64, pid: Value, body: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let data=p.ask(&io,if body.is_some(){"skill"}else{"skills"},|py|{
            p.authorize(py,false,Some("skills"))?;
            if let Some(body)=&body{
                return Ok(obj!(py,"name"=>body.getattr(py,"name")?,"folder"=>body.getattr(py,"folder")?))
            }
            Ok(PyDict::new(py))
        }).await?;
        Python::attach(|py| {
            let m = app(py)?;
            if body.is_some() {
                return files(py)?
                    .call_method1(
                        "skill",
                        (
                            data,
                            m.getattr("SKILL_TEXT_MAX")?,
                            p.request,
                            aid,
                            m.getattr("_warn")?,
                        ),
                    )
                    .map(Bound::unbind);
            }
            Ok(folder_skills(
                data.bind(py),
                &m.getattr("SKILL_FOLDERS")?,
                m.getattr("SKILLS_MAX")?.extract()?,
                m.getattr("SKILL_DESCRIPTION_MAX")?.extract()?,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn workspace_file_query(request: Value, aid: i64, pid: Value, body: Value, search: bool) -> Task {
    Task::new(move |io| async move {
        let p = Project { request, aid, pid };
        let path = Python::attach(|py| -> PyResult<_> {
            if search {
                let path = p.path(py, &body)?;
                app(py)?.call_method1("require_capability", (aid, "file_search"))?;
                Ok(Some(path))
            } else {
                p.authorize(py, false, Some("file_suggestions"))?;
                Ok(None)
            }
        })?;
        let data = p
            .ask(
                &io,
                if search {
                    "file_search"
                } else {
                    "file_suggestions"
                },
                |py| {
                    let args =
                        obj!(py,"query"=>body.bind(py).getattr("query")?.call_method0("strip")?);
                    if let Some(path) = &path {
                        args.set_item("path", path)?;
                    }
                    Ok(args)
                },
            )
            .await?;
        Python::attach(|py| match path {
            None => files(py)?
                .call_method1("suggestions", (data,))
                .map(Bound::unbind),
            Some(path) => Ok(path_search(
                data.bind(py),
                path.bind(py).extract()?,
                app(py)?.getattr("PATH_MAX")?.extract()?,
            )?
            .into_any()
            .unbind()),
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_read_file, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_save_file, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_file_operation, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_file_archive, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_read_image, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_project_visual, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_project_web, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_download_file, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_skill_request, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_file_query, m)?)?;
    Ok(())
}
