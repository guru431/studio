//! Форматы сообщений и ответов локальных помощников. Сеть и процессы остаются у адаптеров.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySlice, PyString};

type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

macro_rules! expose {
    ($module:expr, $($name:ident),+ $(,)?)=>{{
        $($module.add_function(wrap_pyfunction!($name, $module)?)?;)+
        Ok(())
    }};
}

mod acp;
mod binaries;
mod cards;
mod catalogue;
mod codex;
mod family;
mod opencode;
mod pi;
mod progress;
mod rpc;
mod runs;
mod streams;
mod studio;
mod threads;
mod usage;

// Преобразуем в Rust только служебные метки. Имена файлов и содержимое могут
// содержать одиночные суррогаты, которые нельзя представить строкой UTF-8.
trait Fields<'py> {
    fn field(&self, key: &str) -> PyResult<Obj<'py>>;
    fn get_or(&self, key: &str, fallback: impl IntoPyObject<'py>) -> PyResult<Obj<'py>>;
    fn object(&self, key: &str) -> PyResult<Dict<'py>>;
    fn array(&self, key: &str) -> PyResult<List<'py>>;
    fn tag(&self, key: &str) -> PyResult<String>;
}

impl<'py> Fields<'py> for Dict<'py> {
    fn get_or(&self, key: &str, fallback: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
        self.call_method1("get", (key, fallback))
    }
    fn field(&self, key: &str) -> PyResult<Obj<'py>> {
        crate::values::field(self, key)
    }
    fn object(&self, key: &str) -> PyResult<Dict<'py>> {
        Ok(self
            .field(key)?
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(self.py())))
    }
    fn array(&self, key: &str) -> PyResult<List<'py>> {
        Ok(self
            .field(key)?
            .cast_into::<PyList>()
            .unwrap_or_else(|_| PyList::empty(self.py())))
    }
    fn tag(&self, key: &str) -> PyResult<String> {
        Ok(self.field(key)?.extract::<String>().unwrap_or_default())
    }
}

fn prefix<'py>(value: &Obj<'py>, limit: isize) -> PyResult<Obj<'py>> {
    value.get_item(PySlice::new(value.py(), 0, limit, 1))
}

fn default_text<'py>(value: &Obj<'py>, fallback: &str) -> PyResult<Obj<'py>> {
    Ok(if value.is_truthy()? {
        value.str()?.into_any()
    } else {
        PyString::new(value.py(), fallback).into_any()
    })
}

fn first<'py>(
    choices: impl IntoIterator<Item = Obj<'py>>,
    fallback: Obj<'py>,
) -> PyResult<Obj<'py>> {
    for candidate in choices {
        if candidate.is_truthy()? {
            return Ok(candidate);
        }
    }
    Ok(fallback)
}

fn json_text<'py>(value: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = value.py();
    py.import("json")?
        .call_method("dumps", (value,), Some(&row!(py,"ensure_ascii"=>false)))
}

// Общие для истории и потока лимиты, вложения и порядок текста в UTF-16.
struct Messages<'py> {
    events: Bound<'py, PyModule>,
    diffs: Bound<'py, PyModule>,
    timeline: Bound<'py, PyModule>,
    images: Bound<'py, PyModule>,
}

impl<'py> Messages<'py> {
    fn new(py: Python<'py>) -> PyResult<Self> {
        Ok(Self {
            events: crate::values::agent_module(py, "events")?,
            diffs: crate::values::agent_module(py, "diffs")?,
            timeline: crate::values::agent_module(py, "timeline")?,
            images: crate::values::agent_module(py, "history_images")?,
        })
    }
    fn clip(&self, value: &Obj<'py>) -> PyResult<Obj<'py>> {
        self.events.call_method1("clip", (value,))
    }
    fn compact(&self, rows: &List<'py>) -> PyResult<()> {
        for (index, row) in rows.iter().enumerate() {
            rows.set_item(index, self.timeline.call_method1("compact", (row,))?)?;
        }
        Ok(())
    }
}

const SANDBOX: [(&str, &str); 3] = [
    ("read-only", "readOnly"),
    ("workspace-write", "workspaceWrite"),
    ("danger-full-access", "dangerFullAccess"),
];

#[pyfunction]
fn codex_policy<'py>(value: &Obj<'py>, turn: bool) -> PyResult<Dict<'py>> {
    let py = value.py();
    if value.is_none() {
        return Ok(PyDict::new(py));
    }
    let params = row!(py,"approvalPolicy"=>"on-request");
    if turn {
        let name = value.extract::<String>()?;
        let (_, kind) = SANDBOX
            .iter()
            .find(|(key, _)| *key == name)
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(name))?;
        let policy = row!(py,"type"=>kind);
        if *kind == "workspaceWrite" {
            policy.set_item("networkAccess", false)?;
        }
        params.set_item("sandboxPolicy", policy)?;
    } else {
        params.set_item("sandbox", value)?;
    }
    if value.eq("danger-full-access")? {
        params.set_item("approvalsReviewer", "auto_review")?;
    }
    Ok(params)
}

#[pyfunction]
fn codex_value(policy: &Obj<'_>) -> PyResult<Option<&'static str>> {
    let Ok(data) = policy.cast::<PyDict>() else {
        return Ok(None);
    };
    let kind = data.tag("type")?;
    Ok(SANDBOX
        .into_iter()
        .find(|(_, key)| *key == kind)
        .map(|(value, _)| value))
}

pub(crate) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    progress::register(module)?;
    codex::register(module)?;
    acp::register(module)?;
    opencode::register(module)?;
    pi::register(module)?;
    cards::register(module)?;
    catalogue::register(module)?;
    streams::register(module)?;
    family::register(module)?;
    rpc::register(module)?;
    studio::register(module)?;
    threads::register(module)?;
    runs::register(module)?;
    binaries::register(module)?;
    usage::register(module)?;
    expose!(module, codex_policy, codex_value)
}
