//! Open WebUI: принятие сертификата и сессии, подготовка хода и вложений.
use crate::{
    owui_accounts::{owui_add_draft, owui_remove_account},
    owui_events::owui_upload_mime,
    owui_session::{owui_file_card, owui_fingerprint, owui_host, owui_session_valid, owui_signin},
    owui_store::{owui_complete_refresh, owui_send_request},
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Message<'py> = (String, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type List<'py> = Bound<'py, PyList>;

#[path = "owui_submission.rs"]
pub(crate) mod submission;

// Фотографии принимает Open WebUI без обработки. Остальные файлы можно прикрепить
// после completed или failed. Вторая форма включает предупреждение для страницы.
#[derive(PartialEq)]
enum Processing {
    Image,
    Waiting,
    Completed,
    Failed,
}

#[pyclass]
struct OwuiUpload {
    file: Py<PyAny>,
    name: Py<PyAny>,
    stage: Processing,
    deadline: f64,
    seconds: u64,
}

#[pymethods]
impl OwuiUpload {
    #[new]
    fn new(file: Py<PyAny>, name: Py<PyAny>, image: bool, now: f64, seconds: u64) -> Self {
        Self {
            file,
            name,
            stage: if image {
                Processing::Image
            } else {
                Processing::Waiting
            },
            deadline: now + seconds as f64,
            seconds,
        }
    }

    #[getter]
    fn pending(&self) -> bool {
        self.stage == Processing::Waiting
    }

    fn receive<'py>(
        &mut self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        now: &Obj<'py>,
        status: Pair<'py>,
        ok: &Obj<'py>,
        errors: Triple<'py>,
    ) -> PyResult<bool> {
        let deadline = self.deadline.into_bound_py_any(acc.py())?;
        self.stage = match owui_processing(acc, response, &deadline, now, status, ok)? {
            "completed" => Processing::Completed,
            "failed" => Processing::Failed,
            "timeout" => {
                let (log, exception, slow) = errors;
                log.call_method1(
                    "info",
                    (
                        "owui %d: файл не обработан за %d с",
                        acc.getattr("id")?,
                        self.seconds,
                    ),
                )?;
                return Err(PyErr::from_value(exception.call1((504, slow))?));
            }
            _ => Processing::Waiting,
        };
        Ok(self.pending())
    }

    fn publish<'py>(
        &self,
        db: &Obj<'py>,
        acc: &Obj<'py>,
        request: &Obj<'py>,
        checks: Triple<'py>,
        size: usize,
    ) -> PyResult<Dict<'py>> {
        if self.pending() {
            return Err(PyValueError::new_err("Open WebUI file processing"));
        }
        let py = db.py();
        let (recheck, lookup, log) = checks;
        recheck.call1((request,))?;
        let aid = acc.getattr("id")?;
        lookup.call1((acc.getattr("user_id")?, &aid))?;
        let file = self.file.bind(py);
        owui_add_draft(db, &aid, file)?;
        let failed = self.stage == Processing::Failed;
        let note = if failed {
            ", обработка не удалась"
        } else {
            ""
        };
        log.call_method1(
            "info",
            ("owui %d: файл загружен, байт %d%s", aid, size, note),
        )?;
        owui_file_card(
            file,
            self.name.bind(py),
            self.stage == Processing::Image,
            failed,
        )
    }
}

#[pyfunction]
pub(super) fn owui_listing_issue(
    base: &Obj<'_>,
    upstream: &Obj<'_>,
    parse: &Obj<'_>,
) -> PyResult<Option<String>> {
    if upstream.call_method1("is_allowed", (base,))?.is_truthy()? {
        return Ok(None);
    }
    let entry = owui_host(&parse.call1((base,))?, &upstream.getattr("DEFAULT_PORTS")?)?;
    Ok(Some(
        if upstream.call_method0("allowlist")?.contains(&entry)? {
            String::new()
        } else {
            entry
        },
    ))
}

#[pyfunction]
fn owui_certificate_info<'py>(
    der: &Obj<'py>,
    fingerprint: &Obj<'py>,
    load: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = der.py();
    let info =
        obj!(py,"sha256"=>fingerprint.call1((der,))?,"subject"=>py.None(),"not_after"=>py.None());
    let fields = || -> PyResult<Pair<'py>> {
        let cert = load.call1((der,))?;
        let subject = cert.getattr("subject")?.call_method0("rfc4514_string")?;
        let end = cert
            .getattr("not_valid_after_utc")?
            .call_method0("timestamp")?;
        Ok((subject, py.get_type::<PyInt>().call1((end,))?))
    };
    match fields() {
        Ok((subject, end)) => {
            info.set_item("subject", subject)?;
            info.set_item("not_after", end)?;
        }
        Err(err) if err.is_instance_of::<PyValueError>(py) => {}
        Err(err) => return Err(err),
    }
    Ok(info)
}

#[pyfunction]
pub(super) fn owui_verify_certificate<'py>(
    der: &Obj<'py>,
    pinned: &Obj<'py>,
    sha256: &Obj<'py>,
    ssl: &Obj<'py>,
    info: &Obj<'py>,
) -> PyResult<(Option<Obj<'py>>, Option<Obj<'py>>)> {
    if pinned.is_truthy()? && der.eq(ssl.call_method1("PEM_cert_to_DER_cert", (pinned,))?)? {
        return Ok((None, None));
    }
    let public = info.call1((der,))?;
    if !sha256.is_truthy()?
        || owui_fingerprint(sha256) != owui_fingerprint(&public.get_item("sha256")?)
    {
        return Ok((None, Some(public)));
    }
    Ok((
        Some(ssl.call_method1("DER_cert_to_PEM_cert", (der,))?),
        None,
    ))
}

#[pyfunction]
pub(super) fn owui_login_result<'py>(
    acc: &Obj<'py>,
    response: &Obj<'py>,
    refused: &Obj<'py>,
    json_body: &Obj<'py>,
) -> PyResult<(&'static str, Option<Dict<'py>>)> {
    let status = response.getattr("status_code")?.extract::<i32>()?;
    if matches!(status, 400 | 401 | 403) {
        return Ok(("login", None));
    }
    refused.call1((acc, response))?;
    let body = json_body.call1((response,))?.cast_into::<PyDict>()?;
    Ok((owui_signin(status, &body), Some(body)))
}

#[pyfunction]
pub(super) fn owui_login_conflict(
    acc: &Obj<'_>,
    known: &Obj<'_>,
    found: &Obj<'_>,
    duplicate: &Obj<'_>,
) -> PyResult<Option<&'static str>> {
    let id = found.get_item("id")?;
    if known.is_truthy()? {
        return Ok(id.ne(known)?.then_some("other"));
    }
    let args = (acc.getattr("user_id")?, acc.getattr("base_url")?, id);
    let options = obj!(acc.py(),"skip"=>acc.getattr("id")?);
    Ok(duplicate
        .call(args, Some(&options))?
        .is_truthy()?
        .then_some("exists"))
}

#[pyfunction]
pub(super) fn owui_optional_secret<'py>(
    tokens: &Obj<'py>,
    aid: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    match tokens.call_method1("load", (aid,)) {
        Ok(secret) => Ok(Some(secret)),
        Err(err) if err.matches(tokens.py(), tokens.getattr("Relogin")?)? => Ok(None),
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(crate) fn owui_disconnect<'py>(
    db: &Obj<'py>,
    tokens: &Obj<'py>,
    aid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<(Option<Obj<'py>>, Obj<'py>)> {
    let secret = owui_optional_secret(tokens, aid)?;
    let token = tokens.call_method1("_fresh", (aid,))?;
    tokens.call_method1("forget", (aid,))?;
    owui_remove_account(db, aid, uid)?;
    Ok((secret, token))
}

#[pyfunction]
pub(crate) fn owui_revoke_refresh<'py>(secret: &Obj<'py>, new: &Obj<'py>) -> PyResult<Dict<'py>> {
    let mut id = secret.getattr("pending_request_id")?;
    if !id.is_truthy()? {
        id = new.call0()?.getattr("hex")?;
    }
    Ok(obj!(secret.py(),"refresh_token"=>secret.getattr("refresh_token")?,"request_id"=>id))
}

#[pyfunction]
pub(super) fn owui_refreshed<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    session_id: &Obj<'py>,
    response: &Obj<'py>,
    json_body: &Obj<'py>,
    hooks: Triple<'py>,
    cache: (Dict<'py>, f64),
) -> PyResult<(&'static str, Option<Obj<'py>>)> {
    let status = response.getattr("status_code")?.extract::<i32>()?;
    if status == 401 {
        return Ok(("rejected", None));
    }
    let body = json_body.call1((response,))?.cast_into::<PyDict>()?;
    if !owui_session_valid(status, &body, false) {
        return Ok(("unavailable", None));
    }
    Ok((
        "ok",
        owui_complete_refresh(db, aid, session_id, &body, hooks, cache)?,
    ))
}

#[pyfunction]
pub(super) fn owui_tree_view<'py>(
    acc: &Obj<'py>,
    pinned: &Obj<'py>,
    folders: &Obj<'py>,
    chats: &Obj<'py>,
    read_chats: &Obj<'py>,
    read_folders: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = acc.py();
    let pinned = read_chats.call1((acc, pinned))?;
    let folders = if matches!(folders.getattr("status_code")?.extract::<u16>()?, 403 | 404) {
        PyList::empty(py).into_any()
    } else {
        read_folders.call1((acc, folders))?
    };
    Ok(obj!(py,"pinned"=>pinned,"folders"=>folders,"chats"=>read_chats.call1((acc,chats))?))
}

#[pyfunction]
fn owui_send_input<'py>(body: &Obj<'py>) -> PyResult<Option<Pair<'py>>> {
    let text = body.getattr("text")?;
    if !text.call_method0("strip")?.is_truthy()? && !body.getattr("files")?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some((body.getattr("model")?.call_method0("strip")?, text)))
}

#[pyfunction]
fn owui_message_request<'py>(
    acc: &Obj<'py>,
    responses: Triple<'py>,
    fields: Message<'py>,
    previous: &List<'py>,
    items: &List<'py>,
    readers: Triple<'py>,
    handlers: Triple<'py>,
) -> PyResult<Option<(Obj<'py>, Dict<'py>)>> {
    let py = acc.py();
    let (ok, refused, json_body) = readers;
    let (config_r, settings_r, models_r) = responses;
    let config = ok.call1((acc, config_r, py.get_type::<PyDict>()))?;
    refused.call1((acc, &settings_r))?;
    let settings = if settings_r.getattr("status_code")?.eq(200)? {
        json_body.call1((settings_r,))?
    } else {
        PyDict::new(py).into_any()
    };
    let models = ok
        .call1((acc, models_r, py.get_type::<PyDict>()))?
        .call_method1("get", ("data",))?;
    owui_send_request(
        &config, &models, &settings, fields, previous, items, handlers,
    )
}

#[pyfunction]
fn owui_resolved<'py>(
    acc: &Obj<'py>,
    chat: &Obj<'py>,
    message_id: &Obj<'py>,
    response: &Obj<'py>,
    link: &Obj<'py>,
    status: Pair<'py>,
    ok: &Obj<'py>,
) -> PyResult<bool> {
    let py = acc.py();
    let aid = acc.getattr("id")?;
    let forget = || {
        link.getattr("WAITING")?
            .call_method1("pop", ((&aid, chat), py.None()))
    };
    if response.getattr("status_code")?.eq(409)? {
        forget()?;
        return Ok(false);
    }
    status.0.call1((acc, response, status.1))?;
    let result = ok.call1((acc, response, py.get_type::<PyDict>()))?;
    if result.call_method1("get", ("task_ids",))?.is_truthy()? {
        forget()?;
    } else {
        link.call_method1("untrack", (aid, message_id))?;
    }
    Ok(true)
}

#[pyfunction]
fn owui_upload_request<'py>(
    headers: &Obj<'py>,
    data: &Obj<'py>,
    decode: &Obj<'py>,
    clean: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool, &'static str, Dict<'py>)> {
    let py = data.py();
    let raw = headers.call_method1("get", ("x-studio-name", ""))?;
    let name = clean.call1((decode.call1((raw,))?,))?;
    let (mime, image) = owui_upload_mime(
        py,
        headers
            .call_method1("get", ("content-type", ""))?
            .extract()?,
    );
    let path = if image {
        "/api/v1/files/?process=false"
    } else {
        "/api/v1/files/"
    };
    let files = obj!(py,"file"=>(&name,data,mime));
    Ok((name, image, path, files))
}

#[pyfunction]
fn owui_processing<'py>(
    acc: &Obj<'py>,
    response: &Obj<'py>,
    deadline: &Obj<'py>,
    now: &Obj<'py>,
    status: Pair<'py>,
    ok: &Obj<'py>,
) -> PyResult<&'static str> {
    status.0.call1((acc, response, status.1))?;
    let stage = ok
        .call1((acc, response, acc.py().get_type::<PyDict>()))?
        .call_method1("get", ("status",))?;
    if stage.eq("completed")? {
        return Ok("completed");
    }
    if stage.eq("failed")? {
        return Ok("failed");
    }
    Ok(if now.call0()?.ge(deadline)? {
        "timeout"
    } else {
        "pending"
    })
}

#[pyfunction]
fn owui_upload_too_large(headers: &Obj<'_>, maximum: u64) -> PyResult<bool> {
    let length = headers
        .call_method1("get", ("content-length", ""))?
        .call_method0("strip")?;
    Ok(length.call_method0("isdigit")?.is_truthy()?
        && headers
            .py()
            .get_type::<PyInt>()
            .call1((length,))?
            .gt(maximum)?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    submission::register(m)?;
    m.add_class::<OwuiUpload>()?;
    m.add_function(wrap_pyfunction!(owui_listing_issue, m)?)?;
    m.add_function(wrap_pyfunction!(owui_certificate_info, m)?)?;
    m.add_function(wrap_pyfunction!(owui_verify_certificate, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_result, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_conflict, m)?)?;
    m.add_function(wrap_pyfunction!(owui_optional_secret, m)?)?;
    m.add_function(wrap_pyfunction!(owui_disconnect, m)?)?;
    m.add_function(wrap_pyfunction!(owui_revoke_refresh, m)?)?;
    m.add_function(wrap_pyfunction!(owui_refreshed, m)?)?;
    m.add_function(wrap_pyfunction!(owui_tree_view, m)?)?;
    m.add_function(wrap_pyfunction!(owui_send_input, m)?)?;
    m.add_function(wrap_pyfunction!(owui_message_request, m)?)?;
    m.add_function(wrap_pyfunction!(owui_resolved, m)?)?;
    m.add_function(wrap_pyfunction!(owui_upload_request, m)?)?;
    m.add_function(wrap_pyfunction!(owui_processing, m)?)?;
    m.add_function(wrap_pyfunction!(owui_upload_too_large, m)?)?;
    Ok(())
}
