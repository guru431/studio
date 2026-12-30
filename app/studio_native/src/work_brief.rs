//! Подбор записей и материалов поездки. Проверка актуальности после каждого этапа чтения.
use crate::lookup::date_bound;
use crate::sqlite::{Db, Obj};
use crate::text::trim;
use crate::work_items::{Dict, WorkRecords, content, documents, fail, field, folded};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::collections::{BTreeSet, HashSet};

fn cut(text: &str, n: usize) -> String {
    text.chars().take(n).collect()
}

#[pyfunction]
fn work_query(note: &Obj<'_>, query: &str) -> PyResult<String> {
    let query = trim(query);
    if !query.is_empty() {
        return Ok(query.to_owned());
    }
    let place = field(note, "place")?;
    let people = field(note, "people")?;
    let first = people.split([',', ';', '\n']).next().unwrap_or_default();
    let default = if !place.is_empty() {
        place
    } else if !first.is_empty() {
        first.to_owned()
    } else {
        field(note, "title")?
    };
    Ok(cut(trim(&default), 120))
}

#[pyfunction]
fn work_evidence<'py>(
    uid: i64,
    result: &Dict<'py>,
    hits: &Obj<'py>,
    document: &Obj<'py>,
) -> PyResult<()> {
    let py = hits.py();
    let matches = PyList::empty(py);
    for hit in hits.try_iter()? {
        let hit = hit?;
        matches.append(
            obj!(py, "id"=>hit.getattr("doc_id")?, "name"=>hit.getattr("doc_name")?,
                            "part"=>hit.getattr("n")?, "text"=>hit.getattr("text")?),
        )?;
    }
    result.set_item("matches", matches)?;
    let mut ids = BTreeSet::new();
    for (_, group) in result.iter() {
        for row in group.try_iter()? {
            ids.insert(field(&row?, "id")?);
        }
    }
    for id in ids {
        document.call1((uid, id))?;
    }
    Ok(())
}

#[derive(Default)]
struct Suggestions {
    labels: Vec<String>,
    seen: HashSet<String>,
}

impl Suggestions {
    fn add(&mut self, label: String) {
        if self.labels.len() < 50 && self.seen.insert(label.clone()) {
            self.labels.push(label);
        }
    }

    fn steps(&mut self, note: &Obj<'_>, pending: bool) -> PyResult<()> {
        for step in note.get_item("steps")?.try_iter()? {
            let step = step?;
            if !pending
                || (!step.get_item("done")?.is_truthy()?
                    && !step.get_item("exception")?.is_truthy()?)
            {
                self.add(field(&step, "label")?);
            }
        }
        Ok(())
    }
}

struct Related<'py> {
    task: bool,
    day: String,
    item: Dict<'py>,
}

#[pyfunction]
fn work_brief<'py>(
    records: &WorkRecords,
    item: &Obj<'py>,
    body: &Obj<'py>,
    query: &str,
    sources: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = item.py();
    let id = field(item, "id")?;
    records.recheck(&id, &item.get_item("revision")?, false)?;
    let note = item.get_item("note")?;
    let pid = item.get_item("project_id")?;
    let same_project = |row: &Obj<'_>| -> PyResult<bool> {
        Ok(pid.is_truthy()? && row.get_item("project_id")?.eq(&pid)?)
    };
    let start = date_bound(body, "start")?;
    let end = date_bound(body, "end")?;
    let place = field(&note, "place")?;
    let people = field(&note, "people")?;
    let keys = [query, &place]
        .into_iter()
        .chain(people.split([',', ';', '\n']))
        .filter(|s| !trim(s).is_empty())
        .map(|s| folded(py, s))
        .collect::<PyResult<HashSet<_>>>()?;
    let matches = |s: &str| keys.iter().any(|key| s.contains(key));
    let mut related = Vec::new();
    for row in records.visible(py)?.try_iter()? {
        let row = row?;
        if row.get_item("id")?.eq(&id)?
            || matches!(
                row.get_item("kind")?.extract::<&str>()?,
                "rule" | "monitor" | "template"
            )
        {
            continue;
        }
        let other = records.view(&row, true)?;
        let data = other.as_any().get_item("note")?;
        if data.get_item("status")?.eq("archived")? {
            continue;
        }
        let day = data
            .get_item("day")?
            .extract::<Option<String>>()?
            .unwrap_or_default();
        if !day.is_empty()
            && (start.as_ref().is_some_and(|s| &day < s) || end.as_ref().is_some_and(|e| &day > e))
        {
            continue;
        }
        if !same_project(&row)? && !matches(&content(&data, &["title", "people", "place", "text"])?)
        {
            continue;
        }
        let task = data.get_item("kind")?.eq("task")? && data.get_item("status")?.eq("active")?;
        related.push(Related {
            task,
            day,
            item: other,
        });
    }
    // При равенстве сохраняется порядок SQL. Предложения собираются до ограничения выдачи.
    related.sort_by(|a, b| (b.task, &b.day).cmp(&(a.task, &a.day)));
    let mut rules = Vec::new();
    let mut proposed = Suggestions::default();
    for rule in records.rules(&note, &pid, false)? {
        rules.push(field(&rule, "title")?);
        proposed.steps(&rule, false)?;
    }
    for row in &related {
        let data = row.item.as_any().get_item("note")?;
        if row.task {
            proposed.add(field(&data, "title")?);
        } else if data.get_item("kind")?.eq("rider")? && data.get_item("status")?.eq("active")? {
            if data.get_item("steps")?.is_empty()? {
                let text = field(&data, "text")?;
                if !trim(&text).is_empty() {
                    proposed.add(cut(trim(&text), 300));
                }
            } else {
                proposed.steps(&data, false)?;
            }
        }
    }
    if let Some(deadlines) = sources.get_item("deadlines")? {
        for row in deadlines.try_iter()? {
            let row = row?;
            if !row.get_item("done")?.is_truthy()? {
                proposed.add(cut(row.get_item("text")?.extract()?, 300));
            }
        }
    }
    proposed.steps(&note, true)?;
    let mut news = Vec::new();
    let rows = records.db.bind(py).run(
        "SELECT w.id,w.project_id,d.day,d.body_enc FROM work_items w JOIN work_digests d
            ON d.item_id=w.id WHERE w.user_id=? AND w.active=1 AND d.day=(
            SELECT max(day) FROM work_digests WHERE item_id=w.id)",
        (records.uid,),
    )?;
    for row in rows.try_iter()? {
        let row = row?;
        let digest = records
            .decode
            .bind(py)
            .call1((row.get_item("body_enc")?,))?;
        let project = same_project(&row)?;
        for story in digest.get_item("stories")?.try_iter()? {
            let story = story?;
            if news.len() < 10
                && (project
                    || matches(&folded(
                        py,
                        &format!("{} {}", field(&story, "title")?, field(&story, "summary")?),
                    )?))
            {
                news.push(story);
            }
        }
    }
    let more = related.len() > 50;
    let items = related
        .into_iter()
        .take(50)
        .map(|row| row.item)
        .collect::<Vec<_>>();
    Ok(
        obj!(py, "query"=>query, "sources"=>sources, "related"=>items, "more"=>more,
        "rules"=>rules, "proposed"=>proposed.labels, "news"=>news),
    )
}

#[pyclass]
struct WorkPackage {
    header: Vec<String>,
    lines: Vec<String>,
    #[pyo3(get)]
    files: Vec<(usize, String)>,
    documents: BTreeSet<String>,
}

#[pymethods]
impl WorkPackage {
    #[new]
    fn new(note: &Obj<'_>, error: &Obj<'_>) -> PyResult<Self> {
        let incomplete = || {
            fail(
                error,
                409,
                "incomplete",
                "проверьте все пункты или укажите исключения",
            )
        };
        let steps = note.get_item("steps")?;
        if steps.is_empty()? {
            return Err(incomplete()?);
        }
        let title = field(note, "title")?;
        let header = vec![
            title.clone(),
            note.get_item("day")?
                .extract::<Option<String>>()?
                .unwrap_or_default(),
            field(note, "place")?,
            field(note, "people")?,
            field(note, "text")?,
            String::new(),
        ];
        let material = note.get_item("material")?;
        let mut lines = Vec::new();
        let mut files = Vec::new();
        if !material.is_none() {
            let mut included = false;
            for step in steps.try_iter()? {
                if step?.get_item("document")?.eq(&material)? {
                    included = true;
                    break;
                }
            }
            if !included {
                lines.push(format!("1. {title}"));
                files.push((1, material.extract()?));
            }
        }
        for step in steps.try_iter()? {
            let step = step?;
            let n = lines.len() + 1;
            let mut line = format!("{n}. {}", field(&step, "label")?);
            let exception = field(&step, "exception")?;
            if !trim(&exception).is_empty() {
                line.push_str(" — ");
                line.push_str(&exception);
            } else if !step.get_item("done")?.is_truthy()? {
                return Err(incomplete()?);
            } else if let Some(doc) = step.get_item("document")?.extract::<Option<String>>()? {
                files.push((n, doc));
            }
            lines.push(line);
        }
        Ok(Self {
            header,
            lines,
            files,
            documents: documents(note)?,
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn member(
        &mut self,
        index: usize,
        name: &str,
        written: usize,
        size: usize,
        limit: usize,
        error: &Obj<'_>,
    ) -> PyResult<String> {
        if written.saturating_add(size) > limit {
            return Err(fail(error, 413, "size", "пакет больше 64 МиБ")?);
        }
        let line = index
            .checked_sub(1)
            .and_then(|i| self.lines.get_mut(i))
            .ok_or_else(|| pyo3::exceptions::PyIndexError::new_err(index))?;
        let safe = name.replace(|c: char| c <= '\x1f' || "\\/:*?\"<>|".contains(c), "_");
        let file = format!("{index}-{safe}");
        line.push_str(" — ");
        line.push_str(&file);
        Ok(file)
    }

    fn checklist<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let mut result = format!("\u{feff}{}", self.header.join("\n"));
        for line in &self.lines {
            result.push('\n');
            result.push_str(line);
        }
        PyBytes::new(py, result.as_bytes())
    }

    fn verify(&self, records: &WorkRecords, item: &Obj<'_>, document: &Obj<'_>) -> PyResult<()> {
        records.recheck(&field(item, "id")?, &item.get_item("revision")?, false)?;
        for id in &self.documents {
            document.call1((records.uid, id))?;
        }
        Ok(())
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkPackage>()?;
    m.add_function(wrap_pyfunction!(work_query, m)?)?;
    m.add_function(wrap_pyfunction!(work_brief, m)?)?;
    m.add_function(wrap_pyfunction!(work_evidence, m)?)?;
    Ok(())
}
