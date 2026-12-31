//! Установка умолчаний и запись библиотек ролей и навыков в текущей транзакции.
use crate::chat_library::{library_role_defaults, library_skill_defaults};
use crate::dialog_library::{
    library_defaults_query, library_position, library_prior_buttons, library_role_create,
    library_skill_write,
};
use crate::personas::{role_copies, skill_defaults, skill_extension, skill_legacy, skill_rows};
use crate::project_commands::{builtin_button_sets, role_bindings, skill_bindings, skill_reorder};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn room<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    skills: bool,
    default: bool,
    maximum: usize,
) -> PyResult<(usize, Obj<'py>)> {
    let (sql, args) = library_position(owner.clone(), skills, default);
    let row = db.one(&sql, args)?;
    Ok((
        maximum.saturating_sub(row.get_item(0)?.extract()?),
        row.get_item(1)?,
    ))
}

fn ids<'py>(new_id: &Obj<'py>, count: usize) -> PyResult<List<'py>> {
    let ids = PyList::empty(new_id.py());
    for _ in 0..count {
        ids.append(new_id.call0()?)?;
    }
    Ok(ids)
}

fn origins<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    skills: bool,
    refill: bool,
) -> PyResult<Bound<'py, PySet>> {
    let have = PySet::empty(db.py())?;
    if refill {
        let table = if skills { "skills" } else { "chat_roles" };
        let rows = db.run(
            &format!("SELECT origin FROM {table} WHERE user_id = ? AND origin IS NOT NULL"),
            (uid,),
        )?;
        for row in rows.try_iter()? {
            have.add(row?.get_item(0)?)?;
        }
    }
    Ok(have)
}

#[pyfunction]
pub(super) fn library_seed_roles<'py>(
    db: &Obj<'py>,
    key: &str,
    builtin: &Bound<'py, PyDict>,
    now: &Obj<'py>,
) -> PyResult<Option<usize>> {
    if !db
        .one("SELECT 1 FROM settings WHERE key = ?", (key,))?
        .is_none()
    {
        return Ok(None);
    }
    let rows = library_role_defaults(builtin, &now.call0()?)?;
    db.batch(
        "INSERT INTO role_defaults(lang, name, text, position, builtin, created, updated) \
              VALUES (?, ?, ?, ?, ?, ?, ?)",
        &rows,
    )?;
    db.run("INSERT INTO settings(key, value) VALUES (?, '1')", (key,))?;
    Ok(Some(rows.len()))
}

#[pyfunction]
pub(super) fn library_install_roles<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    lang: &str,
    refill: bool,
    maximum: usize,
    new_id: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<usize>> {
    if !refill {
        let row = db.one("SELECT roles_seeded FROM users WHERE id = ?", (uid,))?;
        if row.is_none() || !row.get_item("roles_seeded")?.is_none() {
            return Ok(None);
        }
    }
    let skip = origins(db, uid, false, refill)?;
    let (limit, position) = room(db, uid, false, false, maximum)?;
    let stamp = now.call0()?;
    let rows = db.run(
        "SELECT id, name, text FROM role_defaults WHERE lang = ? ORDER BY position, id",
        (lang,),
    )?;
    let copies = role_copies(&rows, &skip, limit as isize)?;
    let values = role_bindings(
        &copies,
        &ids(new_id, copies.len())?,
        uid,
        position.extract()?,
        &stamp,
    )?;
    db.batch(
        "INSERT INTO chat_roles(id, user_id, name, text, position, origin, created, updated) \
              VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        values,
    )?;
    db.run(
        "UPDATE users SET roles_seeded = ? WHERE id = ? AND roles_seeded IS NULL",
        (stamp, uid),
    )?;
    Ok(Some(copies.len()))
}

#[pyfunction]
pub(super) fn library_insert_role<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    lang: &Obj<'py>,
    fields: Pair<'py>,
    maximum: usize,
    new_id: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let default = uid.is_none();
    let (limit, position) = room(
        db,
        if default { lang } else { uid },
        false,
        default,
        maximum,
    )?;
    if limit == 0 {
        return Ok(None);
    }
    let id = if default {
        lang.clone()
    } else {
        new_id.call0()?
    };
    let (name, text) = fields;
    let query = library_role_create(uid, &id, &name, &text, &position, &now.call0()?)?;
    let cursor = db.call_method1("execute", query.cast_into::<PyTuple>()?)?;
    Ok(Some(if default {
        cursor.getattr("lastrowid")?
    } else {
        id
    }))
}

#[pyfunction]
pub(super) fn library_insert_skill<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    maximum: usize,
    new_id: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let default = uid.is_none();
    let owner = if default {
        body.getattr("lang")?
    } else {
        uid.clone()
    };
    let (limit, position) = room(db, &owner, true, default, maximum)?;
    if limit == 0 {
        return Ok(None);
    }
    let (id, stamp) = if default {
        (uid.clone(), uid.clone())
    } else {
        (new_id.call0()?, now.call0()?)
    };
    let (sql, args) = library_skill_write(body, &id, uid, &position, &stamp)?;
    let cursor = db.run(sql, args)?;
    Ok(Some(if default {
        cursor.getattr("lastrowid")?
    } else {
        id
    }))
}

#[pyfunction]
pub(super) fn library_apply_order<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ids: &List<'py>,
) -> PyResult<bool> {
    let own = db.run("SELECT id FROM skills WHERE user_id = ?", (uid,))?;
    let Some(updates) = skill_reorder(uid, ids, &own)? else {
        return Ok(false);
    };
    db.batch(
        "UPDATE skills SET position = ? WHERE id = ? AND user_id = ?",
        updates,
    )?;
    Ok(true)
}

fn append<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    rows: &List<'py>,
    maximum: usize,
    new_id: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<usize> {
    let (limit, position) = room(db, uid, true, false, maximum)?;
    let rows = rows.get_slice(0, rows.len().min(limit));
    let stamp = now.call0()?;
    let values = skill_bindings(
        &rows,
        &ids(new_id, rows.len())?,
        uid,
        position.extract()?,
        &stamp,
    )?;
    db.batch(
        "INSERT INTO skills(id, user_id, origin, name, description, text, scope, quick, parts, \
              position, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        values,
    )?;
    Ok(rows.len())
}

fn defaults<'py>(
    db: &Obj<'py>,
    lang: &Obj<'py>,
    skip: &Obj<'py>,
    quick: bool,
    names: &Obj<'py>,
    only: &Obj<'py>,
) -> PyResult<List<'py>> {
    let rows = db.run(
        "SELECT * FROM skill_defaults WHERE lang = ? ORDER BY position, id",
        (lang,),
    )?;
    skill_defaults(&rows, skip, quick, names, only)
}

fn buttons<'py>(
    db: &Obj<'py>,
    lang: &Obj<'py>,
    rows: &List<'py>,
    keys: Vec<String>,
) -> PyResult<List<'py>> {
    let (origins, names) = library_prior_buttons(rows)?;
    defaults(
        db,
        lang,
        &origins,
        true,
        &names,
        PyList::new(db.py(), keys)?.as_any(),
    )
}

#[pyfunction]
pub(super) fn library_seed_skills<'py>(
    db: &Obj<'py>,
    key: &str,
    catalog: Triple<'py>,
    batches: &Obj<'py>,
    maximum: usize,
    new_id: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<usize>> {
    let py = db.py();
    let (langs, builtin, record) = catalog;
    let row = db.one("SELECT value FROM settings WHERE key = ?", (key,))?;
    let version = if row.is_none() {
        None
    } else {
        row.get_item(0)?.extract::<Option<String>>()?
    };
    if !matches!(version.as_deref(), None | Some("1" | "2" | "3")) {
        return Ok(None);
    }
    let keys = if version.as_deref() == Some("1") {
        batches.get_item(1)?.add(batches.get_item(2)?)?
    } else {
        batches.get_item(2)?
    };
    let mut added = 0;
    for lang in langs.try_iter()? {
        let lang = lang?;
        let existing = if version.is_some() {
            let (sql, args) = library_defaults_query(lang.clone(), true);
            skill_rows(&db.run(&sql, args)?, true, true)?.into_any()
        } else {
            py.None().into_bound(py)
        };
        let rows =
            library_skill_defaults(&lang, &builtin.get_item(&lang)?, &existing, &keys, maximum)?;
        db.batch("INSERT INTO skill_defaults(builtin, lang, name, description, text, scope, quick, parts, \
                  position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",&rows)?;
        added += rows.len();
    }
    if let Some(version) = version {
        let (original, titles) =
            builtin_button_sets(builtin.cast::<PyDict>()?, &batches.get_item(0)?)?;
        let users = db.run(
            "SELECT id, code_quick_actions IS NOT NULL FROM users WHERE skills_seeded IS NOT NULL",
            (),
        )?;
        for user in users.try_iter()? {
            let user = user?;
            let uid = user.get_item(0)?;
            let legacy = user.get_item(1)?.is_truthy()?;
            let rows = PyList::empty(py);
            let current = db.run(
                "SELECT origin, name, description, text, scope, quick, parts \
                                FROM skills WHERE user_id = ? ORDER BY position, id",
                (&uid,),
            )?;
            for row in current.try_iter()? {
                rows.append(record.call_method1("_make", (row?,))?)?;
            }
            if let Some((lang, keys)) = skill_extension(
                &rows,
                &version,
                legacy,
                &original,
                &titles,
                batches.extract()?,
            )? {
                let extra = buttons(db, &lang.into_pyobject(py)?.into_any(), &rows, keys)?;
                append(db, &uid, &extra, maximum, new_id, now)?;
            }
        }
    }
    db.run(
        "INSERT OR REPLACE INTO settings(key, value) VALUES (?, '4')",
        (key,),
    )?;
    Ok(Some(added))
}

#[pyfunction]
pub(super) fn library_install_skills<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    lang: &Obj<'py>,
    refill: bool,
    legacy: Triple<'py>,
    maximum: usize,
    stamps: Pair<'py>,
) -> PyResult<Option<(usize, Option<usize>)>> {
    let py = db.py();
    let (new_id, now) = stamps;
    let user = db.one(
        "SELECT skills_seeded, CASE WHEN skills_seeded IS NULL THEN code_quick_actions END AS code_quick_actions FROM users WHERE id = ?",
        (uid,),
    )?;
    let seeded = user.is_none() || !user.get_item("skills_seeded")?.is_none();
    if seeded && !refill {
        return Ok(None);
    }
    let skip = origins(db, uid, true, seeded)?;
    let none = py.None().into_bound(py);
    if seeded {
        let rows = defaults(db, lang, &skip, true, &skip, &none)?;
        return Ok(Some((
            append(db, uid, &rows, maximum, &new_id, &now)?,
            None,
        )));
    }
    let saved = user.get_item("code_quick_actions")?;
    let (decode, actions, batches) = legacy;
    let prior = if saved.is_none() {
        PyList::empty(py)
    } else {
        decode.call1((&saved,))?.cast_into::<PyList>()?
    };
    let (rows, keys) = skill_legacy(&prior, actions.cast::<PyList>()?, batches.extract()?)?;
    let moved = rows.len();
    if !keys.is_empty() {
        rows.call_method1("extend", (buttons(db, lang, &rows, keys)?,))?;
    }
    rows.call_method1(
        "extend",
        (defaults(db, lang, &skip, saved.is_none(), &skip, &none)?,),
    )?;
    let added = append(db, uid, &rows, maximum, &new_id, &now)?;
    db.run(
        "UPDATE users SET skills_seeded = ? WHERE id = ?",
        (now.call0()?, uid),
    )?;
    Ok(Some((added, Some(moved.min(added)))))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_seed_roles, m)?)?;
    m.add_function(wrap_pyfunction!(library_install_roles, m)?)?;
    m.add_function(wrap_pyfunction!(library_insert_role, m)?)?;
    m.add_function(wrap_pyfunction!(library_insert_skill, m)?)?;
    m.add_function(wrap_pyfunction!(library_apply_order, m)?)?;
    m.add_function(wrap_pyfunction!(library_seed_skills, m)?)?;
    m.add_function(wrap_pyfunction!(library_install_skills, m)?)?;
    Ok(())
}
