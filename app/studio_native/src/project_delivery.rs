//! Локальный APK, выдача файлов проекта и кэш просмотра открытой сессии.
use crate::{
    agent_feed::expire_agent_previews,
    agent_files::{project_image_mime, project_upload_part},
    agent_json::{decode_str, default_json},
    digests::sized_digest,
    event_feed::{preview_directory, preview_fragment},
    file_blocks::project_ancestor_path,
    share_folders::project_link_card,
    sqlite::{Db, Obj},
    version_data::android_manifest,
};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::fs::File;
use std::io::Read;
use std::path::PathBuf;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;

#[pyfunction]
fn agent_apk_release(
    py: Python<'_>,
    path: PathBuf,
    manifest: PathBuf,
    size: u64,
) -> PyResult<Option<Obj<'_>>> {
    if !(1..=128 << 20).contains(&size) {
        return Ok(None);
    }
    let text = py.detach(|| -> std::io::Result<String> {
        let mut text = String::new();
        File::open(manifest)?.take(2049).read_to_string(&mut text)?;
        Ok(text)
    })?;
    if text.len() > 2048 {
        return Ok(None);
    }
    let data = decode_str(py, &text)?;
    if !android_manifest(&data, size) {
        return Ok(None);
    }
    let Some(actual) = py.detach(|| sized_digest(path, size))? else {
        return Ok(None);
    };
    Ok(data.get_item("sha256")?.eq(actual)?.then_some(data))
}

#[pyfunction]
pub(super) fn project_upload_options<'py>(headers: &Obj<'py>, size: u64) -> PyResult<Dict<'py>> {
    let py = headers.py();
    let replace = headers.call_method1("get", ("x-studio-replace",))?;
    let (parts, timeout) = if headers.contains("x-studio-transfer")? {
        let transfer = headers.get_item("x-studio-transfer")?;
        let range = headers.call_method1("get", ("content-range", ""))?;
        project_upload_part(py, transfer.extract()?, range.extract()?, size, &replace)?
    } else {
        (PyDict::new(py), None)
    };
    parts.set_item("replace", replace.eq("1")?)?;
    parts.set_item("reply_timeout", timeout)?;
    Ok(parts)
}

#[pyfunction]
pub(super) fn project_verified_image<'py>(
    raw: &Obj<'py>,
    maximum: Option<usize>,
    opener: &Obj<'py>,
    buffer: &Obj<'py>,
) -> PyResult<Option<&'static str>> {
    if let Some(max) = maximum {
        if raw.len()? > max {
            return Err(PyOverflowError::new_err("bytes"));
        }
    }
    let image = opener.call1((buffer.call1((raw,))?,))?;
    let result = (|| {
        let mime = match project_image_mime(
            &image.getattr("format")?,
            image.getattr("width")?.extract()?,
            image.getattr("height")?.extract()?,
        ) {
            Ok(mime) => mime,
            Err(e) if e.is_instance_of::<PyValueError>(raw.py()) => return Ok(None),
            Err(e) => return Err(e),
        };
        image.call_method0("verify")?;
        Ok(Some(mime))
    })();
    image.call_method0("close")?;
    result
}

#[pyfunction]
pub(super) fn project_pdf_info<'py>(
    raw: &Obj<'py>,
    count: &Obj<'py>,
) -> PyResult<Option<Tuple<'py>>> {
    if !raw.extract::<&[u8]>()?.starts_with(b"%PDF-") {
        return Ok(None);
    }
    (raw, count.call1((raw,))?)
        .into_pyobject(raw.py())
        .map(Some)
}

#[pyfunction]
fn preview_relative_images<'py>(
    fragment: &Obj<'py>,
    source: &str,
    project_dir: &str,
    path_max: usize,
    factory: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = fragment.py();
    let Some(directory) = preview_directory(py, source, project_dir)? else {
        return Ok((fragment.clone(), PyDict::new(py).into_any()));
    };
    let parser = factory.call1((directory, path_max))?;
    parser.call_method1("feed", (fragment,))?;
    parser.call_method0("close")?;
    let text = preview_fragment(fragment.extract()?, parser.getattr("tags")?.extract()?)?;
    Ok((
        text.into_pyobject(py)?.into_any(),
        parser.getattr("references")?.call_method0("mapping")?,
    ))
}

#[pyfunction]
fn preview_keep<'py>(
    views: &Dict<'py>,
    scope: (i64, Obj<'py>, i64, Obj<'py>),
    text: &Obj<'py>,
    source: &Obj<'py>,
    external: bool,
    expiry: (Obj<'py>, i64),
    token: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (uid, session, aid, pid) = scope;
    let (now, ttl) = expiry;
    expire_agent_previews(views, now.call0()?.extract()?, None)?;
    let key = token.call1((16,))?;
    views.set_item(
        uid,
        (
            &key,
            session,
            aid,
            pid,
            text,
            source,
            external,
            now.call0()?.add(ttl)?,
        ),
    )?;
    Ok(key)
}

#[pyfunction]
pub(super) fn preview_lookup<'py>(
    views: &Dict<'py>,
    uid: i64,
    scope: &Tuple<'py>,
    now: f64,
) -> PyResult<Option<Obj<'py>>> {
    expire_agent_previews(views, now, None)?;
    if let Some(held) = views.get_item(uid)? {
        if held.is_truthy()? && held.cast::<PyTuple>()?.get_slice(0, 4).eq(scope)? {
            return Ok(Some(held));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn project_recipient_ids<'py>(
    db: &Obj<'py>,
    names: &Obj<'py>,
) -> PyResult<Option<List<'py>>> {
    let result = PyList::empty(db.py());
    if names.is_none() {
        return Ok(Some(result));
    }
    let entries = PyList::empty(db.py());
    for name in names.try_iter()? {
        entries.append(name?)?;
    }
    let rows = db.run(
        "SELECT id FROM users WHERE disabled=0 AND casefold(login) IN (SELECT value FROM json_each(?))",
        (default_json(&entries)?,))?;
    for row in rows.try_iter()? {
        result.append(row?.get_item(0)?)?;
    }
    Ok((!result.is_empty() && result.len() == names.len()?).then_some(result))
}

#[pyfunction]
pub(super) fn project_link_limit<'py>(
    db: &Obj<'py>,
    uid: i64,
    item: &Obj<'py>,
    entries: &Obj<'py>,
    now: &Obj<'py>,
    limit: usize,
) -> PyResult<Option<(Obj<'py>, bool)>> {
    let row = db.one(
        "SELECT f.*, f.id AS item_id FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id \
         WHERE f.id=? AND f.user_id=? AND p.user_id=?", (item,uid,uid))?;
    if row.is_none() {
        return Ok(None);
    }
    entries.call1((row,))?;
    let stamp = now.call0()?;
    db.run("DELETE FROM project_links WHERE expires<=?", (&stamp,))?;
    let count = db
        .one(
            "SELECT count(*) FROM project_links WHERE user_id=? AND coalesce(remaining,1)>0",
            (uid,),
        )?
        .get_item(0)?;
    Ok(Some((stamp, count.ge(limit)?)))
}

#[pyfunction]
pub(super) fn project_link_cards<'py>(
    rows: &Obj<'py>,
    request: &Obj<'py>,
    url: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<List<'py>> {
    let cards = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let addr = match decrypt
            .call1((row.get_item("token_enc")?,))
            .and_then(|token| url.call1((request, token)))
        {
            Ok(addr) => Some(addr),
            Err(error) if error.is_instance(rows.py(), invalid) => None,
            Err(error) => return Err(error),
        };
        let card = project_link_card(
            &row.get_item("id")?,
            &row.get_item("name")?,
            &row.get_item("expires")?,
            &row.get_item("remaining")?,
            &row.get_item("audience")?,
            &row.get_item("created")?,
        )?;
        card.set_item("url", addr)?;
        cards.append(card)?;
    }
    Ok(cards)
}

#[pyfunction]
pub(super) fn project_link_choice<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    item: &Obj<'py>,
    now: &Obj<'py>,
    protected: &Obj<'py>,
    readable: &Obj<'py>,
    maximum: usize,
) -> PyResult<(String, Obj<'py>)> {
    let uid = row.get_item("user_id")?;
    let pid = row.get_item("project_id")?;
    // Проверяем только выбранную ветвь. На каждом шаге заново сверяем проект, владельца и срок.
    let entry = |key: Obj<'py>| -> PyResult<Obj<'py>> {
        let node = db.one(
            "SELECT id,parent_id,name,media_id FROM chat_project_files \
            WHERE project_id=? AND user_id=? AND id=? AND (expires_at IS NULL OR expires_at>?)",
            (&pid, &uid, key, now.call0()?),
        )?;
        if node.is_none() {
            return Err(PyValueError::new_err("path"));
        }
        Ok(node)
    };
    let node = entry(item.clone())?;
    let mid = node.get_item("media_id")?;
    if !mid.is_truthy()?
        || protected.call1((&uid, &mid))?.is_truthy()?
        || !readable.call1((&uid, &uid, &mid))?.is_truthy()?
    {
        return Err(PyValueError::new_err("path"));
    }
    let path = project_ancestor_path(&node, &row.get_item("item_id")?, maximum, entry)?;
    Ok((path, mid))
}

#[pyfunction]
pub(super) fn project_link_charge(
    db: &Obj<'_>,
    lid: &Obj<'_>,
    status: u16,
    remaining: &Obj<'_>,
) -> PyResult<bool> {
    if !matches!(status, 200 | 206) || remaining.is_none() {
        return Ok(true);
    }
    db.run(
        "UPDATE project_links SET remaining=remaining-1 WHERE id=? AND remaining>0",
        (lid,),
    )?
    .getattr("rowcount")?
    .is_truthy()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(agent_apk_release, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_options, m)?)?;
    m.add_function(wrap_pyfunction!(project_verified_image, m)?)?;
    m.add_function(wrap_pyfunction!(project_pdf_info, m)?)?;
    m.add_function(wrap_pyfunction!(preview_relative_images, m)?)?;
    m.add_function(wrap_pyfunction!(preview_keep, m)?)?;
    m.add_function(wrap_pyfunction!(preview_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(project_recipient_ids, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_limit, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_cards, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_choice, m)?)?;
    m.add_function(wrap_pyfunction!(project_link_charge, m)?)?;
    Ok(())
}
