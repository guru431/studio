//! Единая проверка ответов Open WebUI. В журнал идут только коды,
//! идентификатор учётки и названия полей из Shape.
use crate::{
    owui::{Shape, branch, call_questions, chat_files, chat_item, prompt_suggestions},
    owui_accounts::{
        owui_checked_body, owui_forget_share, owui_has_draft, owui_owned_account,
        owui_rename_account,
    },
    owui_delivery::{owui_resolve_body, owui_submitted},
    owui_events::owui_file_headers,
    owui_flow::{owui_answers, owui_attachment, owui_catalog, owui_lists},
    owui_requests::{owui_listing_issue, owui_login_result, owui_verify_certificate},
    owui_session::{owui_base, owui_id_valid, owui_label, owui_server, owui_session_valid},
    provider_limits::{owui_bad_shape, owui_response_status},
    source_exchange::owui_delivery_state,
    sqlite::Obj,
};
use pyo3::exceptions::{PyTypeError, PyUnicodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
use std::collections::HashSet;

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Catalog<'py> = (Bound<'py, PyList>, HashSet<String>, bool);
type Issue = Py<PyAny>;

#[pyclass(frozen)]
pub(crate) struct OwuiResponses {
    error: Py<PyAny>,
    log: Py<PyAny>,
    busy: Issue,
    offline: Issue,
    refused: Issue,
    no_chat: Issue,
    no_file: Issue,
}

impl OwuiResponses {
    fn label(&self, body: &Obj<'_>, empty: &Obj<'_>) -> PyResult<String> {
        let label = owui_label(body.getattr("label")?.extract()?);
        if label.is_empty() {
            return self.reject(422, empty);
        }
        Ok(label)
    }

    fn reject<T>(&self, code: u16, detail: &Obj<'_>) -> PyResult<T> {
        Err(PyErr::from_value(
            self.error.bind(detail.py()).call1((code, detail))?,
        ))
    }

    fn malformed<T>(&self, acc: &Obj<'_>) -> PyResult<T> {
        Err(PyErr::from_value(self.shape_error(acc)?))
    }

    fn view<T>(&self, acc: &Obj<'_>, result: PyResult<T>) -> PyResult<T> {
        let py = acc.py();
        match result {
            Err(e) if e.is_instance_of::<Shape>(py) => {
                self.log.bind(py).call_method1(
                    "warning",
                    (
                        "owui %d: форма ответа не сошлась (%s)",
                        acc.getattr("id")?,
                        e.value(py),
                    ),
                )?;
                self.malformed(acc)
            }
            result => result,
        }
    }

    fn checked<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        kind: &Obj<'py>,
        missing: Option<&Obj<'py>>,
    ) -> PyResult<Obj<'py>> {
        let py = acc.py();
        self.status(acc, response, missing)?;
        if let Some((body,)) = owui_checked_body(response, kind)? {
            return Ok(body);
        }
        self.log.bind(py).call_method1(
            "warning",
            (
                "owui %d: ответ Open WebUI не той формы (код %d)",
                acc.getattr("id")?,
                response.getattr("status_code")?,
            ),
        )?;
        self.malformed(acc)
    }

    fn object<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        missing: &Issue,
    ) -> PyResult<Dict<'py>> {
        let py = acc.py();
        let data = self.checked(
            acc,
            response,
            py.get_type::<PyDict>().as_any(),
            Some(missing.bind(py)),
        )?;
        Ok(data.cast_into()?)
    }

    fn listing<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        folders: bool,
    ) -> PyResult<Vec<Dict<'py>>> {
        let data = self.ok(acc, response, acc.py().get_type::<PyList>().as_any())?;
        self.view(acc, owui_lists(data.cast()?, folders))
    }

    // Чужой чат и чужой файл Open WebUI скрывает в том числе за 401.
    // Это не отказ токену. Прочие 4xx при чтении означают неожиданную форму.
    fn readable(&self, response: &Obj<'_>, missing: &Issue) -> PyResult<()> {
        if matches!(
            response.getattr("status_code")?.extract::<u16>()?,
            401 | 403 | 404
        ) {
            return self.reject(404, missing.bind(response.py()));
        }
        Ok(())
    }
}

#[pymethods]
impl OwuiResponses {
    #[new]
    fn new(
        error: Py<PyAny>,
        log: Py<PyAny>,
        issues: (Issue, Issue, Issue),
        missing: (Issue, Issue),
    ) -> Self {
        let (busy, offline, refused) = issues;
        let (no_chat, no_file) = missing;
        Self {
            error,
            log,
            busy,
            offline,
            refused,
            no_chat,
            no_file,
        }
    }

    fn shape_error<'py>(&self, acc: &Obj<'py>) -> PyResult<Obj<'py>> {
        self.error
            .bind(acc.py())
            .call1((502, owui_bad_shape(&acc.getattr("version")?)?))
    }

    fn account<'py>(
        &self,
        db: &Obj<'py>,
        uid: &Obj<'py>,
        aid: &Obj<'py>,
        missing: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let row = owui_owned_account(db, aid, uid)?;
        if row.is_none() {
            return self.reject(404, missing);
        }
        Ok(row)
    }

    fn candidate<'py>(
        &self,
        uid: &Obj<'py>,
        body: &Obj<'py>,
        services: Triple<'py>,
        issues: Triple<'py>,
    ) -> PyResult<Obj<'py>> {
        let (httpx, upstream, account) = services;
        let (empty, bad_url, https_only) = issues;
        let label = self.label(body, &empty)?;
        let base = self.base(
            &body.getattr("url")?,
            &httpx,
            &upstream.getattr("DEFAULT_PORTS")?,
            &bad_url,
        )?;
        let base = PyString::new(uid.py(), &base);
        self.allow(&base, &upstream, &httpx.getattr("URL")?, &https_only)?;
        account.call1((0, uid, label, base, uid.py().None(), "ok"))
    }

    fn rename<'py>(
        &self,
        db: &Obj<'py>,
        uid: &Obj<'py>,
        aid: &Obj<'py>,
        body: &Obj<'py>,
        issues: Pair<'py>,
    ) -> PyResult<Obj<'py>> {
        let (missing, empty) = issues;
        self.account(db, uid, aid, &missing)?;
        let label = PyString::new(db.py(), &self.label(body, &empty)?);
        owui_rename_account(db, &label, aid, uid)?;
        self.account(db, uid, aid, &missing)
    }

    fn identifier<'py>(&self, value: &Obj<'py>, missing: &Obj<'py>) -> PyResult<Obj<'py>> {
        if !owui_id_valid(value, true, false) {
            return self.reject(404, missing);
        }
        Ok(value.clone())
    }

    fn share_source<'py>(
        &self,
        request: &Obj<'py>,
        aid: &Obj<'py>,
        chat: &Obj<'py>,
        load: &Obj<'py>,
        kind: &Obj<'py>,
    ) -> PyResult<(Obj<'py>, Dict<'py>)> {
        let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
        let account = load.call1((uid, aid))?;
        self.identifier(chat, self.no_chat.bind(chat.py()))?;
        Ok((
            account,
            obj!(chat.py(), "item_kind" => kind, "item_id" => format!("{aid}:{chat}")),
        ))
    }

    fn resolution<'py>(
        &self,
        chat: &Obj<'py>,
        body: &Obj<'py>,
        invalid: &Obj<'py>,
    ) -> PyResult<(Obj<'py>, String, Dict<'py>)> {
        let missing = self.no_chat.bind(chat.py());
        self.identifier(chat, missing)?;
        let id = self.identifier(&body.getattr("message_id")?, missing)?;
        let Some(payload) = owui_resolve_body(body)? else {
            return self.reject(422, invalid);
        };
        let path = format!("/api/v1/chats/{chat}/messages/{id}/resolve");
        Ok((id, path, payload))
    }

    fn delete_path<'py>(&self, file: &Obj<'py>, draft: Option<Pair<'py>>) -> PyResult<String> {
        // "all" names the remote bulk deletion route, never an individual draft.
        let missing = self.no_file.bind(file.py());
        if !owui_id_valid(file, true, true) {
            return self.reject(404, missing);
        }
        if let Some((db, aid)) = draft {
            if !owui_has_draft(&db, &aid, file)?.is_truthy()? {
                return self.reject(404, missing);
            }
        }
        Ok(format!("/api/v1/files/{file}"))
    }

    #[pyo3(signature=(acc, response, missing=None))]
    fn status<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        missing: Option<&Obj<'py>>,
    ) -> PyResult<()> {
        let py = acc.py();
        let code = response.getattr("status_code")?.extract::<u16>()?;
        let words = (
            self.busy.bind(py).clone(),
            self.offline.bind(py).clone(),
            self.refused.bind(py).clone(),
        );
        let Some((status, detail)) =
            owui_response_status(code, missing.unwrap_or(&py.None().into_bound(py)), words)
        else {
            return Ok(());
        };
        let message = match status {
            503 => Some("owui %s: Open WebUI ответил кодом %d"),
            422 => Some("owui %d: Open WebUI отклонил запрос (код %d)"),
            _ => None,
        };
        if let Some(message) = message {
            self.log
                .bind(py)
                .call_method1("info", (message, acc.getattr("id")?, code))?;
        }
        self.reject(status, &detail)
    }

    fn ok<'py>(&self, acc: &Obj<'py>, response: &Obj<'py>, kind: &Obj<'py>) -> PyResult<Obj<'py>> {
        self.checked(acc, response, kind, None)
    }

    fn base(
        &self,
        text: &Obj<'_>,
        httpx: &Obj<'_>,
        ports: &Obj<'_>,
        invalid: &Obj<'_>,
    ) -> PyResult<String> {
        let py = text.py();
        let parsed = httpx
            .call_method1("URL", (text.call_method0("strip")?,))
            .and_then(|url| owui_base(&url, ports));
        match parsed {
            Ok(Some(base)) => Ok(base),
            Ok(None) => self.reject(422, invalid),
            Err(e)
                if e.is_instance(py, &httpx.getattr("InvalidURL")?)
                    || e.is_instance_of::<PyUnicodeError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py) =>
            {
                self.reject(422, invalid)
            }
            Err(e) => Err(e),
        }
    }

    fn allow(
        &self,
        base: &Obj<'_>,
        upstream: &Obj<'_>,
        url: &Obj<'_>,
        https: &Obj<'_>,
    ) -> PyResult<()> {
        match owui_listing_issue(base, upstream, url)? {
            None => Ok(()),
            Some(entry) if entry.is_empty() => self.reject(422, https),
            Some(entry) => {
                let message = format!(
                    "адреса нет в списке разрешённых — попросите администратора добавить {entry}"
                );
                let issue = obj!(base.py(), "code"=>"unlisted", "message"=>message);
                self.reject(422, issue.as_any())
            }
        }
    }

    fn certificate<'py>(
        &self,
        acc: &Obj<'py>,
        der: &Obj<'py>,
        pins: Pair<'py>,
        read: Pair<'py>,
        words: Pair<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = acc.py();
        let (pem, info) = owui_verify_certificate(der, &pins.0, &pins.1, &read.0, &read.1)?;
        if let Some(pem) = pem {
            return Ok(pem);
        }
        if let Some(info) = info {
            let detail = obj!(py, "code"=>"certificate", "message"=>words.0);
            detail.call_method1("update", (info,))?;
            return self.reject(409, &detail);
        }
        self.log.bind(py).call_method1(
            "info",
            (
                "owui %s: закреплённый сертификат не прошёл проверку",
                acc.getattr("id")?,
            ),
        )?;
        self.reject(502, &words.1)
    }

    fn version<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        read: &Obj<'py>,
        minimum: (u64, u64),
    ) -> PyResult<Obj<'py>> {
        self.status(acc, response, None)?;
        let (supported, shown) = owui_server(
            response.getattr("status_code")?.extract()?,
            read.call1((response,))?.cast()?,
            minimum,
        )?;
        if supported {
            return Ok(shown);
        }
        let message = format!(
            "Open WebUI {shown} не поддерживается: нужна версия 0.13 или новее с постоянными сессиями"
        );
        self.reject(
            422,
            obj!(acc.py(),"code"=>"unsupported","message"=>message).as_any(),
        )
    }

    fn signin<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        refused: &Obj<'py>,
        read: &Obj<'py>,
        errors: Triple<'py>,
    ) -> PyResult<Dict<'py>> {
        match owui_login_result(acc, response, refused, read)? {
            ("login", _) => self.reject(422, &errors.0),
            ("pending", _) => self.reject(422, &errors.1),
            ("mfa", _) => self.reject(422, &errors.2),
            ("ok", Some(body)) => Ok(body),
            _ => self.malformed(acc),
        }
    }

    fn session<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        read: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        self.status(acc, response, None)?;
        let body = read.call1((response,))?.cast_into::<PyDict>()?;
        if !owui_session_valid(response.getattr("status_code")?.extract()?, &body, true) {
            return self.malformed(acc);
        }
        Ok(body)
    }

    fn chats<'py>(&self, acc: &Obj<'py>, response: &Obj<'py>) -> PyResult<Vec<Dict<'py>>> {
        self.listing(acc, response, false)
    }

    fn folders<'py>(&self, acc: &Obj<'py>, response: &Obj<'py>) -> PyResult<Vec<Dict<'py>>> {
        self.listing(acc, response, true)
    }

    pub(crate) fn models<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        language: Option<&str>,
    ) -> PyResult<Catalog<'py>> {
        let py = acc.py();
        let body = self.ok(acc, response, py.get_type::<PyDict>().as_any())?;
        let Some(rows) = body
            .cast::<PyDict>()?
            .get_item("data")?
            .and_then(|v| v.cast_into::<PyList>().ok())
        else {
            self.log.bind(py).call_method1(
                "warning",
                ("owui %d: список моделей не той формы", acc.getattr("id")?),
            )?;
            return self.malformed(acc);
        };
        self.view(acc, owui_catalog(&rows, language))
    }

    fn chat<'py>(&self, acc: &Obj<'py>, response: &Obj<'py>) -> PyResult<Dict<'py>> {
        let py = acc.py();
        self.readable(response, &self.no_chat)?;
        let body = self.ok(acc, response, py.get_type::<PyDict>().as_any())?;
        self.view(acc, branch(py, &body))
    }

    pub(crate) fn latest_path(
        &self,
        acc: &Obj<'_>,
        response: &Obj<'_>,
    ) -> PyResult<Option<String>> {
        let rows = self.chats(acc, response)?;
        let Some(first) = rows.first() else {
            return Ok(None);
        };
        let chat = first.as_any().get_item("id")?;
        if !owui_id_valid(&chat, true, false) {
            return self.reject(404, self.no_chat.bind(acc.py()));
        }
        Ok(Some(format!("/api/v1/chats/{chat}")))
    }

    pub(crate) fn latest_model<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        known: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let models = self.chat(acc, response)?.as_any().get_item("models")?;
        if !models.is_truthy()? {
            return Ok(None);
        }
        let first = models.get_item(0)?;
        Ok(known.contains(&first)?.then_some(first))
    }

    pub(crate) fn suggestions<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        lang: &str,
    ) -> PyResult<Vec<Dict<'py>>> {
        let py = acc.py();
        let config = self.ok(acc, response, py.get_type::<PyDict>().as_any())?;
        let raw = config.call_method1("get", ("default_prompt_suggestions",))?;
        let translations = config
            .cast::<PyDict>()?
            .get_item("default_prompt_suggestions_i18n")?;
        Ok(prompt_suggestions(py, &raw, lang, translations)?.unwrap_or_default())
    }

    fn activity<'py>(
        &self,
        view: &Dict<'py>,
        tasks: &Obj<'py>,
        read: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let active = if tasks.getattr("status_code")?.eq(200)? {
            let ids = read.call1((tasks,))?.call_method1("get", ("task_ids",))?;
            ids.is_instance_of::<PyList>() && ids.is_truthy()?
        } else {
            false
        };
        let result = view.copy()?;
        result.set_item("active", active)?;
        Ok(result)
    }

    fn title<'py>(&self, text: &Obj<'py>, empty: &Obj<'py>) -> PyResult<Dict<'py>> {
        let title = text.call_method0("strip")?;
        if !title.is_truthy()? {
            return self.reject(422, empty);
        }
        Ok(obj!(text.py(),"chat"=>obj!(text.py(),"title"=>title)))
    }

    // GET /pinned возвращает bool|null, а POST /pin возвращает объект.
    // Пропускаем переключение, если в момент чтения запрос уже выполнен.
    pub(crate) fn pinned<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        desired: Option<bool>,
    ) -> PyResult<Option<Dict<'py>>> {
        let py = acc.py();
        let pinned = if let Some(desired) = desired {
            let types =
                (py.get_type::<PyBool>(), py.None().into_bound(py).get_type()).into_pyobject(py)?;
            let value = self.checked(acc, response, &types, Some(self.no_chat.bind(py)))?;
            if value.is_truthy()? != desired {
                return Ok(None);
            }
            desired
        } else {
            let value = self
                .object(acc, response, &self.no_chat)?
                .call_method1("get", ("pinned",))?;
            value.is_instance_of::<PyBool>() && value.is_truthy()?
        };
        Ok(Some(obj!(py,"pinned"=>pinned)))
    }

    fn deleted_chat<'py>(
        &self,
        db: &Obj<'py>,
        acc: &Obj<'py>,
        chat: &Obj<'py>,
        response: &Obj<'py>,
        forget: &Obj<'py>,
        kind: &Obj<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        if !self
            .checked(
                acc,
                response,
                py.get_type::<PyBool>().as_any(),
                Some(self.no_chat.bind(py)),
            )?
            .is_truthy()?
        {
            return self.reject(422, self.refused.bind(py));
        }
        let aid = acc.getattr("id")?;
        forget.call1((&aid, chat))?;
        let key = PyString::new(py, &format!("{aid}:{chat}"));
        owui_forget_share(db, &acc.getattr("user_id")?, kind, &key)
    }

    fn deleted_file(&self, acc: &Obj<'_>, response: &Obj<'_>) -> PyResult<()> {
        if response.getattr("status_code")?.eq(404)? {
            return Ok(());
        }
        self.status(acc, response, Some(self.no_file.bind(acc.py())))?;
        if !response.getattr("is_success")?.is_truthy()? {
            return self.malformed(acc);
        }
        Ok(())
    }

    fn renamed<'py>(&self, acc: &Obj<'py>, response: &Obj<'py>) -> PyResult<Dict<'py>> {
        let body = self.object(acc, response, &self.no_chat)?;
        self.view(acc, chat_item(acc.py(), &body))
    }

    fn file<'py>(&self, acc: &Obj<'py>, response: &Obj<'py>) -> PyResult<(Obj<'py>, Dict<'py>)> {
        let py = acc.py();
        self.readable(response, &self.no_file)?;
        self.status(acc, response, None)?;
        let status = response.getattr("status_code")?;
        if !status.eq(200)? {
            self.log.bind(py).call_method1(
                "warning",
                ("owui %d: файл — код %d", acc.getattr("id")?, status),
            )?;
            return self.malformed(acc);
        }
        let mime = response
            .getattr("headers")?
            .call_method1("get", ("content-type", "application/octet-stream"))?;
        let headers = owui_file_headers(py, mime.extract()?)?;
        Ok((mime, headers))
    }

    fn attachment<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        id: &str,
    ) -> PyResult<Dict<'py>> {
        owui_attachment(&self.object(acc, response, &self.no_file)?, id)
    }

    fn previous_files<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        parent: String,
    ) -> PyResult<Vec<Dict<'py>>> {
        let body = self.object(acc, response, &self.no_chat)?;
        self.view(acc, chat_files(&body, Some(parent)))
    }

    fn answers<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        message: &str,
        call: &str,
        submitted: &Dict<'py>,
        invalid: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let body = self.object(acc, response, &self.no_chat)?;
        let questions = self.view(acc, call_questions(acc.py(), &body, message, call))?;
        match owui_answers(&questions, &owui_submitted(submitted)?)? {
            Some(answers) => Ok(answers),
            None => self.reject(422, invalid),
        }
    }

    fn upload<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        too_large: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        if response.getattr("status_code")?.eq(413)? {
            return self.reject(413, too_large);
        }
        let body = self.object(acc, response, &self.no_file)?;
        if let Some(file) = body
            .get_item("id")?
            .filter(|id| owui_id_valid(id, true, true))
        {
            return Ok(file);
        }
        self.log.bind(acc.py()).call_method1(
            "warning",
            ("owui %d: ответ загрузки без id", acc.getattr("id")?),
        )?;
        self.malformed(acc)
    }

    fn sent<'py>(
        &self,
        acc: &Obj<'py>,
        response: &Obj<'py>,
        chat: &Obj<'py>,
        answer: &Obj<'py>,
        links: &Obj<'py>,
        count: usize,
    ) -> PyResult<(Obj<'py>, Obj<'py>, bool)> {
        let aid = acc.getattr("id")?;
        let log = self.log.bind(acc.py());
        let body = self.object(acc, response, &self.no_chat)?;
        let (queued, found) = owui_delivery_state(&body, chat, &aid, answer, links)?;
        if queued {
            log.call_method1("info", ("owui %d: сообщение в очереди", aid))?;
            return Ok((chat.clone(), answer.clone(), true));
        }
        let Some(found) = found else {
            log.call_method1("warning", ("owui %d: ответ отправки без чата", aid))?;
            return self.malformed(acc);
        };
        // Событие завершения могло прийти раньше ответа на POST.
        links.call_method1("rekey", (&aid, answer, &found))?;
        log.call_method1(
            "info",
            ("owui %d: сообщение отправлено, вложений %d", aid, count),
        )?;
        Ok((found, answer.clone(), false))
    }

    fn stopped(&self, acc: &Obj<'_>, response: &Obj<'_>) -> PyResult<()> {
        self.status(acc, response, Some(self.no_chat.bind(acc.py())))?;
        let log = self.log.bind(acc.py());
        let status = response.getattr("status_code")?;
        if !status.eq(200)? {
            log.call_method1(
                "warning",
                ("owui %d: остановка — код %d", acc.getattr("id")?, status),
            )?;
            return self.malformed(acc);
        }
        log.call_method1("info", ("owui %d: ответ остановлен", acc.getattr("id")?))?;
        Ok(())
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<OwuiResponses>()
}
