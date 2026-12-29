//! Параметры удалённых команд и проверка ответов рабочего места.
use crate::{
    agent_commands::{agent_install_state, agent_summary_options, agent_usage_view},
    agent_files::desktop_open,
    agent_json::default_json,
    desktop_view::{desktop_clipboard, desktop_frame, desktop_status},
    device_catalog::hex_id,
    device_requests::{device_desktop_request, device_software_request, device_usage_request},
    folder::git_comparison,
    sqlite::Obj,
    workspace_previews::denied,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyclass(frozen)]
struct WorkspaceRemote {
    refuse: Py<PyAny>,
    odd: String,
}

impl WorkspaceRemote {
    fn map<T>(
        &self,
        py: Python<'_>,
        value: PyResult<T>,
        status: u16,
        code: &str,
        message: &str,
    ) -> PyResult<T> {
        match value {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                Err(denied(self.refuse.bind(py), status, code, message))
            }
            value => value,
        }
    }

    fn desktop<T>(&self, py: Python<'_>, value: PyResult<T>) -> PyResult<T> {
        self.map(
            py,
            value,
            502,
            "bridge",
            "Агент прислал неверные данные рабочего стола",
        )
    }
}

#[pymethods]
impl WorkspaceRemote {
    #[new]
    fn new(refuse: Py<PyAny>, odd: String) -> Self {
        Self { refuse, odd }
    }

    fn open<'py>(
        &self,
        request: &Obj<'py>,
        row: &Obj<'py>,
        pin: &Obj<'py>,
    ) -> PyResult<(&'static str, Dict<'py>, Option<&'static str>)> {
        let py = request.py();
        let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
        if row.get_item("user_id")?.ne(uid)? {
            // Участник видит список своих проектов. PIN владельца в эту просьбу не попадает.
            return Ok(("projects", PyDict::new(py), None));
        }
        let event = if !pin.is_none() && row.get_item("has_pin")?.is_truthy()? {
            "pin_ok"
        } else {
            "open"
        };
        Ok(("open", obj!(py,"pin"=>pin), Some(event)))
    }

    fn summary<'py>(&self, link: &Obj<'py>, query: &Obj<'py>) -> PyResult<(Dict<'py>, bool)> {
        if !link.is_none()
            && !link
                .getattr("hello")?
                .call_method1("get", ("project_summary",))?
                .is_truthy()?
        {
            return Err(denied(
                self.refuse.bind(link.py()),
                409,
                "unsupported",
                "обновите мост на компьютере для сведений о проектах",
            ));
        }
        agent_summary_options(query)
    }

    fn mcp<'py>(
        &self,
        aid: i64,
        pid: &Obj<'py>,
        engine: &Obj<'py>,
        config: &Obj<'py>,
        features: &Obj<'py>,
        require: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        if features.contains(engine)? {
            require.call1((aid, engine, "mcp"))?;
        }
        let py = pid.py();
        let args = obj!(py, "project"=>pid,"engine"=>engine);
        if !config.is_none() {
            if default_json(config)?.len()? > 65536 {
                return Err(denied(
                    self.refuse.bind(py),
                    413,
                    "too_large",
                    "Настройки MCP больше 64 КиБ",
                ));
            }
            args.set_item("config", config)?;
        }
        Ok(args)
    }

    fn terminal(&self, aid: i64, links: &Dict<'_>, require: &Obj<'_>) -> PyResult<()> {
        require.call1((aid, "terminal"))?;
        if let Some(link) = links.get_item(aid)?.filter(|v| !v.is_none()) {
            if link
                .getattr("hello")?
                .call_method1("get", ("platform",))?
                .ne("linux")?
            {
                return Err(denied(
                    self.refuse.bind(links.py()),
                    409,
                    "unsupported",
                    "Терминал доступен для компьютера с Linux",
                ));
            }
        }
        Ok(())
    }

    fn terminal_links<'py>(&self, data: &Obj<'py>, clean: &Obj<'py>) -> PyResult<Obj<'py>> {
        self.map(
            data.py(),
            clean.call1((data,)),
            502,
            "invalid",
            "Проверьте адреса терминала в локальном меню моста",
        )
    }

    fn phone(
        &self,
        request: &Obj<'_>,
        aid: i64,
        op: &str,
        args: &Dict<'_>,
        checks: Pair<'_>,
    ) -> PyResult<()> {
        let refuse = self.refuse.bind(request.py());
        let data = args.as_any();
        match op {
            "android_apps" => {
                let cursor = data.get_item("cursor")?;
                let limit = data.get_item("limit")?;
                if cursor.lt(0)? || cursor.gt(100000)? || limit.lt(1)? || limit.gt(100)? {
                    return Err(denied(refuse, 422, "invalid", "Проверьте границы страницы"));
                }
            }
            "android_project_action" => {
                if data.get_item("action")?.eq("remove")? != args.contains("project")? {
                    return Err(denied(
                        refuse,
                        422,
                        "invalid",
                        "Проверьте действие с папкой",
                    ));
                }
            }
            "android_action_status" if !hex_id(&data.get_item("request_id")?, 32) => {
                return Err(denied(refuse, 422, "invalid", "Неверный номер действия"));
            }
            _ => {}
        }
        if checks
            .0
            .call1((request, aid))?
            .get_item("platform")?
            .ne("android")?
        {
            return Err(denied(
                refuse,
                409,
                "unsupported",
                "Требуется телефон с Android",
            ));
        }
        if op == "android_project_action" {
            checks.1.call1((aid, "android_projects"))?;
        }
        Ok(())
    }

    fn phone_status(&self, op: &str, data: &Dict<'_>) -> PyResult<u16> {
        let waiting = matches!(op, "android_app_action" | "android_project_action")
            && data
                .get_item("waiting")?
                .is_some_and(|v| v.is(PyBool::new(data.py(), true)));
        Ok(if waiting { 202 } else { 200 })
    }

    fn installation<'py>(&self, link: &Obj<'py>, data: &Dict<'py>) -> PyResult<Dict<'py>> {
        self.map(
            data.py(),
            agent_install_state(link, data),
            502,
            "invalid",
            &self.odd,
        )
    }

    fn software<'py>(
        &self,
        aid: i64,
        tool: &str,
        installation: &Obj<'py>,
        catalog: Pair<'py>,
        require: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = installation.py();
        require.call1((aid, "software_versions"))?;
        match device_software_request(aid, tool, installation, catalog, require) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => Err(denied(
                self.refuse.bind(py),
                422,
                "invalid",
                &e.value(py).to_string(),
            )),
            result => result,
        }
    }

    fn usage_request<'py>(
        &self,
        link: &Obj<'py>,
        aid: i64,
        engine: &str,
        model: &Obj<'py>,
        catalog: (Dict<'py>, Dict<'py>),
        require: &Obj<'py>,
    ) -> PyResult<(Dict<'py>, bool)> {
        let py = link.py();
        let extra = match device_usage_request(link, aid, engine, model, catalog, require) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                let args = e.value(py).getattr("args")?;
                return Err(PyErr::from_value(
                    self.refuse.bind(py).call1(args.cast::<PyTuple>()?)?,
                ));
            }
            result => result?,
        };
        let ignored = model.is_truthy()? && extra.is_empty();
        Ok((extra, ignored))
    }

    fn usage_view<'py>(
        &self,
        raw: &Obj<'py>,
        validate: &Obj<'py>,
        engine: &str,
        ignored: bool,
        links: &Dict<'py>,
    ) -> PyResult<Dict<'py>> {
        self.map(
            raw.py(),
            agent_usage_view(raw, validate, engine, ignored, links),
            502,
            "bridge",
            &self.odd,
        )
    }

    fn usage_reset<'py>(
        &self,
        raw: &Obj<'py>,
        validate: &Obj<'py>,
        invalid: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        match validate
            .call1((raw,))
            .and_then(|v| v.call_method0("model_dump"))
        {
            Err(e) if e.is_instance(raw.py(), invalid) => {
                Err(denied(self.refuse.bind(raw.py()), 502, "bridge", &self.odd))
            }
            result => result,
        }
    }

    fn git_view<'py>(
        &self,
        data: &Dict<'py>,
        owner: &Obj<'py>,
        uid: &Obj<'py>,
        link: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        if owner.eq(uid)?
            && !link.is_none()
            && link
                .getattr("hello")?
                .call_method1("get", ("git_compare",))?
                .is(PyBool::new(data.py(), true))
        {
            let out = data.copy()?;
            out.set_item("compare", true)?;
            return Ok(out);
        }
        Ok(data.clone())
    }

    fn git_path<'py>(
        &self,
        request: &Obj<'py>,
        agent: &Obj<'py>,
        target: (i64, Obj<'py>, Obj<'py>),
        checks: Triple<'py>,
        invalid: &str,
    ) -> PyResult<Obj<'py>> {
        let py = request.py();
        let refuse = self.refuse.bind(py);
        if agent
            .get_item("user_id")?
            .ne(request.getattr("state")?.getattr("user")?.getattr("id")?)?
        {
            let details = obj!(py,"computer"=>true);
            return Err(PyErr::from_value(refuse.call(
                (404, "not_found", "нет такого компьютера"),
                Some(&details),
            )?));
        }
        let (aid, pid, raw) = target;
        checks.0.call1((pid,))?;
        let path = checks.1.call1((raw,))?;
        if !path.is_truthy()? {
            return Err(denied(refuse, 422, "path", invalid));
        }
        checks.2.call1((aid, "git_compare"))?;
        Ok(path)
    }

    fn git_result<'py>(&self, data: &Dict<'py>, relay: &Obj<'py>) -> PyResult<Obj<'py>> {
        let result = git_comparison(data, 2 << 20).and_then(|v| relay.call1((v,)));
        self.map(data.py(), result, 502, "bridge", &self.odd)
    }

    fn desktop_request<'py>(
        &self,
        request: &Obj<'py>,
        aid: i64,
        op: &str,
        values: &Dict<'py>,
        checks: Pair<'py>,
    ) -> PyResult<String> {
        self.map(
            request.py(),
            device_desktop_request(request, aid, op, values, checks),
            409,
            "unsupported",
            "Недоступно на телефоне",
        )
    }

    fn desktop_status<'py>(&self, data: &Obj<'py>) -> PyResult<Dict<'py>> {
        self.desktop(data.py(), desktop_status(data))
    }

    fn desktop_open<'py>(&self, data: &Dict<'py>, agent: &Obj<'py>) -> PyResult<(Dict<'py>, u16)> {
        self.desktop(
            data.py(),
            desktop_open(data, agent.get_item("platform")?.eq("android")?),
        )
    }

    fn desktop_frame<'py>(
        &self,
        data: &Obj<'py>,
        agent: &Obj<'py>,
        body: &Obj<'py>,
        maximum: usize,
    ) -> PyResult<Dict<'py>> {
        let android = agent.get_item("platform")?.eq("android")?;
        self.desktop(
            data.py(),
            desktop_frame(
                data,
                maximum,
                body.getattr("max_edge")?.extract()?,
                body.getattr("monitor")?.extract()?,
                android,
            ),
        )
    }

    fn desktop_clipboard<'py>(&self, data: &Obj<'py>, maximum: usize) -> PyResult<Dict<'py>> {
        self.desktop(data.py(), desktop_clipboard(data, maximum))
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkspaceRemote>()
}
