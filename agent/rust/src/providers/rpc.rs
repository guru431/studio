//! Поток JSONL app-server. За пределом строки храним два края для поиска id ответа.
use super::*;
use pyo3::types::{PyByteArray, PyBytes};
use regex::bytes::Regex;
use std::sync::LazyLock;

const EDGE: usize = 128;
static HEAD: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?-u)^\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"id"\s*:\s*(-?\d+)\s*,\s*"(?:result|error)""#).unwrap()
});
static TAIL: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"(?-u),\s*"id"\s*:\s*(-?\d+)\s*\}\s*$"#).unwrap());

#[pyclass]
struct CodexOversize {
    head: Vec<u8>,
    tail: Vec<u8>,
}

impl CodexOversize {
    fn request_id(&self) -> Option<&[u8]> {
        let found = HEAD
            .captures(&self.head)
            .or_else(|| TAIL.captures(&self.tail))?;
        Some(found.get(1)?.as_bytes())
    }
}

#[pymethods]
impl CodexOversize {
    #[new]
    fn new(head: Vec<u8>, tail: Vec<u8>) -> Self {
        Self { head, tail }
    }

    #[getter]
    fn head<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &self.head)
    }

    #[getter]
    fn tail<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &self.tail)
    }

    fn rid<'py>(&self, py: Python<'py>) -> PyResult<Option<Obj<'py>>> {
        self.request_id()
            .map(|id| {
                py.import("builtins")?
                    .call_method1("int", (PyBytes::new(py, id),))
            })
            .transpose()
    }
}

#[pyclass]
struct CodexLines {
    limit: usize,
    line: Vec<u8>,
    head: Option<Vec<u8>>,
}

impl CodexLines {
    fn append(&mut self, piece: &[u8]) {
        if self.head.is_none() {
            if piece.len() <= self.limit - self.line.len() {
                self.line.extend_from_slice(piece);
                return;
            }
            // Не расширяем буфер ещё раз ради последнего фрагмента слишком длинной строки.
            self.head = Some(self.line.iter().chain(piece).take(EDGE).copied().collect());
            let keep = EDGE.saturating_sub(piece.len());
            self.line = self.line.split_off(self.line.len().saturating_sub(keep));
        }
        let keep = EDGE.saturating_sub(piece.len());
        self.line.drain(..self.line.len().saturating_sub(keep));
        self.line
            .extend_from_slice(&piece[piece.len().saturating_sub(EDGE)..]);
    }

    fn take<'py>(&mut self, py: Python<'py>) -> PyResult<Obj<'py>> {
        let line = std::mem::take(&mut self.line);
        if let Some(head) = self.head.take() {
            Ok(Bound::new(py, CodexOversize { head, tail: line })?.into_any())
        } else {
            Ok(PyByteArray::new(py, &line).into_any())
        }
    }
}

#[pymethods]
impl CodexLines {
    #[new]
    fn new(limit: usize) -> Self {
        Self {
            limit,
            line: Vec::new(),
            head: None,
        }
    }

    fn feed<'py>(&mut self, py: Python<'py>, chunk: &[u8]) -> PyResult<List<'py>> {
        let result = PyList::empty(py);
        for part in chunk.split_inclusive(|&byte| byte == b'\n') {
            if let Some(line) = part.strip_suffix(b"\n") {
                self.append(line);
                result.append(self.take(py)?)?;
            } else {
                self.append(part);
            }
        }
        Ok(result)
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Obj<'py>>> {
        if self.line.is_empty() && self.head.is_none() {
            return Ok(None);
        }
        self.take(py).map(Some)
    }
}

// В исключениях RPC остаются только признаки и код, без текста ответа.
#[pyfunction]
fn acp_error<'py>(error: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = error.py();
    let data = error
        .cast::<PyDict>()
        .cloned()
        .unwrap_or_else(|_| PyDict::new(py));
    let message = data.get_or("message", "")?.str()?.call_method0("lower")?;
    let details = data
        .object("data")?
        .get_or("details", "")?
        .str()?
        .call_method0("lower")?;
    let code = data.field("code")?;
    let missing = message.contains("not found")?
        || message.contains("does not exist")?
        || details.contains("not found")?
        || details.contains("does not exist")?;
    Ok(
        row!(py,"code"=>&code,"not_found"=>missing,"owned"=>details.contains("already owned by an active write handle")?,
        "image"=>code.eq(-32602)? && message.contains("image")?,"auth"=>message.contains("authentication required")?),
    )
}

#[pyfunction]
fn rpc_dispatch<'py>(
    client: &Obj<'py>,
    frame: &Dict<'py>,
    error_type: &Obj<'py>,
    codex: bool,
) -> PyResult<()> {
    let py = frame.py();
    if frame.contains("method")? {
        client
            .getattr("inbox")?
            .call_method1("put_nowait", (frame,))?;
        return Ok(());
    }
    let id = frame.field("id")?;
    if codex && !id.is_exact_instance_of::<PyInt>() {
        return Ok(());
    }
    let pending = client.getattr("pending")?.cast_into::<PyDict>()?;
    let Some(future) = pending.get_item(&id)? else {
        return Ok(());
    };
    if future.is_none() || future.call_method0("done")?.is_truthy()? {
        return Ok(());
    }
    if let Some(error) = frame.get_item("error")? {
        let method = client.getattr("methods")?.call_method1("get", (id,))?;
        let exc = if codex {
            let error = error
                .cast_into::<PyDict>()
                .unwrap_or_else(|_| PyDict::new(py));
            let message = error.get_or("message", "")?.str()?.call_method0("lower")?;
            let missing = message.contains("thread not found")?
                || message.contains("thread not loaded")?
                || message.contains("no rollout found")?;
            let kw = row!(py,"not_found"=>missing,"writer_active"=>message.contains("already has an active writer")?,
                "method"=>method,"code"=>error.field("code")?);
            error_type.call((), Some(&kw))?
        } else {
            error_type.call_method1("of", (method, error))?
        };
        future.call_method1("set_exception", (exc,))?;
    } else {
        future.call_method1("set_result", (frame.get_or("result", PyDict::new(py))?,))?;
    }
    Ok(())
}

#[pyfunction]
fn rpc_eof<'py>(client: &Obj<'py>, error_type: &Obj<'py>) -> PyResult<()> {
    let py = client.py();
    let methods = client.getattr("methods")?;
    let pending = client.getattr("pending")?.cast_into::<PyDict>()?.copy()?;
    for (rid, future) in pending.iter() {
        if !future.call_method0("done")?.is_truthy()? {
            let kw = row!(py,"method"=>methods.call_method1("get",(rid,))?,"transport"=>true);
            future.call_method1("set_exception", (error_type.call((), Some(&kw))?,))?;
        }
    }
    client
        .getattr("inbox")?
        .call_method1("put_nowait", (py.None(),))?;
    Ok(())
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<CodexLines>()?;
    module.add_class::<CodexOversize>()?;
    expose!(module, acp_error, rpc_dispatch, rpc_eof)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overflow_keeps_two_edges_and_recovers_only_a_reply_id() {
        let mut reader = CodexLines::new(1024);
        reader.append(br#"{"jsonrpc":"2.0","id":-3,"result":{"text":""#);
        for _ in 0..100 {
            reader.append(&[b'x'; 63]);
        }
        reader.append(br#""}}"#);
        let row = CodexOversize::new(reader.head.unwrap(), reader.line);
        assert_eq!((row.head.len(), row.tail.len()), (EDGE, EDGE));
        assert_eq!(row.request_id(), Some(&b"-3"[..]));
        let tail = CodexOversize::new(Vec::new(), br#"},"id":18}"#.to_vec());
        assert_eq!(tail.request_id(), Some(&b"18"[..]));
        let event = CodexOversize::new(br#"{"id":2,"method":"event""#.to_vec(), Vec::new());
        assert!(event.request_id().is_none());
    }
}
