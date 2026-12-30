//! Выдача ответов OIDC. На неизвестный callback никогда не перенаправляем.
use super::{Dict, Four, Obj, Triple, cleaner_jwks, cleaner_login_request, cleaner_user_subject};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Handle = Py<PyAny>;

#[pyclass(module = "studio_native._core", frozen)]
struct CleanerIssuer {
    headers: Handle,
    cookie: Handle,
    error: Handle,
    json: Handle,
    redirect: Handle,
    html: Handle,
}

impl CleanerIssuer {
    fn missing<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        self.error.bind(py).call1(("not_configured", 404))
    }

    fn response<'py>(&self, value: &Obj<'py>, factory: &Handle) -> PyResult<Obj<'py>> {
        let py = value.py();
        let fields = obj!(py, "headers" => self.headers.bind(py));
        factory.bind(py).call((value,), Some(&fields))
    }

    fn redirect_to<'py>(&self, target: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = target.py();
        let options = obj!(py, "status_code" => 303, "headers" => self.headers.bind(py));
        self.redirect.bind(py).call((target,), Some(&options))
    }
}

#[pymethods]
impl CleanerIssuer {
    #[new]
    fn new(
        headers: Handle,
        cookie: Handle,
        error: Handle,
        json: Handle,
        redirect: Handle,
        html: Handle,
    ) -> Self {
        Self {
            headers,
            cookie,
            error,
            json,
            redirect,
            html,
        }
    }

    fn discovery<'py>(&self, cfg: &Obj<'py>, metadata: &Obj<'py>) -> PyResult<Obj<'py>> {
        if cfg.is_none() {
            return self.missing(cfg.py());
        }
        self.response(&metadata.call1((cfg.getattr("issuer")?,))?, &self.json)
    }

    fn jwks<'py>(&self, cfg: &Obj<'py>, kid: &Obj<'py>) -> PyResult<Obj<'py>> {
        if cfg.is_none() {
            return self.missing(cfg.py());
        }
        let numbers = cfg
            .getattr("signing_key")?
            .call_method0("public_key")?
            .call_method0("public_numbers")?;
        let keys = cleaner_jwks(&numbers, &kid.call1((cfg,))?)?;
        self.response(&keys, &self.json)
    }

    fn authorize<'py>(
        &self,
        cfg: &Obj<'py>,
        request: &Obj<'py>,
        client: &str,
        resumed: bool,
        handlers: Four<'py>,
    ) -> PyResult<Obj<'py>> {
        let (flow_type, pending, finish, authorize) = handlers;
        let py = request.py();
        let error = self.error.bind(py);
        if resumed {
            let flow = pending.call1((request,))?;
            if cfg.is_none() || flow.is_none() {
                return error.call1(("invalid_request",));
            }
            return authorize.call((cfg, request, flow), Some(&obj!(py, "resumed" => true)));
        }
        if cfg.is_none() {
            return self.missing(py);
        }
        let (state, issue, flow, silent) = cleaner_login_request(request, cfg, client, &flow_type)?;
        let Some(state) = state else {
            return error.call1((issue,));
        };
        if let Some(issue) = issue {
            return finish.call((cfg, state), Some(&obj!(py, "error" => issue)));
        }
        authorize.call((cfg, request, flow), Some(&obj!(py, "silent" => silent)))
    }

    fn continuation<'py>(&self, target: &Obj<'py>, cookie: &Dict<'py>) -> PyResult<Obj<'py>> {
        let response = self.redirect_to(target)?;
        response.call_method("set_cookie", (), Some(cookie))?;
        Ok(response)
    }

    fn callback<'py>(&self, target: &Obj<'py>, resumed: bool) -> PyResult<Obj<'py>> {
        // A form-action policy can restrict the entire redirect chain from login.
        let response = if resumed {
            self.response(target, &self.html)?
        } else {
            self.redirect_to(target)?
        };
        let py = target.py();
        let options =
            obj!(py, "path" => "/", "secure" => true, "httponly" => true, "samesite" => "lax");
        response.call_method("delete_cookie", (self.cookie.bind(py),), Some(&options))?;
        Ok(response)
    }

    fn userinfo<'py>(
        &self,
        db: &Obj<'py>,
        cfg: &Obj<'py>,
        headers: &Obj<'py>,
        now: &Obj<'py>,
        hooks: Triple<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = cfg.py();
        if cfg.is_none() {
            return self.missing(py);
        }
        if let Some(subject) = cleaner_user_subject(db, cfg, headers, now, hooks)? {
            return self.response(&subject, &self.json);
        }
        let challenge = obj!(py, "WWW-Authenticate" => "Bearer error=\"invalid_token\"");
        self.error
            .bind(py)
            .call(("invalid_token", 401), Some(&challenge))
    }

    fn result<'py>(&self, issue: Option<&str>, data: &Obj<'py>) -> PyResult<Obj<'py>> {
        if let Some(issue) = issue {
            let status = if issue == "invalid_token" { 401 } else { 400 };
            return self.error.bind(data.py()).call1((issue, status));
        }
        self.response(data, &self.json)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CleanerIssuer>()
}
