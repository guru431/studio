//! Защита вложений при распознавании, проверка источника перевода и сборка архива проекта.
use crate::dialog_uploads::dialog_flag_upload;
use crate::project_library::project_path_id;
use crate::project_sharing::dialog_has_children;
use crate::project_transfers::project_zip_selection;
use crate::sqlite::Obj;
use crate::turn::chat_layer;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Six<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn dialog_layer_output<'py>(
    layer: Vec<(Bound<'py, PyString>, bool)>,
    reader: &Obj<'py>,
    maximum: usize,
    unlisted: &Obj<'py>,
    no_ocr: &str,
    some: &Obj<'py>,
) -> PyResult<(Option<String>, Option<String>)> {
    let pages = layer.len();
    let (wanted, text) = chat_layer(layer, maximum)?;
    if wanted == 0 {
        return Ok((Some(text), None));
    }
    let blocked = || unlisted.call1((reader.get_item(0)?,))?.extract::<String>();
    if wanted == pages {
        return Ok((
            None,
            Some(if reader.is_none() {
                no_ocr.to_owned()
            } else {
                blocked()?
            }),
        ));
    }
    let mut message = some
        .call_method1("format", (wanted, pages))?
        .extract::<String>()?;
    if reader.is_none() {
        message.push_str(" — подключите «Сканы» в настройках");
    } else {
        message.push_str("; ");
        message.push_str(&blocked()?);
    }
    Ok((None, Some(message)))
}

fn routed(uid: &Obj<'_>, chat: &Obj<'_>, cleaner: &Obj<'_>) -> PyResult<bool> {
    let connection = cleaner.call_method1("chat_connection", (uid, chat))?;
    cleaner
        .call_method1("dialog_routed", (uid, connection))?
        .is_truthy()
}

#[pyfunction]
pub(super) fn dialog_scan_route(
    uid: &Obj<'_>,
    chat: &Obj<'_>,
    reader: &Obj<'_>,
    protected: bool,
    cleaner: &Obj<'_>,
) -> PyResult<bool> {
    let current = !chat.is_none() && routed(uid, chat, cleaner)?;
    cleaner.call_method1(
        "refuse_ocr",
        (reader.get_item(0)?, protected || current || chat.is_none()),
    )?;
    Ok(protected || current)
}

#[pyfunction]
pub(super) fn dialog_create_scan<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    context: (Obj<'py>, bool),
    reader: (Obj<'py>, Obj<'py>),
    upload: Four<'py>,
    ocr: &Obj<'py>,
    cleaner: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = db.py();
    let (chat, protected) = context;
    let (att, mid, name, scan) = upload;
    let (conn, model) = reader;
    if !chat.is_none() && !protected && routed(uid, &chat, cleaner)? {
        dialog_flag_upload(db, &att)?;
    }
    let kwargs =
        obj!(py,"origin"=>"chat","source_media_id"=>mid,"pages"=>&scan,"attachment_id"=>att);
    let id = ocr.call_method("create", (uid, conn, model, name), Some(&kwargs))?;
    let mut pages = 0usize;
    for page in scan.try_iter()? {
        pages += usize::from(page?.get_item("state")?.eq("waiting")?);
    }
    Ok(obj!(py,"id"=>id,"pages"=>pages))
}

fn check_translation(restricted: &Obj<'_>, error: &Obj<'_>) -> PyResult<()> {
    if restricted.call0()?.contains("translate")? {
        return Err(PyErr::from_value(error.call1((
            423,
            "screen_locked",
            "студия заперта",
        ))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_translation_file<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    path: &str,
    depth: usize,
    checks: Five<'py>,
    handlers: (Obj<'py>, Obj<'py>),
) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    let (restricted, access, normalize, asset, protected) = checks;
    let (error, words) = handlers;
    check_translation(&restricted, &error)?;
    access.call1((uid, pid))?;
    let Some(parent) = project_path_id(db, uid.extract()?, pid, path, depth, &normalize)? else {
        return Err(PyErr::from_value(error.call1((
            404,
            "gone",
            "файл не найден",
        ))?));
    };
    let found = asset.call1((uid, pid, &parent))?;
    let mid = found.get_item(1)?;
    if protected.call1((uid, &mid))?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((409, "protected", words))?));
    }
    Ok((parent, mid, found.get_item(2)?))
}

#[pyfunction]
pub(super) fn dialog_translation_verify<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    mid: &Obj<'py>,
    data: &Obj<'py>,
    maximum: usize,
    handlers: Four<'py>,
) -> PyResult<()> {
    let (restricted, asset, protected, error) = handlers;
    check_translation(&restricted, &error)?;
    if !asset.call1((uid, pid, parent))?.get_item(1)?.eq(mid)?
        || protected.call1((uid, mid))?.is_truthy()?
    {
        return Err(PyErr::from_value(error.call1((
            404,
            "gone",
            "файл не найден",
        ))?));
    }
    if data.len()? > maximum {
        return Err(PyErr::from_value(error.call1((
            413,
            "too_large",
            "файл больше 20 МиБ",
        ))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_project_archive<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    project: &Obj<'py>,
    selection: (Obj<'py>, Obj<'py>),
    limits: (Obj<'py>, usize, usize),
    handlers: Four<'py>,
    checks: Four<'py>,
) -> PyResult<(Obj<'py>, Bound<'py, PyDict>, Obj<'py>)> {
    let py = uid.py();
    let (parent, items) = selection;
    let (chat_files, maximum, length) = limits;
    let (archive, entry, rows, choose) = handlers;
    let assets = PyDict::new(py);
    let (entries, title) = if items.is_truthy()? {
        let entries = if parent.eq(&chat_files)? {
            project_zip_selection(uid, pid, &items, &assets, (maximum, length), checks)?.into_any()
        } else {
            let chosen = choose.call1((pid, items))?;
            rows.call(
                (uid, pid, &assets, chosen),
                Some(&obj!(py,"selected"=>true)),
            )?
        };
        (entries, project.get_item("name")?)
    } else {
        let entries = archive.call1((uid, pid, &parent, &assets))?;
        let title = if parent.is_truthy()? && !parent.eq(&chat_files)? {
            entry.call1((pid, parent))?.get_item("name")?
        } else {
            project.get_item("name")?
        };
        (entries, title)
    };
    Ok((entries, assets, title))
}

#[pyfunction]
pub(super) fn dialog_preserve_file(
    uid: &Obj<'_>,
    row: &Obj<'_>,
    protected: &Obj<'_>,
    visible: &Obj<'_>,
) -> PyResult<bool> {
    let mid = row.get_item("media_id")?;
    Ok(mid.is_truthy()?
        && row.get_item("user_id")?.eq(uid)?
        && !protected.call1((uid, &mid))?.is_truthy()?
        && visible.call1((uid, mid))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn dialog_remove_file<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    item: &Obj<'py>,
    handlers: Six<'py>,
) -> PyResult<()> {
    let (check, access, entry, require, trash, error) = handlers;
    check.call1((uid,))?;
    access.call((uid, pid), Some(&obj!(db.py(),"write"=>true)))?;
    let row = entry.call1((pid, item))?;
    require.call1((uid, &row))?;
    if row.get_item("media_id")?.is_none() && dialog_has_children(db, item)?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((
            409,
            "not_empty",
            "сначала удалите содержимое папки",
        ))?));
    }
    trash.call1((uid, pid, PyList::new(db.py(), [row])?))?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_layer_output, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_scan_route, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_create_scan, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_translation_file, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_translation_verify, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_archive, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_preserve_file, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_remove_file, m)?)?;

    Ok(())
}
