//! Порядок и ограничения каталога MCP. Материал для проверки полномочий читается сервером при каждом запросе.
use crate::agent_json::json_decode;
use crate::async_task::{Task, Value as Handle};
use crate::discovery::{mcp_page, mcp_tool_valid};
use crate::text::trim;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

type Limits = (isize, isize, usize, usize);
type Page<'py> = (Option<&'static str>, Option<(List<'py>, bool)>);

#[pyclass(module = "studio_native._core")]
struct McpPages {
    kind: String,
    maximum: usize,
    limits: Limits,
    found: Py<PyList>,
    seen: Py<PySet>,
    cursor: Option<Py<PyAny>>,
}

#[pymethods]
impl McpPages {
    #[staticmethod]
    fn collect(
        py: Python<'_>,
        session: Handle,
        kind: String,
        maximum: usize,
        limits: Limits,
        refused: Handle,
    ) -> PyResult<Task> {
        let mut pages = Self::new(py, kind, maximum, limits)?;
        Ok(Task::new(move |io| async move {
            io.wait(|py| session.bind(py).call_method0("ensure"))
                .await?;
            loop {
                let response = io
                    .wait(|py| session.bind(py).call_method1("rpc", pages.request(py)?))
                    .await?;
                let ready = Python::attach(|py| {
                    pages
                        .receive(response.bind(py), refused.bind(py))?
                        .map(|page| page.into_py_any(py))
                        .transpose()
                })?;
                if let Some(out) = ready {
                    return Ok(out);
                }
            }
        }))
    }

    #[new]
    fn new(py: Python<'_>, kind: String, maximum: usize, limits: Limits) -> PyResult<Self> {
        Ok(Self {
            kind,
            maximum,
            limits,
            found: PyList::empty(py).unbind(),
            seen: PySet::empty(py)?.unbind(),
            cursor: None,
        })
    }

    fn request<'py>(&self, py: Python<'py>) -> PyResult<(String, Dict<'py>)> {
        let args = PyDict::new(py);
        if let Some(cursor) = &self.cursor {
            args.set_item("cursor", cursor)?;
        }
        Ok((format!("{}/list", self.kind), args))
    }

    fn receive<'py>(
        &mut self,
        result: &Value<'py>,
        refused: &Value<'py>,
    ) -> PyResult<Option<(List<'py>, bool)>> {
        let (error, ready) = self.accept(result)?;
        if let Some(error) = error {
            let what = match self.kind.as_str() {
                "resources" => "ресурсов",
                "prompts" => "подсказок",
                _ => "инструментов",
            };
            let issue = if error == "list" {
                "неверный список"
            } else {
                "неверную страницу"
            };
            return Err(PyErr::from_value(
                refused.call1((format!("MCP вернул {issue} {what}"),))?,
            ));
        }
        Ok(ready)
    }

    fn accept<'py>(&mut self, result: &Value<'py>) -> PyResult<Page<'py>> {
        let py = result.py();
        let found = self.found.bind(py);
        let seen = self.seen.bind(py);
        let room = self.maximum.saturating_sub(found.len());
        let (error, page, cursor, trimmed) = mcp_page(result, &self.kind, seen, room, self.limits)?;
        self.cursor = cursor.map(Bound::unbind);
        if error.is_some() {
            return Ok((error, None));
        }
        found.call_method1("extend", (page,))?;
        if let Some(next) = &self.cursor {
            seen.add(next)?;
            Ok((None, None))
        } else {
            Ok((None, Some((found.clone(), trimmed))))
        }
    }
}

type Gate<'py> = (String, Value<'py>);

#[pyfunction]
pub(crate) fn mcp_row_query<'py>(
    uid: &Value<'py>,
    sid: &Value<'py>,
    gate: Option<Gate<'py>>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(uid.py(), [sid, uid])?;
    let scope = if let Some((clause, bindings)) = gate {
        args.call_method1("extend", (bindings,))?;
        format!("(user_id IS ? OR user_id IS NULL){clause}")
    } else {
        "user_id IS ?".to_owned()
    };
    Ok((
        format!("SELECT * FROM mcp_servers WHERE id=? AND {scope}"),
        args,
    ))
}

#[pyfunction]
pub(crate) fn mcp_rows_query<'py>(
    uid: &Value<'py>,
    gate: Gate<'py>,
    enabled_only: bool,
    ids: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(uid.py(), [uid])?;
    let (clause, bindings) = gate;
    args.call_method1("extend", (bindings,))?;
    let enabled = if enabled_only { " AND enabled=1" } else { "" };
    let (cols, ending) = if ids.is_none() {
        ("*", " ORDER BY user_id IS NULL, id".to_owned())
    } else {
        args.call_method1("extend", (ids,))?;
        (
            "id",
            format!(" AND id IN ({})", vec!["?"; ids.len()?].join(",")),
        )
    };
    Ok((
        format!(
            "SELECT {cols} FROM mcp_servers WHERE (user_id IS ? OR user_id IS NULL){enabled}{clause}{ending}"
        ),
        args,
    ))
}

#[pyfunction]
pub(crate) fn mcp_present_ids<'py>(ids: &Value<'py>, rows: &Value<'py>) -> PyResult<List<'py>> {
    let found = PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        found.add(row?.get_item(0)?)?;
    }
    let out = PyList::empty(rows.py());
    for id in ids.try_iter()? {
        let id = id?;
        if found.contains(&id)? {
            out.append(id)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_reached_query<'py>(reached: &Value<'py>) -> PyResult<Option<Query<'py>>> {
    if !reached.is_truthy()? {
        return Ok(None);
    }
    let marks = vec!["?"; reached.len()?].join(",");
    let args = PyList::empty(reached.py());
    args.call_method1("extend", (reached,))?;
    Ok(Some((
        format!("SELECT 1 FROM mcp_servers WHERE protected = 1 AND id IN ({marks}) LIMIT 1"),
        args,
    )))
}

#[pyfunction]
pub(super) fn mcp_enabled_sources<'py>(
    servers: &Value<'py>,
    ids: &Value<'py>,
    allowed: &Value<'py>,
    chat: &Value<'py>,
) -> PyResult<List<'py>> {
    let enabled = PyDict::new(servers.py());
    let out = PyList::empty(servers.py());
    for server in servers.try_iter()? {
        let server = server?;
        enabled.set_item(server.get_item("id")?, server)?;
    }
    for id in ids.try_iter()? {
        if let Some(item) = enabled.get_item(id?)? {
            if allowed.is_none() || allowed.call1((&item, chat))?.is_truthy()? {
                out.append(item)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_session_current(session: &Value<'_>, item: &Value<'_>) -> PyResult<bool> {
    Ok(
        (item.get_item("enabled")?.is_truthy()? || session.getattr("disabled_ok")?.is_truthy()?)
            && item.get_item("url")?.eq(session.getattr("url")?)?
            && item.get_item("secret_enc")?.eq(session.getattr("stamp")?)?,
    )
}

#[pyfunction]
pub(super) fn mcp_session_result<'py>(
    session: &Value<'py>,
    result: &Dict<'py>,
) -> PyResult<Option<Value<'py>>> {
    let error = result.get_item("error")?;
    session.setattr("error", &error)?;
    if error.is_some() {
        return Ok(None);
    }
    Ok(result
        .get_item("result")?
        .filter(|r| r.is_instance_of::<PyDict>()))
}

#[pyfunction]
pub(super) fn mcp_check_tools<'py>(tools: &Value<'py>) -> PyResult<Dict<'py>> {
    let names = PyList::empty(tools.py());
    for tool in tools.try_iter()? {
        if let Ok(t) = tool?.cast::<PyDict>() {
            names.append(t.call_method1("get", ("name", ""))?)?;
        }
    }
    Ok(obj!(tools.py(),"tools"=>names))
}

#[pyfunction]
pub(crate) fn mcp_visible_tools<'py>(
    tools: &Value<'py>,
    uid: &Value<'py>,
    sid: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(tools.py());
    for tool in tools.try_iter()? {
        let tool = tool?;
        if mcp_tool_valid(&tool, false)
            && allowed
                .call1((uid, sid, tool.get_item("name")?))?
                .is_truthy()?
        {
            out.append(tool)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mcp_valid_catalog(tools: &Value<'_>) -> PyResult<bool> {
    for tool in tools.try_iter()? {
        if !mcp_tool_valid(&tool?, true) {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(crate) fn mcp_discovered(
    state: &Value<'_>,
    item: &Value<'_>,
    session: &Value<'_>,
    catalog: &Value<'_>,
) -> PyResult<bool> {
    if catalog.is_instance_of::<PyString>() {
        state
            .getattr("failed")?
            .cast::<PyList>()?
            .append((item.get_item("name")?, catalog))?;
        return Ok(false);
    }
    state
        .getattr("found")?
        .cast::<PyList>()?
        .append((item, session, catalog))?;
    if item.get_item("user_id")?.is_none() && item.get_item("protected")?.is_truthy()? {
        state
            .getattr("protected")?
            .cast::<PySet>()?
            .add(item.get_item("id")?)?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_call_arguments<'py>(arguments: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    if trim(arguments.extract()?).is_empty() {
        return Ok(Some(PyDict::new(arguments.py())));
    }
    Ok(json_decode(arguments)?.cast_into::<PyDict>().ok())
}

#[pyfunction]
pub(crate) fn mcp_entry<'py>(
    items: &Value<'py>,
    key: &str,
    value: &Value<'py>,
    artifact: bool,
) -> PyResult<Option<Value<'py>>> {
    for item in items.try_iter()? {
        let item = item?;
        if item.is_instance_of::<PyDict>()
            && item.call_method1("get", (key,))?.eq(value)?
            && (!artifact || item.get_item("files")?.contains("artifact_id")?)
        {
            return Ok(Some(item));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(crate) fn mcp_saved_models<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        out.set_item(
            row.get_item("section")?,
            json_decode(&row.get_item("models")?)?,
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_policy_rows<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        out.set_item(row.get_item("tool")?, row)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_call_files<'py>(
    found: &Value<'py>,
    session: &Value<'py>,
    step: &Value<'py>,
    text: &Value<'py>,
    file_api: &Value<'py>,
    features: &Value<'py>,
) -> PyResult<List<'py>> {
    let files = PyList::empty(found.py());
    let entry = file_api.call_method1("document_result", (step.get_item("tool")?, text))?;
    if !entry.is_none() {
        for row in found.try_iter()? {
            let row = row?;
            if row.get_item(1)?.is(session) {
                let catalog = row.get_item(2)?;
                if !catalog.is_none()
                    && features.call1((catalog,))?.getattr("files")?.is_truthy()?
                {
                    files.append(entry)?;
                }
                break;
            }
        }
    }
    Ok(files)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpPages>()?;
    m.add_function(wrap_pyfunction!(mcp_row_query, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_rows_query, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_present_ids, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_reached_query, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_enabled_sources, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_session_current, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_session_result, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_check_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_visible_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_valid_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_discovered, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_call_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_entry, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_saved_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_policy_rows, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_call_files, m)?)?;
    Ok(())
}
