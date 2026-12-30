//! Опрос принятого задания MCP. Право отмены чата заканчивается с последним статусом.
use crate::mcp_chat_service::{mcp_chat_answer, mcp_chat_finished, mcp_chat_progress};
use crate::mcp_exchange::mcp_entry;
use crate::mcp_job_policy::mcp_cancel_allowed;
use crate::mcp_pipeline::mcp_job_id;
use crate::mcp_section_media::{mcp_media_finished, mcp_media_progress};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Dict<'py> = Bound<'py, PyDict>;

enum Stage {
    Poll,
    Status,
    Result,
    Done(Py<PyAny>),
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct McpJob {
    chat: bool,
    id: Option<String>,
    stage: Stage,
}

#[pymethods]
impl McpJob {
    #[staticmethod]
    pub(crate) fn chat(reply: &Dict<'_>, accepted: &Obj<'_>, limit: usize) -> PyResult<Self> {
        if !accepted.is_none() {
            accepted.call0()?;
        }
        let (id, answer) = mcp_chat_answer(reply, limit)?;
        let stage = match answer {
            Some(immediate) => Stage::Done(immediate.into_py_any(reply.py())?),
            None => Stage::Poll,
        };
        Ok(Self {
            chat: true,
            id,
            stage,
        })
    }

    #[staticmethod]
    pub(crate) fn media(tool: &Obj<'_>, result: &Obj<'_>) -> PyResult<Option<Self>> {
        if !tool.get_item("jobs")?.is_truthy()? {
            return Ok(None);
        }
        Ok(mcp_job_id(result.cast()?).map(|id| Self {
            chat: false,
            id: Some(id),
            stage: Stage::Poll,
        }))
    }

    pub(crate) fn step<'py>(
        &mut self,
        session: &Obj<'py>,
        value: &Obj<'py>,
    ) -> PyResult<(Option<Obj<'py>>, Option<Obj<'py>>)> {
        let py = session.py();
        let app = py.import("mcp_sections")?;
        let refused = app.getattr("mcp")?.getattr("refused")?;
        let method = match &self.stage {
            Stage::Done(answer) => return Ok((None, Some(answer.bind(py).clone()))),
            Stage::Poll => {
                self.stage = Stage::Status;
                "job_status"
            }
            Stage::Status => {
                let active = app.getattr("ACTIVE")?;
                let ready = if self.chat {
                    mcp_chat_progress(
                        &value.call_method1("get", ("structuredContent",))?,
                        &active,
                        &refused,
                    )?
                } else {
                    mcp_media_progress(value.cast()?, &active, true, &refused)?.is_none()
                };
                if !ready {
                    self.stage = Stage::Poll;
                    let delay = if self.chat {
                        app.getattr("asyncio")?.call_method1("sleep", (2,))?
                    } else {
                        app.getattr("clock")?.call_method1("SLEEP", (3,))?
                    };
                    return Ok((Some(delay), None));
                }
                self.stage = Stage::Result;
                "job_result"
            }
            Stage::Result => {
                let answer = if self.chat {
                    mcp_chat_finished(value.cast()?)?.into_bound_py_any(py)?
                } else {
                    mcp_media_finished(value.cast()?, &refused)?.into_any()
                };
                self.stage = Stage::Done(answer.clone().unbind());
                return Ok((None, Some(answer)));
            }
        };
        let args = obj!(py, "job_id" => self.id.as_deref());
        Ok((
            Some(app.call_method1("call", (session, method, args))?),
            None,
        ))
    }

    fn cancel_catalog<'py>(
        &self,
        session: &Obj<'py>,
        target: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        if !self.chat || !matches!(self.stage, Stage::Poll | Stage::Status) {
            return Ok(None);
        }
        let app = session.py().import("mcp_sections")?;
        let uid = session.getattr("uid")?;
        let sid = session.getattr("sid")?;
        let current = app.getattr("mcp")?.call_method1("row", (&uid, &sid))?;
        let sources = app.getattr("mcp_sources")?;
        if !mcp_cancel_allowed(
            &uid,
            &sid,
            &current,
            target,
            &sources.getattr("stamp")?,
            &app.getattr("access")?.getattr("tool_allowed")?,
        )? {
            return Ok(None);
        }
        sources
            .call_method1("catalog", (session, app.getattr("DISCOVERY_TIMEOUT")?))
            .map(Some)
    }

    pub(crate) fn cancel<'py>(
        &self,
        session: &Obj<'py>,
        tools: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let py = session.py();
        let name = PyString::new(py, "job_cancel");
        if self.id.is_none()
            || matches!(self.stage, Stage::Done(_))
            || self.chat && matches!(self.stage, Stage::Result)
            || mcp_entry(tools, "name", &name, false)?.is_none()
        {
            return Ok(None);
        }
        let app = py.import("mcp_sections")?;
        let args = obj!(py, "job_id" => self.id.as_deref());
        let opts = obj!(py, "timeout" => app.getattr("DISCOVERY_TIMEOUT")?);
        app.call_method("call", (session, name, args), Some(&opts))
            .map(Some)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpJob>()
}
