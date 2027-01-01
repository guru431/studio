//! Один снимок выбранной истории для всех вариантов сжатия вложений и оценки окна.
use crate::context::{cap_images, estimate_tokens};
use crate::dialog_output::knowledge_prefix;
use crate::dialog_rows::append_user;
use crate::history::{compose_history, refused_turns, sent_documents, user_content};
use crate::turn::{choose_excerpts, system_messages};
use crate::turn_material::{excerpt_actions, excerpt_guess};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Set<'py> = Bound<'py, PySet>;
type Draft<'py> = (String, List<'py>);
type Notes<'py> = (String, Bound<'py, PyString>);
type Budget = (Option<i64>, f64, i64, i64);
pub(crate) type Checks = (Vec<String>, String, String, usize, String);

#[pyclass(frozen)]
pub(crate) struct TurnHistory {
    rows: Py<PyList>,
    attachments: Py<PyDict>,
    upto: String,
    refused: Py<PySet>,
    oversized: Py<PySet>,
    warning: String,
    head: Option<(String, usize)>,
    document: Py<PyAny>,
    history: Py<PyAny>,
    cap: usize,
    dropped: String,
}

fn own<'py>(py: Python<'py>, attachments: Option<&Value<'py>>) -> PyResult<Set<'py>> {
    let ids = PySet::empty(py)?;
    if let Some(atts) = attachments {
        for row in atts.try_iter()? {
            ids.add(row?.get_item("id")?)?;
        }
    }
    Ok(ids)
}

impl TurnHistory {
    fn docs<'py>(&self, py: Python<'py>) -> PyResult<List<'py>> {
        sent_documents(
            self.rows.bind(py),
            self.attachments.bind(py),
            &self.upto,
            self.refused.bind(py),
        )
    }

    fn guess<'py>(
        &self,
        cut: &Set<'py>,
        own: &Set<'py>,
        notes: &Notes<'py>,
        draft: Option<&Draft<'py>>,
    ) -> PyResult<Value<'py>> {
        let py = cut.py();
        let (excerpts, prefix) = excerpt_guess(cut, own, &notes.0, &notes.1)?;
        let messages = self.compose(py, None, Some(excerpts.clone()), None)?;
        if let Some((text, atts)) = draft {
            let content = user_content(text, atts, Some(&excerpts), self.document.bind(py))?;
            append_user(&messages, &content)?;
            cap_images(py, &messages, self.cap, &self.dropped)?;
        }
        Ok(knowledge_prefix(&messages, &prefix)?.into_any())
    }
}

#[pymethods]
impl TurnHistory {
    #[new]
    pub(crate) fn new<'py>(
        rows: List<'py>,
        atts: Dict<'py>,
        upto: String,
        model: Option<&str>,
        checks: Checks,
        head: Option<(String, usize)>,
        formatters: (Py<PyAny>, Py<PyAny>),
    ) -> PyResult<Self> {
        let py = rows.py();
        let (unsent, context, warning, cap, dropped) = checks;
        let oversized = PySet::empty(py)?;
        let mut excluded = refused_turns(&rows, model, unsent, &context, Some(&oversized))?;
        excluded.remove(&upto);
        let refused = PySet::new(py, excluded)?;
        Ok(Self {
            rows: rows.unbind(),
            attachments: atts.unbind(),
            upto,
            refused: refused.unbind(),
            oversized: oversized.unbind(),
            warning,
            head,
            document: formatters.0,
            history: formatters.1,
            cap,
            dropped,
        })
    }

    pub(super) fn compose<'py>(
        &self,
        py: Python<'py>,
        replacement: Option<Draft<'py>>,
        excerpts: Option<Dict<'py>>,
        ids: Option<&List<'py>>,
    ) -> PyResult<List<'py>> {
        let refusal = (
            self.refused.bind(py).clone(),
            self.oversized.bind(py).clone(),
            self.warning.clone(),
        );
        let formatters = (
            self.document.bind(py).clone(),
            self.history.bind(py).clone(),
        );
        let (messages, sources) = compose_history(
            self.rows.bind(py),
            self.attachments.bind(py),
            &self.upto,
            refusal,
            self.head.clone(),
            (replacement, excerpts),
            formatters,
        )?;
        cap_images(py, &messages, self.cap, &self.dropped)?;
        if let Some(ids) = ids {
            ids.call_method1("extend", (sources,))?;
        }
        Ok(messages)
    }

    pub(super) fn plan<'py>(
        &self,
        uid: &Value<'py>,
        system: &str,
        limits: Budget,
        notes: Notes<'py>,
        handlers: (Value<'py>, Value<'py>, bool),
    ) -> PyResult<(Set<'py>, Value<'py>)> {
        let py = uid.py();
        let (budget, ratio, extra, inline) = limits;
        let (adopt, release, vectors) = handlers;
        let own = own(py, self.attachments.bind(py).get_item(&self.upto)?.as_ref())?;
        let guess = |cut: &Set<'py>| self.guess(cut, &own, &notes, None);
        // Когда одно описание инструментов не помещается, индекс не меняется.
        if budget.is_some_and(|size| size <= extra) {
            let cut = PySet::empty(py)?;
            let messages = guess(&cut)?;
            return Ok((cut, messages));
        }
        let docs = self.docs(py)?;
        let (cut, messages) = choose_excerpts(&docs, system, budget, guess, ratio, extra, inline)?;
        let (chosen, free) = excerpt_actions(&docs, &cut)?;
        for row in chosen {
            adopt.call1((
                uid,
                row.get_item(0)?,
                row.get_item(1)?,
                row.get_item(2)?,
                vectors,
            ))?;
        }
        release.call1((free,))?;
        Ok((cut, messages))
    }

    fn estimate<'py>(
        &self,
        system: &str,
        limits: Budget,
        notes: Notes<'py>,
        draft: Draft<'py>,
        enabled: bool,
    ) -> PyResult<i128> {
        let py = draft.1.py();
        let (budget, ratio, extra, inline) = limits;
        let own = own(py, Some(&draft.1))?;
        let guess = |cut: &Set<'py>| self.guess(cut, &own, &notes, Some(&draft));
        let messages = if enabled {
            let docs = self.docs(py)?;
            for row in &draft.1 {
                if row.get_item("kind")?.eq("document")? && row.get_item("text")?.is_truthy()? {
                    docs.append(row)?;
                }
            }
            choose_excerpts(&docs, system, budget, guess, ratio, extra, inline)?.1
        } else {
            guess(&PySet::empty(py)?)?
        };
        Ok(
            estimate_tokens(py, system_messages(system, &messages)?.as_any(), ratio)? as i128
                + extra as i128,
        )
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TurnHistory>()?;
    Ok(())
}
