//! Досылка после обрыва (§18). Сохраняются только поля уведомления, без текста и аргументов инструмента.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::VecDeque;

struct Item {
    chat: String,
    at: f64,
    data: Py<PyDict>,
}

impl Item {
    fn request(&self, py: Python<'_>) -> Option<String> {
        text(self.data.bind(py), "request_id")
    }
}

fn text(data: &Bound<'_, PyDict>, name: &str) -> Option<String> {
    data.get_item(name).ok()?.and_then(|v| v.extract().ok())
}

fn copy<'py>(data: &Bound<'py, PyDict>, keys: &[&str]) -> PyResult<Bound<'py, PyDict>> {
    let output = PyDict::new(data.py());
    for name in keys {
        if let Some(value) = data.get_item(*name)?.filter(|v| !v.is_none()) {
            output.set_item(*name, value)?;
        }
    }
    Ok(output)
}

#[pyclass]
pub struct Replay {
    limit: usize,
    done: VecDeque<Item>,
    cards: VecDeque<Item>,
    inflight: Vec<Item>,
}

#[pymethods]
impl Replay {
    #[new]
    fn new(limit: usize) -> Self {
        Self {
            limit,
            done: VecDeque::new(),
            cards: VecDeque::new(),
            inflight: Vec::new(),
        }
    }

    #[getter]
    fn completed(&self) -> usize {
        self.done.len()
    }
    #[getter]
    fn pending(&self) -> usize {
        self.cards.len()
    }

    fn missed(&mut self, frame: &Bound<'_, PyDict>, now: f64) -> PyResult<()> {
        let py = frame.py();
        match text(frame, "t").as_deref() {
            Some("completions") => {
                let Some(items) = frame.get_item("items")? else {
                    return Ok(());
                };
                for v in items.cast::<PyList>()?.iter().rev() {
                    let data = v.cast::<PyDict>()?;
                    let chat = data
                        .get_item("chat")?
                        .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("chat"))?
                        .extract::<String>()?;
                    if data
                        .get_item("known")?
                        .is_some_and(|v| v.is_truthy().unwrap_or(false))
                        || self.done.iter().any(|i| i.chat == chat)
                    {
                        continue;
                    }
                    let card = matches!(
                        text(data, "status").as_deref(),
                        Some("permission" | "question")
                    );
                    let queue = if card {
                        &mut self.cards
                    } else {
                        &mut self.done
                    };
                    if queue.len() >= self.limit || queue.iter().any(|i| i.chat == chat) {
                        continue;
                    }
                    // В исходном уведомлении остались request_id и точное время, даже для прежней Studio.
                    let pos = self.inflight.iter().position(|i| {
                        i.chat == chat
                            && matches!(
                                text(i.data.bind(py), "status").as_deref(),
                                Some("permission" | "question")
                            ) == card
                    });
                    let item = if let Some(idx) = pos {
                        self.inflight.remove(idx)
                    } else {
                        let ago = data
                            .get_item("ago")?
                            .and_then(|v| v.extract::<f64>().ok())
                            .unwrap_or_default();
                        Item {
                            chat,
                            at: now - ago,
                            data: copy(
                                data,
                                &[
                                    "chat",
                                    "project",
                                    "project_name",
                                    "status",
                                    "turn",
                                    "request_id",
                                ],
                            )?
                            .unbind(),
                        }
                    };
                    queue.push_front(item);
                }
                return Ok(());
            }
            Some("ev") => {}
            _ => return Ok(()),
        }
        let Some(event) = frame.get_item("e")? else {
            return Ok(());
        };
        let Ok(event) = event.cast::<PyDict>() else {
            return Ok(());
        };
        let Some(chat) = text(frame, "chat") else {
            return Ok(());
        };
        let (card, status) = match text(event, "k").as_deref() {
            Some("asked") => {
                let request = text(event, "request_id");
                self.cards
                    .retain(|i| i.chat != chat || i.request(py) != request);
                return Ok(());
            }
            Some("ask") => (true, text(event, "kind")),
            Some("done") => (false, text(event, "status")),
            _ => return Ok(()),
        };
        if !matches!(
            (card, status.as_deref()),
            (true, Some("permission" | "question")) | (false, Some("done" | "stopped" | "error"))
        ) {
            return Ok(());
        }
        self.cards.retain(|i| i.chat != chat);
        let data = copy(frame, &["project", "chat", "project_name"])?;
        data.set_item("status", status)?;
        let queue = if card {
            if let Some(req) = event.get_item("request_id")? {
                data.set_item("request_id", req)?;
            }
            &mut self.cards
        } else {
            if let Some(turn) = frame
                .get_item("turn")?
                .filter(|t| t.is_instance_of::<PyString>())
            {
                data.set_item("turn", turn)?;
            }
            self.done.retain(|i| i.chat != chat);
            &mut self.done
        };
        queue.push_back(Item {
            chat,
            at: now,
            data: data.unbind(),
        });
        if queue.len() > self.limit {
            queue.pop_front();
        }
        Ok(())
    }

    fn take<'py>(
        &mut self,
        now: f64,
        asks: bool,
        open_asks: bool,
        turns: bool,
        known: &Bound<'py, PyList>,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let py = known.py();
        if !asks && !open_asks {
            self.cards.clear();
        }
        let room = self.limit.saturating_sub(self.cards.len());
        self.done.drain(..self.done.len().saturating_sub(room));
        self.inflight.clear();
        self.inflight.extend(self.done.drain(..));
        let first_card = self.inflight.len();
        self.inflight.extend(self.cards.drain(..));
        let items = PyList::empty(py);
        for item in &self.inflight {
            let data = item.data.bind(py);
            let out = copy(data, &["project", "chat", "project_name", "status"])?;
            for (enabled, name) in [(open_asks, "request_id"), (turns, "turn")] {
                if enabled && let Some(v) = data.get_item(name)?.filter(|v| !v.is_none()) {
                    out.set_item(name, v)?;
                }
            }
            out.set_item("ago", (now - item.at) as u64)?;
            items.append(out)?;
        }
        if open_asks {
            for entry in known.iter() {
                if items.len() >= self.limit {
                    break;
                }
                let data = entry.cast::<PyDict>()?;
                let chat = text(data, "chat");
                let request = text(data, "request_id");
                if self.inflight[first_card..]
                    .iter()
                    .any(|i| Some(&i.chat) == chat.as_ref() && i.request(py) == request)
                {
                    continue;
                }
                let out = data.copy()?;
                out.set_item("known", true)?;
                out.set_item("ago", 0)?;
                items.append(out)?;
            }
        }
        if items.is_empty() {
            return Ok(None);
        }
        let out = PyDict::new(py);
        out.set_item("t", "completions")?;
        out.set_item("items", items)?;
        Ok(Some(out))
    }
}
