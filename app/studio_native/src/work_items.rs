//! Рабочие записи. Одна учётка на запрос, срок доступа проверяется при каждом чтении.
use crate::agent_json::event_json;
use crate::sqlite::{Db, Obj, write_in};
use crate::text::trim;
use crate::web_requests::web_page_target;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

pub(super) type Dict<'py> = Bound<'py, PyDict>;

pub(super) const SELECT: &str = "SELECT w.*, v.body_enc FROM work_items w JOIN work_versions v
            ON v.item_id=w.id AND v.revision=w.revision ";
const VISIBLE: &str = "(w.user_id=:uid OR (w.shared=1 AND w.project_id IN (
    SELECT p.id FROM chat_projects p JOIN users u ON u.id=p.user_id
    JOIN chat_project_members g ON g.project_id=p.id
    WHERE p.user_id=w.user_id AND p.inbox=0 AND u.disabled=0 AND g.user_id=:uid
    AND (g.expires IS NULL OR g.expires>:now))))";

pub(super) fn fail(error: &Obj<'_>, status: u16, code: &str, message: &str) -> PyResult<PyErr> {
    let detail = obj!(error.py(), "code"=>code, "message"=>message);
    Ok(PyErr::from_value(error.call1((status, detail))?))
}

pub(super) fn folded(py: Python<'_>, s: &str) -> PyResult<String> {
    // Полный casefold Unicode, в том числе раскрытие нескольких букв из одной.
    let s = PyString::new(py, trim(s)).call_method0("casefold")?;
    Ok(s.extract::<&str>()?.replace('ё', "е"))
}

pub(super) fn field(row: &Obj<'_>, name: &str) -> PyResult<String> {
    row.get_item(name)?.extract()
}

pub(super) fn content(row: &Obj<'_>, names: &[&str]) -> PyResult<String> {
    let mut text = String::new();
    for key in names {
        if !text.is_empty() {
            text.push('\n');
        }
        text.push_str(row.get_item(*key)?.extract()?);
    }
    folded(row.py(), &text)
}

#[pyfunction]
fn work_validate(note: &Obj<'_>) -> PyResult<()> {
    let invalid = |key| Err(PyValueError::new_err(key));
    if trim(note.getattr("title")?.extract()?).is_empty() {
        return invalid("title");
    }
    let steps = note.getattr("steps")?;
    for step in steps.try_iter()? {
        if trim(step?.getattr("label")?.extract()?).is_empty() {
            return invalid("title");
        }
    }
    let day = note.getattr("day")?;
    if !note.getattr("remind_before")?.is_none() && (day.is_none() || day.getattr("year")?.lt(2)?) {
        return invalid("day");
    }
    let kind = note.getattr("kind")?;
    if kind.eq("rule")? && (note.getattr("trigger")?.is_none() || steps.is_empty()?) {
        return invalid("rule");
    }
    let sources = note.getattr("sources")?;
    let has_sources = !sources.is_empty()? || note.getattr("search_topic")?.is_truthy()?;
    if kind.eq("monitor")? != has_sources {
        return invalid("sources");
    }
    for source in sources.try_iter()? {
        web_page_target(note.py(), source?.extract()?)?;
    }
    Ok(())
}

pub(super) fn documents(note: &Obj<'_>) -> PyResult<BTreeSet<String>> {
    let mut ids = BTreeSet::new();
    for step in note.get_item("steps")?.try_iter()? {
        let step = step?;
        if let Some(doc) = step.get_item("document")?.extract::<Option<String>>()? {
            if trim(step.get_item("exception")?.extract()?).is_empty() {
                ids.insert(doc);
            }
        }
    }
    if let Some(doc) = note.get_item("material")?.extract::<Option<String>>()? {
        ids.insert(doc);
    }
    Ok(ids)
}

#[pyclass(frozen)]
pub(super) struct WorkRecords {
    pub(super) uid: i64,
    pub(super) db: Py<PyAny>,
    now: Py<PyAny>,
    pub(super) decode: Py<PyAny>,
    pub(super) error: Py<PyAny>,
}

impl WorkRecords {
    fn gone(&self, py: Python<'_>) -> PyResult<PyErr> {
        fail(self.error.bind(py), 404, "gone", "запись недоступна")
    }

    fn changed(&self, py: Python<'_>) -> PyResult<PyErr> {
        fail(
            self.error.bind(py),
            409,
            "changed",
            "запись изменилась, откройте её заново",
        )
    }

    pub(super) fn visible<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        self.db.bind(py).run(
            &format!("{SELECT}WHERE {VISIBLE} ORDER BY w.changed DESC, w.id"),
            obj!(py, "uid"=>self.uid, "now"=>self.now.call0(py)?),
        )
    }

    pub(super) fn get<'py>(&self, py: Python<'py>, id: &str, owner: bool) -> PyResult<Obj<'py>> {
        let row = self.db.bind(py).one(
            &format!("{SELECT}WHERE w.id=:id AND {VISIBLE}"),
            obj!(py, "id"=>id, "uid"=>self.uid, "now"=>self.now.call0(py)?),
        )?;
        if row.is_none() || owner && !row.get_item("user_id")?.eq(self.uid)? {
            return Err(self.gone(py)?);
        }
        Ok(row)
    }

    pub(super) fn view<'py>(&self, row: &Obj<'py>, full: bool) -> PyResult<Dict<'py>> {
        let py = row.py();
        let mut note = self.decode.bind(py).call1((row.get_item("body_enc")?,))?;
        if !full {
            let fields = PyDict::new(py);
            for name in [
                "kind", "title", "people", "place", "day", "audience", "status",
            ] {
                fields.set_item(name, note.get_item(name)?)?;
            }
            note = fields.into_any();
        }
        let pid = row.get_item("project_id")?;
        Ok(
            obj!(py, "id"=>row.get_item("id")?, "revision"=>row.get_item("revision")?,
            "project_id"=>&pid, "shared"=>row.get_item("shared")?.is_truthy()? && pid.is_truthy()?,
            "owner"=>row.get_item("user_id")?.eq(self.uid)?, "changed"=>row.get_item("changed")?,
            "note"=>note),
        )
    }

    pub(super) fn rules<'py>(
        &self,
        note: &Obj<'py>,
        pid: &Obj<'py>,
        first: bool,
    ) -> PyResult<Vec<Obj<'py>>> {
        let py = note.py();
        let haystack = content(note, &["title", "text", "people", "place"])?;
        let rows = self.db.bind(py).run(
            &format!("{SELECT}WHERE w.user_id=? AND w.kind='rule' AND w.active=1"),
            (self.uid,),
        )?;
        let mut found = Vec::new();
        for row in rows.try_iter()? {
            let row = row?;
            let project = row.get_item("project_id")?;
            if !project.is_none() && !project.eq(pid)? {
                continue;
            }
            let rule = self.decode.bind(py).call1((row.get_item("body_enc")?,))?;
            if rule.get_item("trigger")?.eq(note.get_item("kind")?)?
                && haystack.contains(&folded(py, rule.get_item("match")?.extract()?)?)
            {
                found.push(rule);
                if first {
                    break;
                }
            }
        }
        Ok(found)
    }
}

#[pymethods]
impl WorkRecords {
    #[new]
    pub(super) fn new(
        db: Py<PyAny>,
        uid: i64,
        now: Py<PyAny>,
        decode: Py<PyAny>,
        error: Py<PyAny>,
    ) -> Self {
        Self {
            db,
            uid,
            now,
            decode,
            error,
        }
    }

    fn catalogue<'py>(&self, py: Python<'py>) -> PyResult<Vec<Dict<'py>>> {
        self.visible(py)?
            .try_iter()?
            .map(|row| self.view(&row?, false))
            .collect()
    }

    #[pyo3(signature=(id, *, history=false, monitor=false))]
    pub(crate) fn item<'py>(
        &self,
        py: Python<'py>,
        id: &str,
        history: bool,
        monitor: bool,
    ) -> PyResult<Dict<'py>> {
        let row = self.get(py, id, monitor)?;
        if monitor && !row.get_item("kind")?.eq("monitor")? {
            return Err(self.gone(py)?);
        }
        let item = self.view(&row, true)?;
        if history && row.get_item("user_id")?.eq(self.uid)? {
            let versions = PyList::empty(py);
            for row in self.db.bind(py).run(
                "SELECT revision,created FROM work_versions WHERE item_id=? ORDER BY revision DESC",
                (id,))?.try_iter()? {
                let row = row?;
                versions.append(obj!(py, "revision"=>row.get_item(0)?, "created"=>row.get_item(1)?))?;
            }
            item.set_item("history", versions)?;
        }
        Ok(item)
    }

    fn version<'py>(&self, py: Python<'py>, id: &str, revision: &Obj<'py>) -> PyResult<Obj<'py>> {
        self.get(py, id, true)?;
        let row = self.db.bind(py).one(
            "SELECT body_enc FROM work_versions WHERE item_id=? AND revision=?",
            (id, revision),
        )?;
        if row.is_none() {
            return Err(self.gone(py)?);
        }
        self.decode.bind(py).call1((row.get_item(0)?,))
    }

    fn remove(&self, id: &str, revision: &Obj<'_>, check: &Obj<'_>) -> PyResult<()> {
        let py = revision.py();
        self.get(py, id, true)?;
        check.call1((self.uid,))?;
        if self
            .db
            .bind(py)
            .run(
                "DELETE FROM work_items WHERE id=? AND user_id=? AND revision=?",
                (id, self.uid, revision),
            )?
            .getattr("rowcount")?
            .eq(0)?
        {
            return Err(self.changed(py)?);
        }
        Ok(())
    }

    pub(super) fn monitor_revision<'py>(&self, py: Python<'py>, id: &str) -> PyResult<Obj<'py>> {
        let row = self.get(py, id, true)?;
        if !row.get_item("kind")?.eq("monitor")? {
            return Err(self.gone(py)?);
        }
        row.get_item("revision")
    }

    #[pyo3(signature=(id, revision, *, monitor=false))]
    pub(super) fn recheck(&self, id: &str, revision: &Obj<'_>, monitor: bool) -> PyResult<()> {
        let py = revision.py();
        let current = if monitor {
            self.monitor_revision(py, id)?
        } else {
            self.get(py, id, false)?.get_item("revision")?
        };
        if !current.eq(revision)? {
            return Err(self.changed(py)?);
        }
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature=(body, projects, document, schedule, encode, check, notify, *, id=None, event=None))]
    pub(super) fn save<'py>(
        &self,
        body: &Obj<'py>,
        projects: &Obj<'py>,
        document: &Obj<'py>,
        schedule: &Obj<'py>,
        encode: &Obj<'py>,
        check: &Obj<'py>,
        notify: &Obj<'py>,
        id: Option<&str>,
        event: Option<(String, String)>,
    ) -> PyResult<Dict<'py>> {
        let py = body.py();
        let db = self.db.bind(py);
        let error = self.error.bind(py);
        let uid = self.uid;
        let model = body.getattr("note")?;
        let kind: String = model.getattr("kind")?.extract()?;
        let private = matches!(kind.as_str(), "monitor" | "rule");
        let note = model.call_method("model_dump", (), Some(&obj!(py, "mode"=>"json")))?;
        let event_key = if let Some((source, external)) = event {
            if private {
                return Err(fail(
                    error,
                    422,
                    "event",
                    "этот вид записи нельзя импортировать",
                )?);
            }
            let json = event_json(PyList::new(py, [source, external])?.as_any())?;
            Some(format!("{:x}", Sha256::digest(json.as_bytes())))
        } else {
            None
        };
        let old = if let Some(key) = &event_key {
            let row = db.one(
                &format!("{SELECT}WHERE w.user_id=? AND w.event_key=?"),
                (uid, key),
            )?;
            if !row.is_none()
                && self
                    .decode
                    .bind(py)
                    .call1((row.get_item("body_enc")?,))?
                    .eq(&note)?
            {
                let item = self.view(&row, true)?;
                item.set_item("duplicate", true)?;
                return Ok(item);
            }
            row
        } else if let Some(id) = id {
            self.get(py, id, true)?
        } else {
            py.None().into_bound(py)
        };
        let new = old.is_none();
        let revision = body.getattr("revision")?;
        if (new && !revision.eq(0)?)
            || (!new
                && (!old.get_item("revision")?.eq(&revision)?
                    || !old.get_item("kind")?.eq(&kind)?))
        {
            return Err(self.changed(py)?);
        }
        let (pid, share) = if event_key.is_some() {
            (py.None().into_bound(py), false)
        } else {
            (
                body.getattr("project_id")?,
                body.getattr("share")?.is_truthy()?,
            )
        };
        if !pid.is_none() {
            let project = projects.call_method1("access", (uid, &pid))?;
            if share
                && (!projects.call_method1("owned", (uid, &pid))?.is_truthy()?
                    || project.get_item("inbox")?.is_truthy()?)
            {
                return Err(fail(
                    error,
                    403,
                    "owner",
                    "публиковать может только владелец проекта",
                )?);
            }
        }
        let active = note.get_item("status")?.eq("active")?;
        if share && (pid.is_none() || (!active && !note.get_item("status")?.eq("done")?) || private)
        {
            return Err(fail(
                error,
                422,
                "publish",
                "проверьте проект и статус публикации",
            )?);
        }
        for doc in documents(&note)? {
            document.call1((uid, doc))?;
        }
        let suggestions = active && !self.rules(&note, &pid, true)?.is_empty();
        let now = self.now.bind(py).call0()?;
        let reminder = if active && !note.get_item("remind_before")?.is_none() {
            let days = py
                .import("datetime")?
                .getattr("timedelta")?
                .call1((note.get_item("remind_before")?,))?;
            Some(model.getattr("day")?.sub(days)?.call_method0("isoformat")?)
        } else {
            None
        };
        let next = if active && kind == "monitor" {
            Some(schedule.call1((uid, note.get_item("hour")?))?)
        } else {
            None
        };
        let id = if new {
            py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?
        } else {
            old.get_item("id")?
        };
        let rev = revision.add(1)?;
        let sealed = encode.call1((note,))?;
        check.call1((uid,))?;
        write_in(db, true, || {
            if new
                && db
                    .one("SELECT count(*) FROM work_items WHERE user_id=?", (uid,))?
                    .get_item(0)?
                    .ge(1000)?
            {
                return Err(fail(
                    error,
                    409,
                    "quota",
                    "достигнут предел рабочих записей",
                )?);
            }
            if next.as_ref().is_some_and(|at| !at.is_none()) && db.one(
                "SELECT count(*) FROM work_items WHERE user_id=? AND next_run IS NOT NULL AND id<>?",
                (uid, &id))?.get_item(0)?.ge(10)? {
                return Err(fail(error, 409, "quota", "доступно до десяти подписок")?);
            }
            if new {
                db.run("INSERT INTO work_items(id,user_id,project_id,shared,kind,revision,changed,active,
                    event_key,reminder,next_run) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (&id, uid, &pid, share, &kind, &rev, &now, active, &event_key, &reminder, &next))?;
            } else {
                let changed = db.run("UPDATE work_items SET revision=?,changed=?,project_id=?,shared=?,
                    active=?,notified=CASE WHEN reminder IS ? THEN notified END,reminder=?,next_run=?
                    WHERE id=? AND user_id=? AND revision=?",
                    (&rev, &now, &pid, share, active, &reminder, &reminder, &next, &id, uid, &revision))?;
                if changed.getattr("rowcount")?.eq(0)? {
                    return Err(self.changed(py)?);
                }
            }
            db.run(
                "INSERT INTO work_versions(item_id,revision,created,body_enc) VALUES (?,?,?,?)",
                (&id, rev, now.clone(), sealed),
            )?;
            Ok(())
        })?;
        if share {
            let members = db.all(
                "SELECT user_id FROM chat_project_members
                WHERE project_id=? AND (expires IS NULL OR expires>?)",
                (pid, now),
            )?;
            for member in members.try_iter()? {
                notify.call1((member?.get_item(0)?, &id))?;
            }
        }
        let item = self.item(py, id.extract()?, false, false)?;
        item.set_item("suggestions", suggestions)?;
        if event_key.is_some() {
            if suggestions || new && matches!(kind.as_str(), "meeting" | "trip" | "task") {
                notify.call1((uid, id))?;
            }
            item.set_item("duplicate", false)?;
        }
        Ok(item)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkRecords>()?;
    m.add_function(wrap_pyfunction!(work_validate, m)?)?;
    Ok(())
}
