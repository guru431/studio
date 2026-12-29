//! Память предпросмотра привязана к учётке, сессии, компьютеру и проекту.
//! Состояние повторно проверяется после чтения с моста и рендера.
use crate::{
    agent_exchange::agent_session_tag,
    project_delivery::{preview_lookup, project_pdf_info},
    project_inputs::{preview_raster, preview_web_kind},
    sqlite::Obj,
    workspace_previews::{denied, workspace_read_text},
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
fn workspace_visualization<'py>(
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
fn workspace_web_kind(path: &str, refuse: &Obj<'_>) -> PyResult<&'static str> {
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
fn workspace_web_document<'py>(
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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkspacePage>()?;
    m.add_function(wrap_pyfunction!(workspace_visualization, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_frame_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_frame_ready, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_web_kind, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_web_document, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_pdf_info, m)?)?;
    Ok(())
}
