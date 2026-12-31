//! Память предпросмотра привязана к учётке, сессии, компьютеру и проекту.
//! Состояние повторно проверяется после чтения с моста и рендера.
use crate::{
    agent_exchange::agent_session_tag,
    agent_files::visualization_directory,
    async_task::{Io, Task, Value},
    project_delivery::{preview_lookup, project_pdf_info},
    project_inputs::PreviewImages,
    project_inputs::{preview_raster, preview_web_kind},
    project_records::project_present,
    sqlite::Obj,
    workspace_previews::{denied, workspace_read_text},
    workspace_previews::{workspace_pdf_mime, workspace_pdf_source},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

fn scope(request: &Obj<'_>) -> PyResult<(i64, String)> {
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?.extract()?;
    Ok((uid, agent_session_tag(state.getattr("digest")?.extract()?)))
}

fn expired(refuse: &Obj<'_>) -> PyErr {
    denied(
        refuse,
        404,
        "not_found",
        "Визуализация закрыта — откройте её заново",
    )
}

#[pyfunction]
pub(super) fn workspace_visualization<'py>(
    request: &Obj<'py>,
    target: (i64, Obj<'py>),
    body: &Obj<'py>,
    data: &Obj<'py>,
    mime: Option<&str>,
    views: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (aid, pid) = target;
    let (ready, refuse, odd) = checks;
    let py = request.py();
    let (text, source, external) = if let Some(mime) = mime {
        // Растр и Base64 уже проверены в потоке. Сетевые библиотеки ему не нужны.
        let fragment = preview_raster(mime, data)?;
        ready.call1((request, aid))?;
        (
            fragment.into_pyobject(py)?.into_any(),
            "".into_pyobject(py)?.into_any(),
            false,
        )
    } else {
        let text = workspace_read_text(
            data,
            views.getattr("MAX_BYTES")?.extract()?,
            "Визуализация больше 10 МиБ",
            &refuse,
            odd.extract()?,
        )?;
        (
            text,
            body.getattr("source")?,
            body.getattr("external_libraries")?.is_truthy()?,
        )
    };
    let (uid, tag) = scope(request)?;
    let options = obj!(py, "source"=>source,"external"=>external);
    let token = views.call_method("keep", (uid, tag, aid, pid, text), Some(&options))?;
    Ok(obj!(py, "token"=>token))
}

#[pyfunction]
fn workspace_frame_lookup<'py>(
    request: &Obj<'py>,
    target: (i64, Obj<'py>),
    token: &Obj<'py>,
    views: &Dict<'py>,
    clock: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (uid, tag) = scope(request)?;
    let key = (token, tag, target.0, target.1).into_pyobject(request.py())?;
    preview_lookup(views, uid, &key, clock.call0()?.extract()?)?.ok_or_else(|| expired(refuse))
}

#[pyfunction]
fn workspace_frame_ready<'py>(
    request: &Obj<'py>,
    aid: i64,
    kept: &Obj<'py>,
    views: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (owner, session, refuse) = checks;
    let web = kept.get_item(5)?.is_none();
    owner.call1((request, aid))?;
    let state = request.getattr("state")?;
    if !session.call1((state.getattr("digest")?,))?.is_truthy()? {
        return Err(if web {
            expired(&refuse)
        } else {
            denied(&refuse, 409, "closed", "Сеанс Студии закрыт")
        });
    }
    let uid = state.getattr("user")?.getattr("id")?;
    if !views
        .getattr("VIEWS")?
        .call_method1("get", (uid,))?
        .is(kept)
    {
        return Err(expired(&refuse));
    }
    if web {
        return Ok(None);
    }
    let policy = views.call_method1("frame_policy", (kept.get_item(6)?,))?;
    Ok(Some(
        obj!(request.py(),"Content-Security-Policy"=>policy, "Referrer-Policy"=>"no-referrer","Cache-Control"=>"no-store"),
    ))
}

#[pyfunction]
pub(super) fn workspace_web_kind(path: &str, refuse: &Obj<'_>) -> PyResult<&'static str> {
    preview_web_kind(path).ok_or_else(|| {
        denied(
            refuse,
            422,
            "invalid",
            "Не удалось открыть предпросмотр файла",
        )
    })
}

#[pyfunction]
pub(super) fn workspace_web_document<'py>(
    request: &Obj<'py>,
    target: (i64, Obj<'py>),
    kind: &Obj<'py>,
    response: &Dict<'py>,
    limits: (usize, &str, &str),
    services: Triple<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (aid, pid) = target;
    let (ready, document, keep) = services;
    let text = workspace_read_text(response, limits.0, limits.1, refuse, limits.2)?;
    ready.call1((request, aid))?;
    let fragment = document.call1((kind, &text))?;
    let (uid, tag) = scope(request)?;
    let py = request.py();
    let token = keep.call(
        (uid, tag, aid, pid, fragment),
        Some(&obj!(py,"source"=>py.None())),
    )?;
    Ok(obj!(py,"token"=>token,"text"=>text,"version"=>response.get_item("version")?))
}

#[pyfunction]
fn workspace_pdf_info<'py>(
    raw: &Obj<'py>,
    count: &Obj<'py>,
    refuse: &Obj<'py>,
    message: &str,
) -> PyResult<Bound<'py, PyTuple>> {
    project_pdf_info(raw, count)?.ok_or_else(|| denied(refuse, 415, "not_pdf", message))
}

#[pyclass(frozen)]
struct WorkspacePage {
    uid: i64,
    aid: i64,
    key: Py<PyTuple>,
    stamp: Py<PyAny>,
    stored: Option<Py<PyAny>>,
}

#[pymethods]
impl WorkspacePage {
    #[new]
    fn new<'py>(
        request: &Obj<'py>,
        aid: i64,
        pid: &Obj<'py>,
        path: &Obj<'py>,
        pages: &Dict<'py>,
        stamp: Py<PyAny>,
    ) -> PyResult<Self> {
        let (uid, tag) = scope(request)?;
        let key = (aid, pid, path, tag).into_pyobject(request.py())?;
        let stored = match pages.get_item(uid)? {
            Some(data) if !data.is_none() && data.get_item(0)?.eq(&key)? => Some(data.unbind()),
            _ => None,
        };
        Ok(Self {
            uid,
            aid,
            key: key.unbind(),
            stamp,
            stored,
        })
    }

    fn cached<'py>(&self, py: Python<'py>) -> PyResult<Option<Pair<'py>>> {
        let Some(stored) = &self.stored else {
            return Ok(None);
        };
        let stored = stored.bind(py);
        Ok(Some((stored.get_item(1)?, stored.get_item(2)?)))
    }

    fn publish<'py>(
        &self,
        request: &Obj<'py>,
        cache: &Dict<'py>,
        data: &Obj<'py>,
        pages: &Obj<'py>,
        ready: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        ready.call1((request, self.aid))?;
        let py = request.py();
        if self.stored.is_none() {
            cache.set_item(
                self.uid,
                (self.key.bind(py), data, pages, self.stamp.bind(py)),
            )?;
        }
        Ok(obj!(py, "X-Studio-Pages"=>pages.str()?))
    }
}

async fn project_access(io: &Io, request: &Value, aid: i64, pid: &Value) -> PyResult<()> {
    let projects = io
        .wait(|py| {
            py.import("code_transport")?.call_method(
                "ask",
                (request, aid, "projects"),
                Some(&obj!(py,"project"=>pid)),
            )
        })
        .await?;
    Python::attach(|py| {
        py.import("project_access")?
            .call_method1("editable", (request, aid, pid))?;
        if !project_present(projects.bind(py).cast()?, pid.bind(py))? {
            return Err(denied(
                &py.import("code_files")?.getattr("_refuse")?,
                404,
                "not_found",
                "нет такого проекта",
            ));
        }
        Ok(())
    })
}

#[pyfunction]
fn render_editor(_slot: Value, text: String, markdown: bool) -> Task {
    Task::new(move |io| async move {
        let html = io
            .wait(|py| {
                py.import("asyncio")?.call_method(
                    "to_thread",
                    (py.import("chat_exports")?.getattr("file_pdf_html")?, text),
                    Some(&obj!(py,"markdown"=>markdown)),
                )
            })
            .await?;
        io.wait(|py| {
            py.import("chat_exports")?
                .call_method1("render_pdf_async", (html,))
        })
        .await
    })
}

#[pyfunction]
fn workspace_export_document(request: Value, aid: i64, pid: Value) -> Task {
    Task::new(move |io| async move {
        let markdown = Python::attach(|py| {
            let files = py.import("code_files")?;
            py.import("code_transport")?.call_method(
                "project_request",
                (&request, aid, &pid),
                Some(&obj!(py,"edit"=>true)),
            )?;
            let mime = request
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("content-type", ""))?;
            workspace_pdf_mime(
                mime.extract()?,
                &files.getattr("_refuse")?,
                files.getattr("BAD_BODY")?.extract()?,
            )
        })?;
        let raw = io
            .wait(|py| {
                py.import("auth")?.call_method1(
                    "small_body",
                    (&request, py.import("code_files")?.getattr("FILE_MAX")?),
                )
            })
            .await?;
        let text = Python::attach(|py| {
            let f = py.import("code_files")?;
            let data = raw.into_bound(py);
            workspace_pdf_source(
                data.extract()?,
                &f.getattr("_refuse")?,
                f.getattr("TOO_LARGE")?.extract()?,
                f.getattr("BAD_BODY")?.extract()?,
            )
            .map(str::to_owned)
        })?;
        project_access(&io, &request, aid, &pid).await?;
        let pdf = io
            .wait(|py| {
                let uid = request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?;
                let slot = py
                    .import("chat_exports")?
                    .call_method1("pdf_slot", (uid,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (slot, wrap_pyfunction!(render_editor, py)?, text, markdown),
                )
            })
            .await?;
        project_access(&io, &request, aid, &pid).await?;
        Ok(pdf)
    })
}

async fn load_pdf(io: &Io, reply: Value, path: &Value) -> PyResult<(Value, Value)> {
    let suffix = Python::attach(|py| -> PyResult<_> {
        let path = path.bind(py).extract::<&str>()?;
        let extension = format!(
            ".{}",
            path.rsplit('.').next().unwrap_or_default().to_lowercase()
        );
        Ok(py
            .import("office_preview")?
            .getattr("EXTENSIONS")?
            .contains(&extension)?
            .then_some(extension))
    })?;
    if let Some(suffix) = suffix {
        let data = async {
            let raw = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("code_files")?.getattr("_raw_bytes")?, reply),
                    )
                })
                .await?;
            io.wait(|py| {
                py.import("office_preview")?
                    .call_method1("convert", (raw, suffix))
            })
            .await
        }
        .await
        .or_else(|e| {
            Python::attach(|py| {
                if e.is_instance(py, &py.import("office_preview")?.getattr("PreviewError")?) {
                    return Err(denied(
                        &py.import("code_files")?.getattr("_refuse")?,
                        422,
                        "invalid",
                        "Не удалось открыть предпросмотр файла",
                    ));
                }
                Err(e)
            })
        })?;
        let pages = io
            .wait(|py| {
                py.import("code_files")?.call_method1(
                    "_pdfium",
                    (py.import("ocr_render")?.getattr("pdf_page_count")?, &data),
                )
            })
            .await?;
        Ok((data, pages))
    } else {
        let doc = io
            .wait(|py| {
                let files = py.import("code_files")?;
                files.call_method1("_pdfium", (files.getattr("_pdf_load")?, reply))
            })
            .await?;
        Python::attach(|py| doc.extract(py))
    }
}

#[pyfunction]
fn workspace_render_page(request: Value, aid: i64, pid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (preview, path, cached) = Python::attach(|py| -> PyResult<_> {
            py.import("code_transport")?
                .call_method1("project_request", (&request, aid, &pid))?;
            let files = py.import("code_files")?;
            let path = files.call_method1("check_path", (body.getattr(py, "path")?,))?;
            let page = WorkspacePage::new(
                request.bind(py),
                aid,
                pid.bind(py),
                &path,
                files.getattr("PDFS")?.cast()?,
                py.import("clock")?.call_method0("NOW")?.unbind(),
            )?;
            let cached = page
                .cached(py)?
                .map(|(data, pages)| (data.unbind(), pages.unbind()));
            Ok((page, path.unbind(), cached))
        })?;
        let (data, pages) = if let Some(cached) = cached {
            // Снимок не даёт права открыть документ после блокировки или смены моста.
            io.wait(|py| {
                py.import("code_transport")?
                    .call_method1("ask", (&request, aid, "projects"))
            })
            .await?;
            cached
        } else {
            let reply = io
                .wait(|py| {
                    py.import("code_transport")?.call_method(
                        "ask",
                        (&request, aid, "raw"),
                        Some(&obj!(py,"project"=>pid,"path"=>&path)),
                    )
                })
                .await?;
            load_pdf(&io, reply, &path).await?
        };
        let png = io
            .wait(|py| {
                let f = py.import("code_files")?;
                let page = body.bind(py).getattr("page")?;
                if page.gt(&pages)? {
                    return Err(denied(
                        &f.getattr("_refuse")?,
                        404,
                        "page",
                        f.getattr("NO_PAGE")?.extract()?,
                    ));
                }
                f.call_method1(
                    "_pdfium",
                    (
                        py.import("ocr_render")?.getattr("render_page")?,
                        &data,
                        page.sub(1)?,
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            let cache = py.import("code_files")?.getattr("PDFS")?;
            let headers = preview.publish(
                request.bind(py),
                cache.cast()?,
                data.bind(py),
                pages.bind(py),
                &py.import("code_transport")?.getattr("response_ready")?,
            )?;
            Ok((png, headers).into_pyobject(py)?.into_any().unbind())
        })
    })
}

struct Frame {
    request: Value,
    aid: i64,
    pid: Value,
    kept: Value,
}

impl Frame {
    fn ready<'py>(&self, py: Python<'py>) -> PyResult<Option<Dict<'py>>> {
        let f = py.import("code_files")?;
        workspace_frame_ready(
            self.request.bind(py),
            self.aid,
            self.kept.bind(py),
            &f.getattr("code_visualizations")?,
            (
                f.getattr("own_agent")?,
                py.import("code_transport")?.getattr("_session_open")?,
                f.getattr("_refuse")?,
            ),
        )
    }

    async fn image(
        &self,
        io: &Io,
        path: Value,
        urls: Value,
        images: &mut PreviewImages,
    ) -> PyResult<bool> {
        let result = async {
            let data = io
                .wait(|py| {
                    let path = py
                        .import("code_files")?
                        .call_method1("check_path", (path,))?;
                    let opts =
                        obj!(py,"project"=>&self.pid,"path"=>path,"quiet"=>true,"passive"=>true);
                    py.import("code_transport")?.call_method(
                        "ask",
                        (&self.request, self.aid, "raw"),
                        Some(&opts),
                    )
                })
                .await?;
            let image = io
                .wait(|py| {
                    py.import("asyncio")?.call_method(
                        "to_thread",
                        (py.import("code_files")?.getattr("_image_bytes")?, &data),
                        Some(&obj!(py,"max_bytes"=>images.limit())),
                    )
                })
                .await?;
            Ok::<_, PyErr>((data, image))
        }
        .await;
        Python::attach(|py| match result {
            Ok((data, image)) => {
                let (raw, mime): (Obj<'_>, Obj<'_>) = image.into_bound(py).extract()?;
                images.append(
                    urls.bind(py),
                    data.bind(py),
                    mime.extract()?,
                    raw.len()? as i64,
                )
            }
            Err(e) if e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                let code = e.value(py).getattr("detail")?.get_item("code")?;
                match code.extract::<&str>()? {
                    "not_found" | "outside" | "invalid" | "path" | "too_large" | "not_image" => {
                        Ok(true)
                    }
                    _ => Err(e),
                }
            }
            Err(e) => Err(e),
        })
    }
}

#[pyfunction]
fn workspace_visual_page(request: Value, aid: i64, pid: Value, token: Value) -> Task {
    Task::new(move |io| async move {
        let kept = Python::attach(|py| {
            py.import("code_transport")?
                .call_method1("project_request", (&request, aid, &pid))?;
            let f = py.import("code_files")?;
            workspace_frame_lookup(
                request.bind(py),
                (aid, pid.bind(py).clone()),
                token.bind(py),
                f.getattr("code_visualizations")?.getattr("VIEWS")?.cast()?,
                &py.import("clock")?.getattr("NOW")?,
                &f.getattr("_refuse")?,
            )
            .map(Bound::unbind)
        })?;
        let frame = Frame {
            request,
            aid,
            pid,
            kept,
        };
        let projects = io
            .wait(|py| {
                py.import("code_transport")?
                    .call_method1("ask", (&frame.request, aid, "projects"))
            })
            .await?;
        let (mut fragment, source) = Python::attach(|py| -> PyResult<_> {
            let kept = frame.kept.bind(py);
            Ok((kept.get_item(4)?.unbind(), kept.get_item(5)?.unbind()))
        })?;
        if Python::attach(|py| source.is_none(py)) {
            return Python::attach(|py| {
                frame.ready(py)?;
                py.import("my_files")?
                    .call_method1("web_preview", (fragment,))
                    .map(Bound::unbind)
            });
        }
        let mut images = Python::attach(|py| -> PyResult<_> {
            Ok(PreviewImages::new(
                py,
                py.import("code_visualizations")?
                    .getattr("MAX_IMAGE_BYTES")?
                    .extract()?,
                py.import("code_transport")?
                    .getattr("IMAGE_MAX")?
                    .extract()?,
            ))
        })?;
        if Python::attach(|py| source.is_truthy(py))? {
            let relative = io
                .wait(|py| {
                    let dir =
                        visualization_directory(projects.bind(py), frame.pid.bind(py).extract()?)?;
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            py.import("code_visualizations")?
                                .getattr("relative_images")?,
                            fragment,
                            source,
                            dir,
                            py.import("code_files")?.getattr("PATH_MAX")?,
                        ),
                    )
                })
                .await?;
            let (html, refs) = Python::attach(|py| -> PyResult<_> {
                let (html, refs): (Value, Dict<'_>) = relative.into_bound(py).extract()?;
                Ok((
                    html,
                    refs.iter()
                        .map(|(k, v)| (k.unbind(), v.unbind()))
                        .collect::<Vec<_>>(),
                ))
            })?;
            fragment = html;
            for (path, urls) in refs {
                if !frame.image(&io, path, urls, &mut images).await? {
                    break;
                }
            }
            if Python::attach(|py| !images.items.bind(py).is_empty()) {
                io.wait(|py| {
                    py.import("code_transport")?.call_method(
                        "ask",
                        (&frame.request, aid, "projects"),
                        Some(&obj!(py,"passive"=>true)),
                    )
                })
                .await?;
            }
        }
        let document = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("code_visualizations")?.getattr("document")?,
                        fragment,
                        images.items,
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            let headers = frame.ready(py)?;
            let fields = obj!(py,"media_type"=>"text/html","headers"=>headers);
            py.import("code_files")?
                .call_method("Response", (document,), Some(&fields))
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_export_document, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_render_page, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_visual_page, m)?)?;
    m.add_class::<WorkspacePage>()?;
    m.add_function(wrap_pyfunction!(workspace_visualization, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_frame_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_frame_ready, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_web_kind, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_web_document, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_pdf_info, m)?)?;
    Ok(())
}
