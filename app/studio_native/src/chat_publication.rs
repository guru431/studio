//! Публикация снимков чата и записей разделов. После ожидания моста или
//! проверки PIN сервер ещё раз сверяет владельца, версию ссылки и доступность источника.
use crate::dialog_copies::{share_release_attempt, share_reserve_attempt, share_store_snapshot};
use crate::dialog_export_io::dialog_share_update;
use crate::dialog_links::{dialog_shared_translation, dialog_visitor_file};
use crate::dialog_rules::dialog_shared_record;
use crate::share_views::share_history_page;
use crate::snapshots::agent_messages;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Issued<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Publication<'py> = (Obj<'py>, Obj<'py>, Option<Issued<'py>>);
type Details<'py> = (bool, Obj<'py>, Obj<'py>, Obj<'py>);
type Reservation<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, f64);
type Timing = (f64, f64, usize, usize);

#[pyclass(module = "studio_native._core")]
struct ChatSharePages {
    pages: Py<PyList>,
    before: Py<PyAny>,
    total: usize,
    count: usize,
}

#[pymethods]
impl ChatSharePages {
    #[new]
    fn new(py: Python<'_>) -> Self {
        Self {
            pages: PyList::empty(py).unbind(),
            before: py.None(),
            total: 0,
            count: 0,
        }
    }

    #[getter]
    fn before(&self, py: Python<'_>) -> Py<PyAny> {
        self.before.clone_ref(py)
    }

    fn accept<'py>(
        &mut self,
        data: &Dict<'py>,
        limit: usize,
        maximum: usize,
        refuse: &Obj<'py>,
    ) -> PyResult<bool> {
        let py = data.py();
        let Some((items, start, total, count)) =
            share_history_page(data, self.before.bind(py), self.total, self.count)?
        else {
            return Err(PyErr::from_value(refuse.call1((
                502,
                "bridge",
                "мост ответил непонятно",
            ))?));
        };
        if total > limit || count > maximum {
            return Err(PyErr::from_value(refuse.call1((
                413,
                "share_size",
                "переписка слишком большая для ссылки",
            ))?));
        }
        let done = start.eq(0)?;
        self.pages.bind(py).append(items)?;
        self.before = start.unbind();
        self.total = total;
        self.count = count;
        Ok(done)
    }

    fn snapshot<'py>(
        &self,
        title: &Obj<'py>,
        encode: &Obj<'py>,
    ) -> PyResult<(Dict<'py>, List<'py>)> {
        let py = title.py();
        let (messages, wanted) = agent_messages(self.pages.bind(py))?;
        let snapshot = obj!(py,"title"=>title,"messages"=>messages);
        encode.call1((&snapshot,))?;
        Ok((snapshot, wanted))
    }
}

#[pyfunction]
fn chat_share_check<'py>(
    request: &Obj<'py>,
    body: &Obj<'py>,
    snapshot: &Obj<'py>,
    raw: &Obj<'py>,
    source: &Dict<'py>,
    expected: &Obj<'py>,
    refresh: bool,
) -> PyResult<Publication<'py>> {
    let py = request.py();
    let app = py.import("chat_shares")?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let kind = source.call_method1("get", ("item_kind",))?;
    let agent = source.call_method1("get", ("agent_id",))?.is_truthy()?;
    let section = if agent {
        PyString::new(py, "code").into_any()
    } else if kind.is_truthy()? {
        app.getattr("SECTIONS")?.get_item(&kind)?
    } else {
        PyString::new(py, "chat").into_any()
    };
    app.call_method1("_owner_open", (request, section))?;
    let id = source.call_method1("get", ("chat_id",))?;
    if id.is_truthy()? {
        let chat = app.getattr("chat")?;
        chat.call_method1(
            "unprotected",
            (chat.call_method1("_chat_row", (&uid, id))?,),
        )?;
    }
    let owui = kind.eq(app.getattr("OWUI")?)?;
    if app.getattr("_ROWS")?.contains(&kind)? {
        app.call_method1(
            "_shareable_row",
            (&kind, &uid, source.as_any().get_item("item_id")?),
        )?;
    } else if owui {
        let account = source
            .as_any()
            .get_item("item_id")?
            .call_method1("split", (":", 1))?
            .get_item(0)?;
        app.getattr("owui")?
            .call_method1("load", (&uid, py.get_type::<PyInt>().call1((account,))?))?;
    }
    let current = app.call_method("_owned", (request,), Some(source))?;
    let security = app.getattr("security")?;
    let data = (snapshot.clone(), raw.clone(), kind.eq("transcripts")?);
    let callbacks = (
        security.getattr("decrypt")?,
        app.getattr("_published")?,
        app.getattr("_encode")?,
        app.getattr("InvalidToken")?,
    );
    let result = dialog_share_update(&current, expected, refresh, body, data, callbacks)?;
    if result.eq("changed")? {
        return Err(PyErr::from_value(app.call_method1(
            "_refuse",
            (
                409,
                "share_changed",
                "настройки ссылки изменились — откройте окно заново",
            ),
        )?));
    }
    if result.eq("gone")? {
        app.call_method0("_gone")?;
    }
    if result.eq("invalid")? {
        return Err(PyErr::from_value(app.call_method1(
            "_refuse",
            (
                409,
                "share_gone",
                "адрес этой ссылки не восстановить — создайте новую",
            ),
        )?));
    }
    if !result.is_none() {
        return Ok((result, current, None));
    }
    let label = if agent || owui {
        security.call_method1("encrypt", (snapshot.get_item("title")?,))?
    } else {
        py.None().into_bound(py)
    };
    let token = security.call_method0("new_token")?;
    let share = app.getattr("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    let now = app.getattr("clock")?.call_method0("NOW")?;
    Ok((result, current, Some((token, share, now, label))))
}

#[pyfunction]
fn chat_share_publish<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    source: &Dict<'py>,
    current: &Obj<'py>,
    issued: Issued<'py>,
    sealed: Pair<'py>,
    details: Details<'py>,
) -> PyResult<()> {
    let (token, id, now, label) = issued;
    let (refresh, body, pin_hash, files) = details;
    let new = if refresh {
        None
    } else {
        let security = db.py().import("security")?;
        Some((
            security.call_method1("digest", (&token,))?,
            security.call_method1("encrypt", (token,))?,
            pin_hash,
            now,
            body.getattr("days")?,
        ))
    };
    share_store_snapshot(
        db,
        uid,
        &id,
        source,
        current,
        (sealed.0, sealed.1, label),
        (new, files),
    )
}

#[pyfunction]
fn chat_share_record<'py>(
    db: &Obj<'py>,
    kind: &str,
    uid: &Obj<'py>,
    id: &Obj<'py>,
    source: bool,
    row: &Obj<'py>,
    transcript: &Obj<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let py = db.py();
    let app = py.import("chat_shares")?;
    let mut row = row.clone();
    let not_ready = |text: &str| -> PyResult<PyErr> {
        Ok(PyErr::from_value(app.call_method1("_not_ready", (text,))?))
    };
    let content = match kind {
        "translations" => {
            let translate = app.getattr("translate")?;
            if !translate
                .getattr("TERMINAL")?
                .contains(row.get_item("state")?)?
            {
                return Err(not_ready("перевода ещё нет")?);
            }
            let text = translate.call_method1("joined", (id,))?;
            if !text.is_truthy()? {
                return Err(not_ready("перевода ещё нет")?);
            }
            (dialog_shared_translation(db, id)?, text)
                .into_pyobject(py)?
                .into_any()
        }
        "scans" => {
            let ocr = app.getattr("ocr")?;
            row = ocr.call_method1("_readable", (uid, id))?;
            ocr.call_method1("_page_list", (id,))?
        }
        _ => transcript.clone(),
    };
    let display = (
        app.getattr("speeches")?.getattr("TERMINAL")?,
        app.getattr("PLACEHOLDER")?,
    );
    let (issue, result) = dialog_shared_record(
        kind,
        &row,
        &content,
        uid,
        source,
        &app.getattr("_media")?,
        display,
    )?;
    match issue {
        Some("running") => return Err(not_ready("дождитесь озвучки или отмените её")?),
        Some("empty") => {
            return Err(not_ready(if kind == "speeches" {
                "озвучка ещё не готова"
            } else {
                "в чате ещё нет готовых озвучек"
            })?);
        }
        Some("waiting") => {
            return Err(not_ready(if kind == "images" {
                "картинка ещё не готова"
            } else {
                "ролик ещё не готов"
            })?);
        }
        _ => {}
    }
    let Some((snapshot, files)) = result else {
        return Err(PyErr::from_value(app.call_method1(
            "HTTPException",
            (404, app.getattr("media")?.getattr("GONE")?),
        )?));
    };
    app.call_method1("_encode", (&snapshot,))?;
    Ok((snapshot, files))
}

#[pyfunction]
fn chat_share_attempt<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
    limits: Timing,
) -> PyResult<Reservation<'py>> {
    let app = db.py().import("chat_shares")?;
    app.call_method1("_same_origin", (request,))?;
    let now = app.getattr("clock")?.call_method0("NOW")?.extract()?;
    app.call_method0("_expire")?;
    let digest = app.getattr("security")?.getattr("digest")?;
    let ip = digest.call1((app.getattr("auth")?.call_method1("client_ip", (request,))?,))?;
    let Some((row, reserved)) = share_reserve_attempt(
        db,
        now,
        &ip,
        limits,
        &app.getattr("_public_share")?,
        &body.getattr("token")?,
        &digest,
    )?
    else {
        return Err(PyErr::from_value(app.call_method1(
            "_refuse",
            (
                429,
                "share_locked",
                "слишком много попыток — подождите 15 минут",
            ),
        )?));
    };
    Ok((row, reserved, ip, now))
}

#[pyfunction]
fn chat_share_verified<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    attempt: Reservation<'py>,
    snapshot: &Obj<'py>,
    view: f64,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let app = py.import("chat_shares")?;
    let (row, reserved, ip, now) = attempt;
    let current = app.call_method1("_public_share", (row.get_item("token_hash")?,))?;
    let sid = row.get_item("id")?;
    if !current.get_item("id")?.eq(&sid)? {
        return Err(PyErr::from_value(app.call_method0("_refuse")?));
    }
    if snapshot.is_none() {
        app.call_method1("_wrong_pin", (request, current, reserved))?;
        return Err(PyErr::from_value(
            app.call_method1("_refuse", (403, "share_pin", "неверный PIN"))?,
        ));
    }
    let security = app.getattr("security")?;
    let credentials = (security.getattr("new_token")?, security.getattr("digest")?);
    let access = share_release_attempt(db, &sid, &ip, now, view, Some(credentials))?;
    let result = obj!(py,"access"=>access);
    result.update(snapshot.cast::<PyDict>()?.as_mapping())?;
    Ok(result)
}

#[pyfunction]
fn chat_share_file<'py>(
    db: &Obj<'py>,
    visitor: &Obj<'py>,
    mid: &Obj<'py>,
    media: &Obj<'py>,
    protected: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let uid = visitor.get_item("user_id")?;
    let row = dialog_visitor_file(db, &visitor.get_item("id")?, mid, &uid)?;
    if row.is_none() {
        return Err(PyErr::from_value(refuse.call0()?));
    }
    let path = media.call_method1("_file", (&row, false))?;
    if protected.call1((uid, mid))?.is_truthy()? {
        return Err(PyErr::from_value(refuse.call0()?));
    }
    Ok((row, path))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ChatSharePages>()?;
    m.add_function(wrap_pyfunction!(chat_share_check, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_publish, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_record, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_verified, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_file, m)?)?;
    Ok(())
}
