//! Личные напоминания, объединение повторных обходов и атомарная запись дневной сводки.
use crate::agent_json::json_encode;
use crate::sqlite::{Db, Obj, write_in};
use crate::work_items::{Dict, SELECT, WorkRecords, field, folded};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashSet};

const HISTORY: &str =
    "SELECT body_enc FROM work_digests WHERE item_id=? ORDER BY day DESC LIMIT 31";

#[pyfunction]
fn work_digests<'py>(py: Python<'py>, work: &WorkRecords, id: &str) -> PyResult<Vec<Obj<'py>>> {
    work.monitor_revision(py, id)?;
    work.db
        .bind(py)
        .run(HISTORY, (id,))?
        .try_iter()?
        .map(|row| work.decode.bind(py).call1((row?.get_item(0)?,)))
        .collect()
}

fn merge<'py>(
    work: &WorkRecords,
    item: &Obj<'py>,
    day: &str,
    pages: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = item.py();
    let mut seen = HashSet::new();
    let mut current = BTreeSet::new();
    let mut stories = PyList::empty(py);
    let mut failed = Vec::new();
    let mut first = true;
    let revision = item.get_item("revision")?;
    let rows = work.db.bind(py).run(HISTORY, (item.get_item("id")?,))?;
    for row in rows.try_iter()? {
        let previous = work.decode.bind(py).call1((row?.get_item(0)?,))?;
        if !previous.get_item("revision")?.eq(&revision)? {
            continue;
        }
        let keys: Vec<String> = previous.get_item("seen")?.extract()?;
        if previous.get_item("day")?.eq(day)? {
            first = false;
            stories = previous.get_item("stories")?.cast_into()?;
            current.extend(keys.iter().cloned());
        }
        seen.extend(keys);
    }
    let previous_count = stories.len();
    let term = folded(py, item.get_item("note")?.get_item("match")?.extract()?)?;
    for pair in pages.try_iter()? {
        let (url, page): (Obj<'_>, Obj<'_>) = pair?.extract()?;
        if page.is_none() {
            failed.push(url);
            continue;
        }
        for entry in page.try_iter()? {
            let entry = entry?;
            if !term.is_empty()
                && !folded(
                    py,
                    &format!("{} {}", field(&entry, "title")?, field(&entry, "summary")?),
                )?
                .contains(&term)
            {
                continue;
            }
            // Старые сводки используют json.dumps(sort_keys=True) с пробелами и ASCII-экранированием.
            let json = json_encode(&entry, true, true, true, None, None)?;
            let key = format!("{:x}", Sha256::digest(json.extract::<&str>()?.as_bytes()));
            let unseen = !seen.contains(&key);
            if current.insert(key) && unseen && stories.len() < 50 {
                let story = entry.cast::<PyDict>()?.copy()?;
                story.set_item("source", &url)?;
                stories.append(story)?;
            }
        }
    }
    Ok(
        obj!(py, "revision"=>revision, "day"=>day, "stories"=>&stories, "failed"=>failed,
        "first"=>first, "added"=>stories.len()-previous_count,
        "seen"=>current.into_iter().collect::<Vec<_>>(), "created"=>now.call0()?),
    )
}

#[pyfunction]
pub(crate) fn work_publish<'py>(
    work: &WorkRecords,
    item: &Obj<'py>,
    pages: &Obj<'py>,
    date: &Obj<'py>,
    schedule: &Obj<'py>,
    now: &Obj<'py>,
    encode: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = item.py();
    let db = work.db.bind(py);
    let id = field(item, "id")?;
    let day: String = date.call_method0("isoformat")?.extract()?;
    let result = merge(work, item, &day, pages, now)?;
    let mut at = schedule.call(
        (work.uid, item.get_item("note")?.get_item("hour")?),
        Some(&obj!(py, "tomorrow"=>true)),
    )?;
    if result.as_any().get_item("failed")?.is_truthy()? {
        let retry = now.call0()?.add(3600)?;
        if retry.lt(&at)? {
            at = retry;
        }
    }
    let cutoff = date
        .sub(py.import("datetime")?.getattr("timedelta")?.call1((30,))?)?
        .call_method0("isoformat")?;
    write_in(db, true, || {
        work.recheck(&id, &item.get_item("revision")?, true)?;
        db.run(
            "INSERT OR REPLACE INTO work_digests(item_id,day,created,body_enc) VALUES(?,?,?,?)",
            (&id, day, now.call0()?, encode.call1((&result,))?),
        )?;
        db.run(
            "DELETE FROM work_digests WHERE item_id=? AND day<?",
            (&id, cutoff),
        )?;
        db.run("UPDATE work_items SET next_run=? WHERE id=?", (at, id))?;
        Ok(())
    })?;
    Ok(result)
}

#[pyfunction]
pub(super) fn work_reminders<'py>(
    db: &Obj<'py>,
    local_now: &Obj<'py>,
    decode: &Obj<'py>,
    check: &Obj<'py>,
    notify: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    let py = db.py();
    let rows = db.all(
        &format!(
            "{SELECT} JOIN users u ON u.id=w.user_id
         WHERE u.disabled=0 AND w.active=1 AND w.reminder IS NOT NULL"
        ),
        (),
    )?;
    let pending = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        let uid = row.get_item("user_id")?;
        let date = local_now.call1((&uid,))?.call_method0("date")?;
        let today = date.call_method0("isoformat")?;
        if row.get_item("reminder")?.gt(&today)? {
            continue;
        }
        let stamp = (|| -> PyResult<Option<&str>> {
            let due = decode
                .call1((row.get_item("body_enc")?,))?
                .get_item("day")?;
            let stamp = if today.gt(&due)? && row.get_item("kind")?.eq("task")? {
                "late"
            } else if today.ge(&due)? {
                "due"
            } else {
                "before"
            };
            if row.get_item("notified")?.eq(stamp)? {
                return Ok(None);
            }
            check.call1((&uid,))?;
            Ok(Some(stamp))
        })();
        let stamp = match stamp {
            Err(err) if err.matches(py, error)? => continue,
            other => match other? {
                Some(stamp) => stamp,
                None => continue,
            },
        };
        let id = row.get_item("id")?;
        db.run("UPDATE work_items SET notified=? WHERE id=?", (stamp, &id))?;
        let single = !pending.contains(&uid)?;
        pending.set_item(uid, single.then_some(id))?;
    }
    for (uid, id) in pending.iter() {
        notify.call1((uid, id))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn work_due<'py>(db: &Obj<'py>, now: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all(
        "SELECT w.id,w.user_id,w.revision FROM work_items w JOIN users u ON u.id=w.user_id
        WHERE u.disabled=0 AND w.next_run<=? ORDER BY w.next_run LIMIT 10",
        (now,),
    )
}

#[pyfunction]
pub(crate) fn work_retry(db: &Obj<'_>, id: &str, revision: i64, now: &Obj<'_>) -> PyResult<()> {
    db.run(
        "UPDATE work_items SET next_run=? WHERE id=? AND revision=? AND next_run<=?",
        (now.call0()?.add(3600)?, id, revision, now.call0()?),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn work_next_time<'py>(now: &Obj<'py>, hour: u8, tomorrow: bool) -> PyResult<Obj<'py>> {
    let py = now.py();
    let mut at = now.call_method(
        "replace",
        (),
        Some(&obj!(py, "hour"=>hour, "minute"=>0, "second"=>0, "microsecond"=>0)),
    )?;
    if tomorrow || at.le(now)? {
        at = at.add(py.import("datetime")?.getattr("timedelta")?.call1((1,))?)?;
    }
    at.call_method0("timestamp")
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(work_digests, m)?)?;
    m.add_function(wrap_pyfunction!(work_publish, m)?)?;
    m.add_function(wrap_pyfunction!(work_reminders, m)?)?;
    m.add_function(wrap_pyfunction!(work_due, m)?)?;
    m.add_function(wrap_pyfunction!(work_retry, m)?)?;
    m.add_function(wrap_pyfunction!(work_next_time, m)?)?;
    Ok(())
}
