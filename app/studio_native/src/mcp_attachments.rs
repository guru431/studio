//! Согласие на передачу, состояние пакета вложений MCP и выдача шагов.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn mcp_file_targets<'py>(
    servers: &Value<'py>,
    limit_of: &Value<'py>,
) -> PyResult<List<'py>> {
    let targets = PyList::empty(servers.py());
    for row in servers.try_iter()? {
        let (item, session, found) = row?.extract::<(Value<'py>, Value<'py>, Value<'py>)>()?;
        let limit = limit_of.call1((&found,))?;
        if !limit.is_none() {
            targets.append((item, session, found, limit))?;
        }
    }
    Ok(targets)
}

#[pyfunction]
pub(crate) fn mcp_file_consent<'py>(
    item: &Value<'py>,
    files: &Value<'py>,
    blocked: &Value<'py>,
    consent: &Dict<'py>,
    stamp: &Value<'py>,
    clean: &Value<'py>,
    labels: &Dict<'py>,
) -> PyResult<(Option<Value<'py>>, Option<Dict<'py>>)> {
    let py = item.py();
    let sid = item.get_item("id")?;
    let server = item.get_item("name")?;
    let label = |key: &str| labels.as_any().get_item(key);
    if !blocked.is_none() {
        let template = label("blocked")?.call_method1("get", (blocked, label("confirm")?))?;
        return Ok((
            Some(template.call_method1("format", (clean.call1((server, 200))?,))?),
            None,
        ));
    }
    let current = consent.get_item(sid.str()?)?;
    if let Some(value) = &current {
        if value.eq(stamp)? {
            return Ok((None, None));
        }
    }
    let names = PyList::empty(py);
    let mut shown = Vec::new();
    for file in files.try_iter()? {
        let name = file?.get_item("name")?;
        shown.push(clean.call1((&name, 200))?.extract::<String>()?);
        names.append(name)?;
    }
    let note = label("not_sent")?
        .call_method1("format", (clean.call1((&server, 200))?, shown.join(", ")))?;
    if let Some(value) = current {
        if value.eq(label("refused")?.add(stamp)?)? {
            return Ok((Some(note), None));
        }
    }
    let consent = obj!(py,"server_id"=>sid,"files"=>names);
    let words = label("error")?.call_method1("format", (&server,))?;
    let step = obj!(py,"kind"=>"mcp","server"=>server,"tool"=>label("tool")?,"error"=>words,"consent"=>consent);
    Ok((Some(note), Some(step)))
}

#[pyfunction]
fn mcp_file_line(
    name: &Value<'_>,
    path: &Value<'_>,
    aid: &Value<'_>,
    clean: &Value<'_>,
) -> PyResult<String> {
    let path = if path.is_truthy()? {
        clean.call1((path, 300))?.extract::<String>()?
    } else {
        String::new()
    };
    let path = if path.is_empty() { "—" } else { &path };
    Ok(format!(
        "- {} — path {path}, artifact {aid}",
        clean.call1((name, 200))?
    ))
}

#[pyclass]
struct McpFileNotes {
    server: Py<PyAny>,
    clean: Py<PyAny>,
    labels: Py<PyDict>,
    limit: u64,
    lines: Vec<String>,
    broken: bool,
    #[pyo3(get)]
    given: usize,
}

#[pymethods]
impl McpFileNotes {
    #[new]
    fn new(server: Py<PyAny>, limit: u64, clean: Py<PyAny>, labels: Py<PyDict>) -> Self {
        Self {
            server,
            limit,
            clean,
            labels,
            lines: Vec::new(),
            broken: false,
            given: 0,
        }
    }

    fn size_ok(&mut self, file: &Value<'_>) -> PyResult<bool> {
        if file.get_item("size")?.le(self.limit)? {
            return Ok(true);
        }
        let py = file.py();
        let name = self.clean.bind(py).call1((file.get_item("name")?, 200))?;
        let message = self
            .labels
            .bind(py)
            .as_any()
            .get_item("too_big")?
            .call_method1("format", (name, (self.limit >> 20).max(1)))?;
        self.lines.push(format!("- {message}"));
        Ok(false)
    }

    fn skip(&mut self, file: &Value<'_>, reason: &str) -> PyResult<()> {
        let py = file.py();
        let name = self.clean.bind(py).call1((file.get_item("name")?, 200))?;
        let message = self
            .labels
            .bind(py)
            .as_any()
            .get_item(reason)?
            .call_method1("format", (name,))?;
        self.lines.push(format!("- {message}"));
        Ok(())
    }

    fn can_send(
        &mut self,
        file: &Value<'_>,
        sent: u64,
        started: f64,
        now: &Value<'_>,
        bytes: u64,
        seconds: f64,
    ) -> PyResult<bool> {
        // Ранее переданные файлы учитываются до проверки пределов этого хода.
        if self.broken {
            self.skip(file, "failed")?;
        } else if file.get_item("size")?.add(sent)?.gt(bytes)?
            || now.call0()?.extract::<f64>()? - started > seconds
        {
            self.skip(file, "left")?;
        } else {
            return Ok(true);
        }
        Ok(false)
    }

    fn failed<'py>(&mut self, file: &Value<'py>, words: &Value<'py>) -> PyResult<Dict<'py>> {
        self.broken = true;
        self.skip(file, "failed")?;
        let py = file.py();
        Ok(
            obj!(py,"kind"=>"mcp","server"=>self.server.bind(py),"tool"=>self.labels.bind(py).as_any().get_item("tool")?,"error"=>words),
        )
    }

    fn given_file(
        &mut self,
        file: &Value<'_>,
        path: &Value<'_>,
        artifact: &Value<'_>,
    ) -> PyResult<()> {
        let line = mcp_file_line(
            &file.get_item("name")?,
            path,
            artifact,
            self.clean.bind(file.py()),
        )?;
        self.lines.push(line);
        self.given += 1;
        Ok(())
    }

    fn finish(&self, py: Python<'_>) -> PyResult<String> {
        let server = self.clean.bind(py).call1((self.server.bind(py), 200))?;
        let mut text = self
            .labels
            .bind(py)
            .as_any()
            .get_item("on_server")?
            .call_method1("format", (server,))?
            .extract::<String>()?;
        for line in &self.lines {
            text.push('\n');
            text.push_str(line);
        }
        Ok(text)
    }
}

#[pyfunction]
pub(crate) fn mcp_result_servers<'py>(sids: &Value<'py>, rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    for item in rows.try_iter()? {
        let item = item?;
        if sids.contains(item.get_item("id")?)? {
            let key = item.get_item("name")?;
            if let Some(list) = out.get_item(&key)? {
                list.cast::<PyList>()?.append(item)?;
            } else {
                out.set_item(key, PyList::new(rows.py(), [item])?)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_result_entry<'py>(
    item: &Dict<'py>,
    index: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let Some(files) = item
        .get_item("files")?
        .and_then(|v| v.cast_into::<PyList>().ok())
    else {
        return Ok(None);
    };
    if index.lt(0)?
        || index.ge(files.len())?
        || !item
            .get_item("sid")?
            .is_some_and(|v| v.is_exact_instance_of::<PyInt>())
    {
        return Ok(None);
    }
    let entry = files.as_any().get_item(index)?;
    Ok(Some(
        entry
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(item.py())),
    ))
}

#[pyfunction]
pub(crate) fn mcp_skipped_steps<'py>(
    failed: &Value<'py>,
    notes: &Value<'py>,
    uploads: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = failed.py();
    let out = PyList::empty(py);
    for (rows, key) in [(failed, "error"), (notes, "note")] {
        for row in rows.try_iter()? {
            let (server, words) = row?.extract::<(Value<'py>, Value<'py>)>()?;
            let event = obj!(py,"kind"=>"mcp","label"=>&server,"skipped"=>true);
            let step = obj!(py,"kind"=>"mcp","server"=>server);
            step.set_item(key, words)?;
            out.append((event, step))?;
        }
    }
    for step in uploads.try_iter()? {
        let step = step?;
        let event = obj!(py,"kind"=>"mcp","label"=>step.get_item("server")?,"skipped"=>true);
        if let Some(consent) = step.cast::<PyDict>()?.get_item("consent")? {
            event.set_item("consent", consent)?;
        }
        out.append((event, step))?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpFileNotes>()?;
    m.add_function(wrap_pyfunction!(mcp_file_targets, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_consent, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_line, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_entry, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_skipped_steps, m)?)?;
    Ok(())
}
