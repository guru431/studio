//! Проверка списка файлов, исключений, назначения и конфликтов до начала передачи.
use crate::manifest::mirror_entries;
use crate::mirror_operations::{mirror_target_id, mirror_transfer_policy};
use crate::mirror_transfer::mirror_destination;
use crate::mirrors::mirror_selection;
use crate::sqlite::Obj;
use crate::workspace_previews::denied;
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Errors<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn mirror_scan_result<'py>(
    data: &Obj<'py>,
    missing: bool,
    annotations: Pair<'py>,
    limits: (usize, usize, Obj<'py>),
    directory: &Obj<'py>,
    message: &str,
    refuse: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let entries = data.call_method1("get", ("entries",))?;
    if entries.is_none() && missing && data.contains("entries")? {
        return Ok(None);
    }
    let (maximum, path, allowed) = limits;
    let (reasons, revisions) = annotations;
    let items = match mirror_entries(&entries, maximum, path, &allowed, &reasons, &revisions) {
        Err(e) if e.is_instance_of::<PyValueError>(data.py()) => {
            return Err(denied(
                refuse,
                502,
                "bridge",
                "мост вернул неверный список файлов",
            ));
        }
        other => other?,
    };
    if let Some(git) = items.get_item(".git")? {
        if git.ne(directory)? {
            return Err(denied(refuse, 409, "conflict", message));
        }
    }
    Ok(Some(items))
}

#[pyfunction]
fn mirror_check_exclusions<'py>(
    grp: &Obj<'py>,
    agents: &Obj<'py>,
    read: &Obj<'py>,
    limit: usize,
    names: Pair<'py>,
    require: &Obj<'py>,
    errors: Errors<'py>,
) -> PyResult<Dict<'py>> {
    let (refuse, gone, invalid, words) = errors;
    let py = grp.py();
    let (exclude, patterns): Pair<'py> = match read.call1((grp,)) {
        Err(e) if e.is_instance(py, &invalid) => {
            return Err(denied(&refuse, 409, "reenter", words.extract()?));
        }
        Err(e) if e.is_instance_of::<PyLookupError>(py) => {
            return Err(PyErr::from_value(gone.call0()?));
        }
        other => other?.extract()?,
    };
    match mirror_transfer_policy(agents, &exclude, &patterns, limit, names, require) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(denied(
            &refuse,
            409,
            "patterns",
            e.value(py).str()?.extract()?,
        )),
        result => result,
    }
}

#[pyfunction]
fn mirror_selected_changes<'py>(
    plan: &Obj<'py>,
    selected: &Obj<'py>,
    updates: &Dict<'py>,
    remove: Vec<String>,
    refuse: &Obj<'py>,
) -> PyResult<(Dict<'py>, Vec<String>)> {
    let py = plan.py();
    let result = mirror_selection(
        py,
        plan.get_item("changes")?.cast()?,
        selected.getattr("keep")?.extract()?,
        selected.getattr("overwrite")?.extract()?,
        updates,
        remove,
    );
    match result {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            match e.value(py).str()?.extract::<&str>()? {
                "keep" => Err(denied(
                    refuse,
                    422,
                    "invalid",
                    "выбранный файл нельзя оставить в копии",
                )),
                "conflict" => Err(PyErr::from_value(refuse.call(
                    (409, "conflict", "в зеркале есть локальные изменения"),
                    Some(&obj!(py,"local"=>true)),
                )?)),
                "empty" => Err(denied(
                    refuse,
                    422,
                    "invalid",
                    "в плане не осталось изменений",
                )),
                _ => Err(e),
            }
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn mirror_new_destination<'py>(
    aid: &Obj<'py>,
    body: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<()> {
    let name = body.getattr("name")?;
    if body.getattr("destination")?.eq(aid)?
        || name.contains("/")?
        || name.call_method1("startswith", (".",))?.is_truthy()?
    {
        return Err(denied(
            refuse,
            422,
            "invalid",
            "выберите другой компьютер и имя папки проекта",
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_attach_target<'py>(
    target: &Obj<'py>,
    body: &Obj<'py>,
    metadata: bool,
    private: &Obj<'py>,
    refuse: &Obj<'py>,
    bad: &str,
) -> PyResult<Pair<'py>> {
    let Some(pid) = mirror_target_id(target)? else {
        return Err(denied(refuse, 502, "bridge", bad));
    };
    let (folder, exists) = match mirror_destination(target, metadata) {
        Err(e) if e.is_instance_of::<PyValueError>(target.py()) => {
            return Err(denied(refuse, 502, "bridge", bad));
        }
        result => result?,
    };
    if body.getattr("existing")?.is_truthy()? && !exists {
        return Err(denied(
            refuse,
            404,
            "not_found",
            "найденная папка больше недоступна — обновите поиск",
        ));
    }
    private.call1((body.getattr("destination")?, &pid))?;
    Ok((pid, folder))
}

#[pyfunction]
pub(super) fn mirror_diff_text<'py>(result: &Obj<'py>, refuse: &Obj<'py>) -> PyResult<Obj<'py>> {
    let text = result.call_method1("get", ("text",))?;
    if !text.is_instance_of::<PyString>() || text.len()? > 128 * 1024 {
        return Err(denied(
            refuse,
            413,
            "too_large",
            "файл слишком велик для просмотра разницы",
        ));
    }
    Ok(text)
}

#[pyfunction]
pub(super) fn mirror_diff_result<'py>(
    before: &Obj<'py>,
    after: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if before.is_none() && after.is_none() {
        return Err(denied(
            refuse,
            404,
            "not_found",
            "файл больше не существует",
        ));
    }
    let empty = PyString::new(before.py(), "");
    Ok(
        obj!(before.py(),"before"=>if before.is_none(){empty.as_any()}else{before},
                        "after"=>if after.is_none(){empty.as_any()}else{after}),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_scan_result, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_check_exclusions, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_selected_changes, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_new_destination, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_attach_target, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_diff_text, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_diff_result, m)?)?;
    Ok(())
}
