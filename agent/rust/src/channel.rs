//! Канал v1. Управляющие ответы обходят поток текста, но не последние события того же хода.
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::{HashMap, VecDeque};

#[pyclass]
#[derive(Default)]
pub struct Connection {
    failures: usize,
}

#[pymethods]
impl Connection {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn closed(&mut self, code: Option<u16>, welcomed: bool) -> (&'static str, Option<u32>) {
        if welcomed {
            self.failures = 0;
        }
        match code {
            Some(4401) => ("revoked", None),
            Some(4409) => ("replaced", None),
            Some(4400) => ("offline", Some(60)),
            _ => {
                let pause = [1, 2, 4, 8, 16, 32, 60][self.failures];
                self.failures = (self.failures + 1).min(6);
                (
                    if code == Some(4403) {
                        "disabled"
                    } else {
                        "offline"
                    },
                    Some(pause),
                )
            }
        }
    }

    fn welcome(&self, agent: &Bound<'_, PyAny>, frame: &Bound<'_, PyDict>) -> PyResult<Py<PyAny>> {
        let py = frame.py();
        let kwargs = PyDict::new(py);
        kwargs.set_item("reconnect", true)?;
        agent.call_method("new_link", (), Some(&kwargs))?;
        let enabled = |name| -> PyResult<bool> {
            Ok(frame
                .get_item(name)?
                .is_some_and(|v| v.is(true.into_pyobject(py).unwrap())))
        };
        if !enabled("completions")? {
            return Ok(py.None());
        }
        let options = PyDict::new(py);
        for (field, name) in [
            ("pending_asks", "asks"),
            ("open_asks", "open_asks"),
            ("completion_turn", "turns"),
        ] {
            options.set_item(name, enabled(field)?)?;
        }
        Ok(agent
            .call_method("completions", (), Some(&options))?
            .unbind())
    }

    /// Отдельный канал управления Studio CLI и отзыв доступа не ждут исполнения просьб.
    fn receive(&self, agent: &Bound<'_, PyAny>, frame: &Bound<'_, PyDict>) -> PyResult<bool> {
        let kind = field(frame, "t");
        match kind.as_str() {
            "req" => return Ok(true),
            "studio_api" => {
                agent
                    .getattr("studio_api")?
                    .call_method1("receive", (frame,))?;
            }
            "studio_info" => {
                let studio = agent.getattr("studio")?;
                if !studio.is_none() {
                    studio.call_method1("checked", (frame,))?;
                }
            }
            "close" | "desktop_close" => {
                if let Some(session) = frame
                    .get_item("session")?
                    .and_then(|v| v.extract::<String>().ok())
                {
                    if kind == "close" {
                        agent.call_method1("close_session", (session,))?;
                    } else {
                        agent
                            .getattr("desktop")?
                            .call_method1("revoke", (session,))?;
                    }
                }
            }
            _ => {}
        }
        Ok(false)
    }
}

fn field(dict: &Bound<'_, PyDict>, name: &str) -> String {
    dict.get_item(name)
        .ok()
        .flatten()
        .and_then(|item| item.extract().ok())
        .unwrap_or_default()
}

#[pyclass]
#[derive(Default)]
pub struct Outbox {
    control: VecDeque<Py<PyAny>>,
    stream: VecDeque<(String, Py<PyAny>)>,
    pending: HashMap<String, usize>,
    flush: bool,
    #[pyo3(get)]
    closing: bool,
}

#[pymethods]
impl Outbox {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn __len__(&self) -> usize {
        self.control.len() + self.stream.len() + usize::from(self.flush)
    }

    #[getter]
    fn pending(&self) -> HashMap<String, usize> {
        self.pending.clone()
    }

    fn push(&mut self, frame: &Bound<'_, PyAny>, limit: usize) -> PyResult<bool> {
        if frame.is_none() {
            self.flush = true;
            return Ok(true);
        }
        let data = frame.cast::<PyDict>()?;
        let event = field(data, "t") == "ev";
        let kind = data
            .get_item("e")?
            .and_then(|e| e.cast::<PyDict>().ok().map(|d| field(d, "k")));
        let terminal = matches!(kind.as_deref(), Some("ask" | "asked" | "done"));
        if self.closing || self.__len__() >= limit {
            self.closing = true;
            if !terminal || self.__len__() >= limit + 32 {
                return Ok(false);
            }
        }
        let turn = field(data, "turn");
        let value = frame.clone().unbind();
        if event && (!terminal || self.pending.contains_key(&turn)) {
            *self.pending.entry(turn.clone()).or_default() += 1;
            self.stream.push_back((turn, value));
        } else {
            self.control.push_back(value);
        }
        Ok(true)
    }

    fn pop(&mut self, py: Python<'_>) -> Py<PyAny> {
        if let Some(value) = self.control.pop_front() {
            return value;
        }
        if let Some((turn, value)) = self.stream.pop_front() {
            if let Some(n) = self.pending.get_mut(&turn) {
                *n -= 1;
                if *n == 0 {
                    self.pending.remove(&turn);
                }
            }
            return value;
        }
        self.flush = false;
        py.None()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn close_codes_and_welcome() {
        let mut c = Connection::new();
        for pause in [1, 2, 4, 8, 16, 32, 60, 60] {
            assert_eq!(c.closed(None, false), ("offline", Some(pause)));
        }
        assert_eq!(c.closed(Some(4403), true), ("disabled", Some(1)));
        assert_eq!(c.closed(Some(4400), false), ("offline", Some(60)));
        assert_eq!(c.closed(Some(1012), false), ("offline", Some(2)));
        assert_eq!(c.closed(Some(4401), true), ("revoked", None));
        assert_eq!(c.closed(Some(4409), true), ("replaced", None));
    }
}
