//! Публичная ссылка на файл проекта. Повторно проверяем источник после
//! проверки пароля и перед выдачей каждого блока. Данные не попадают в журнал.
use crate::{
    content_delivery::delivery_password_failure,
    personal_delivery::{folder_download_check, folder_issue, folder_live},
    project_delivery::{project_link_choice, project_recipient_ids},
    shared_files::shared_file,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Six<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

fn missing<T>(gone: &Obj<'_>) -> PyResult<T> {
    Err(PyErr::from_value(gone.call0()?))
}

#[pyfunction]
pub(super) fn project_link_url(
    request: &Obj<'_>,
    token: &str,
    origin: &Obj<'_>,
    config: &Obj<'_>,
) -> PyResult<String> {
    let current = origin.call1((request,))?;
    let base = if current.is_truthy()? {
        current.extract::<String>()?
    } else {
        config
            .getattr("origin")?
            .extract::<&str>()?
            .trim_end_matches('/')
            .to_owned()
    };
    Ok(format!("{base}/f#{token}"))
}

#[pyfunction]
fn project_link_users<'py>(
    db: &Obj<'py>,
    names: &Obj<'py>,
    http: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    if let Some(users) = project_recipient_ids(db, names)? {
        return Ok(users);
    }
    let issue = obj!(db.py(),"code"=>"users","message"=>"проверьте логины получателей");
    Err(PyErr::from_value(http.call1((422, issue))?))
}

#[pyfunction]
pub(super) fn project_link_issued<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
    fields: (i64, Obj<'py>, Obj<'py>),
    policy: (Obj<'py>, Obj<'py>, usize, Obj<'py>),
    providers: Four<'py>,
    services: Six<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (uid, names, password) = fields;
    let (http, gone, record, ip, url, recheck) = services;
    recheck.call1((request,))?;
    let (token, id, expires) =
        match folder_issue(db, uid, body, &names, &password, policy, providers) {
            Ok(Some(issued)) => issued,
            Ok(None) => return missing(&gone),
            Err(e)
                if e.is_instance_of::<PyValueError>(py) && e.value(py).to_string() == "links" =>
            {
                let issue = obj!(py, "code"=>"links", "message"=>"слишком много ссылок");
                return Err(PyErr::from_value(http.call1((409, issue))?));
            }
            Err(e) => return Err(e),
        };
    let details =
        obj!(py,"digest"=>request.getattr("state")?.getattr("digest")?,"ip"=>ip.call1((request,))?);
    record.call((uid, "file_link_create"), Some(&details))?;
    Ok(obj!(py,"id"=>id,"url"=>url.call1((request,token))?,"expires"=>expires))
}

#[pyfunction]
fn project_link_live<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    target: Pair<'py>,
    streaming: bool,
    lookup: Triple<'py>,
    checks: Four<'py>,
) -> PyResult<Obj<'py>> {
    let (token, id) = target;
    let (digest, clock, gone) = lookup;
    let hash = if token.is_none() {
        token
    } else {
        digest.call1((token,))?
    };
    match folder_live(
        db,
        request,
        clock.call0()?.extract()?,
        &hash,
        &id,
        streaming,
        checks,
    )? {
        Some(row) => Ok(row),
        None => missing(&gone),
    }
}

#[pyfunction]
pub(super) fn project_link_verified<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    row: &Obj<'py>,
    password: (Obj<'py>, Obj<'py>, bool),
    readers: Triple<'py>,
    services: Triple<'py>,
    failures: (Obj<'py>, Obj<'py>, i64, Obj<'py>),
) -> PyResult<Pair<'py>> {
    let py = db.py();
    let (id, token, verified) = password;
    let (live, entries, gone) = readers;
    let (refund, address, ip) = services;
    let mut current = row.clone();
    if !id.is_none() {
        if verified {
            refund.call1(("project-link-password", &id))?;
        }
        // За время хеширования мог закончиться срок или исчезнуть ссылка.
        current = live.call((request,), Some(&obj!(py,"token"=>token)))?;
        if !verified {
            let (record, notify, limit, title) = failures;
            if delivery_password_failure(db, row, request, &ip, &record, limit)? {
                let body = obj!(py,"ru"=>"Файловая ссылка отозвана после неверных паролей","en"=>"File link revoked after incorrect passwords");
                notify.call(
                    (
                        row.get_item("user_id")?,
                        body,
                        "settings/security",
                        format!("file-{id}"),
                    ),
                    Some(&obj!(py,"title"=>title)),
                )?;
            }
            return missing(&gone);
        }
    }
    let items = entries.call1((&current,))?;
    refund.call1(("file_link", address.call1((request,))?))?;
    Ok((current, items))
}

#[pyfunction]
fn project_link_selection<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    item: &Obj<'py>,
    now: &Obj<'py>,
    files: &Obj<'py>,
    gone: &Obj<'py>,
) -> PyResult<(String, Obj<'py>)> {
    match project_link_choice(
        db,
        row,
        item,
        now,
        &files.getattr("protected_media")?,
        &files.getattr("_readable")?,
        files.getattr("DEPTH_MAX")?.extract()?,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(db.py()) => missing(gone),
        result => result,
    }
}

#[pyclass(frozen)]
pub(super) struct ProjectDownload {
    id: Py<PyAny>,
    item: Py<PyAny>,
    choice: Py<PyAny>,
    #[pyo3(get)]
    filename: String,
    #[pyo3(get)]
    media: Py<PyAny>,
}

impl ProjectDownload {
    fn check<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        status: Option<u16>,
        callbacks: Pair<'py>,
    ) -> PyResult<bool> {
        let py = db.py();
        folder_download_check(
            db,
            request,
            self.id.bind(py),
            self.item.bind(py),
            self.choice.bind(py),
            status,
            callbacks,
        )
    }
}

#[pymethods]
impl ProjectDownload {
    #[new]
    pub(super) fn new<'py>(
        request: &Obj<'py>,
        row: &Obj<'py>,
        item: &Obj<'py>,
        session: &Obj<'py>,
        cookie: &Obj<'py>,
        handlers: Triple<'py>,
    ) -> PyResult<Self> {
        let choice = shared_file(request, row, item, session, cookie, handlers)?;
        let name = choice.get_item(0)?.extract::<String>()?;
        let filename = name.rsplit('/').next().unwrap_or_default().to_owned();
        let media = choice.get_item(1)?.unbind();
        Ok(Self {
            id: row.get_item("id")?.unbind(),
            item: item.clone().unbind(),
            choice: choice.unbind(),
            filename,
            media,
        })
    }

    pub(super) fn available<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        callbacks: Pair<'py>,
        http: &Obj<'py>,
    ) -> PyResult<bool> {
        match self.check(db, request, None, callbacks) {
            Err(e) if e.is_instance(db.py(), http) => Ok(false),
            result => result,
        }
    }

    pub(super) fn deliver<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        response: &Obj<'py>,
        callbacks: Pair<'py>,
        gone: &Obj<'py>,
        public: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let status = response.getattr("status_code")?.extract()?;
        if !self.check(db, request, Some(status), callbacks)? {
            return missing(gone);
        }
        let headers = response.getattr("headers")?;
        headers.call_method1("update", (public,))?;
        headers.set_item("Content-Security-Policy", "default-src 'none'; sandbox")?;
        Ok(response.clone())
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_link_url, m)?)?;
    m.add_class::<ProjectDownload>()?;
    m.add_function(wrap_pyfunction!(project_link_users, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_issued, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_live, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_verified, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_selection, m)?)?;
    Ok(())
}
