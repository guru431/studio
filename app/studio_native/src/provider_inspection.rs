//! Порядок проверок подключения. Адреса провайдера не запрашиваются для маршрута через Cleaner.
use crate::diagnostics::probe_model_ids;
use crate::probes::{probe_request, retry_probe};
use crate::provider_checks::{
    ModelRules, provider_check_report, provider_layers, provider_listing,
};
use crate::provider_validation::{provider_probe_gate, provider_record_probe};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::VecDeque;

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

#[derive(Clone, Copy, PartialEq)]
enum Check {
    Models,
    CleanerModels,
    Layers,
    Slots,
    Keyless,
    Extra,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct ProviderInspection {
    checks: VecDeque<(Check, String)>,
    routes: Py<PyList>,
    entries: Option<Py<PyList>>,
    slots: Option<Py<PyList>>,
    rules: ModelRules,
}

#[pymethods]
impl ProviderInspection {
    #[new]
    pub(super) fn new(conn: &Obj<'_>, urls: &Obj<'_>, rules: ModelRules) -> PyResult<Self> {
        let mut checks = VecDeque::new();
        if conn.getattr("routed")?.is_truthy()? {
            checks.push_back((Check::CleanerModels, "/models".into()));
            checks.push_back((Check::Layers, "/cleaner/check".into()));
        } else {
            let paths = urls.call1((conn,))?;
            checks.push_back((Check::Models, paths.get_item(0)?.extract()?));
            if conn.getattr("kind")?.eq("srvllm")? {
                checks.push_back((Check::Slots, paths.get_item(1)?.extract()?));
            } else {
                for url in paths.try_iter()?.skip(1) {
                    checks.push_back((Check::Extra, url?.extract()?));
                }
            }
        }
        Ok(Self {
            checks,
            routes: PyList::empty(conn.py()).unbind(),
            entries: None,
            slots: None,
            rules,
        })
    }
    pub(super) fn target(&self) -> Option<(&'static str, &str)> {
        self.checks.front().map(|(check, path)| {
            let channel = match check {
                Check::CleanerModels | Check::Layers => "cleaner",
                Check::Keyless => "keyless",
                _ => "server",
            };
            (channel, path.as_str())
        })
    }

    pub(super) fn accept<'py>(
        &mut self,
        row: &Obj<'py>,
        response: &Obj<'py>,
        unverified: &Dict<'py>,
        words: &Obj<'py>,
        limit: isize,
    ) -> PyResult<()> {
        let py = row.py();
        let routes = self.routes.bind(py);
        let (kind, path) = self
            .checks
            .pop_front()
            .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("check completed"))?;
        if kind == Check::Keyless {
            if !response.is_none() && response.getattr("status_code")?.eq(200)? {
                routes.get_item(0)?.set_item("key", unverified.copy()?)?;
            }
            return Ok(());
        }
        let row = row.cast::<PyDict>()?;
        match kind {
            Check::Models | Check::CleanerModels => {
                self.entries =
                    provider_listing(row, response, self.rules.clone())?.map(Bound::unbind);
                if kind == Check::Models
                    && self.entries.is_some()
                    && !matches!(self.checks.front(), Some((Check::Slots, _)))
                {
                    self.checks.push_front((Check::Keyless, path));
                }
            }
            Check::Slots => {
                let slots = provider_listing(row, response, self.rules.clone())?;
                self.slots = probe_model_ids(slots.as_ref())?.map(Bound::unbind);
            }
            Check::Layers => provider_layers(row, response, words, limit)?,
            _ => {}
        }
        routes.append(row)
    }

    pub(super) fn report<'py>(
        &self,
        conn: &Obj<'py>,
        snap: &Obj<'py>,
        hooks: Triple<'py>,
    ) -> PyResult<(Obj<'py>, Obj<'py>)> {
        let py = conn.py();
        let none = py.None().into_bound(py);
        let entries = self.entries.as_ref().map(|list| list.bind(py));
        let slots = self
            .slots
            .as_ref()
            .map(|list| list.bind(py).as_any())
            .unwrap_or(&none);
        provider_check_report(
            conn,
            snap,
            self.routes.bind(py),
            entries,
            slots,
            self.rules.3,
            hooks,
        )
    }
}

type ProbeRequest<'py> = (Obj<'py>, Dict<'py>, Dict<'py>, f64);
#[pyfunction]
pub(super) fn provider_start_test<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    connections: &Obj<'py>,
    check: Triple<'py>,
    input: Triple<'py>,
    limits: (String, usize),
) -> PyResult<Option<ProbeRequest<'py>>> {
    let (local, forced, allowed) = check;
    if !provider_probe_gate(
        conn,
        model,
        &connections.getattr("dropped")?,
        &local,
        &forced,
        &allowed,
    )? {
        return Ok(None);
    }
    let snap = connections.call_method1("snapshot", (conn,))?;
    let (request, id, now) = input;
    let params = request.call1((conn, model))?;
    let api = id.call1((conn, "chat", model))?;
    let (params, body) = probe_request(params.cast()?, &api, &limits.0, limits.1)?;
    Ok(Some((snap, params, body, now.call0()?.extract()?)))
}

#[pyfunction]
pub(super) fn provider_retry_test<'py>(
    response: &Obj<'py>,
    body: &Dict<'py>,
    tokens: usize,
    decode: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if response.getattr("status_code")?.ne(400)? {
        return Ok(None);
    }
    retry_probe(
        &decode.call1((response,))?.call_method1("get", ("error",))?,
        body,
        tokens,
    )
}

#[pyfunction]
pub(super) fn provider_finish_test<'py>(
    conn: &Obj<'py>,
    snap: &Obj<'py>,
    model: &Obj<'py>,
    result: &Dict<'py>,
    hooks: Triple<'py>,
    log: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (now, report, save) = hooks;
    let stored = provider_record_probe(conn, snap, model, result, &now, &report, &save)?;
    if stored.is_some() {
        let outcome = if result.as_any().get_item("ok")?.is_truthy()? {
            "ok"
        } else {
            "отказ"
        };
        log.call_method1(
            "info",
            (
                "пользователь %d: подключение %d — пробный ответ %s",
                conn.getattr("user_id")?,
                conn.getattr("id")?,
                outcome,
            ),
        )?;
    }
    Ok(stored)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ProviderInspection>()?;
    m.add_function(wrap_pyfunction!(provider_start_test, m)?)?;
    m.add_function(wrap_pyfunction!(provider_retry_test, m)?)?;
    m.add_function(wrap_pyfunction!(provider_finish_test, m)?)?;
    Ok(())
}
