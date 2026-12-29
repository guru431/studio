//! План хода, подтверждение личной памяти и команды файлов проекта.
use crate::agent_json::json_encode;
use crate::assistant_tools::library_command;
use crate::conversation::memory_target;
use crate::dialog_messages::dialog_update_todo;
use crate::project_commands::{project_command_file, project_document_id};
use crate::sqlite::Obj;
use crate::tool_execution::{turn_memory_refusal, turn_memory_text};
use crate::turn::skill_text;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::fs;
use std::path::PathBuf;

type Dict<'py> = Bound<'py, PyDict>;
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Labels<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn dialog_skill_preview<'py>(
    uid: &Obj<'py>,
    text: &Obj<'py>,
    skill_id: &Obj<'py>,
    skills: &Obj<'py>,
    missing: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if skill_id.is_none() {
        return Ok(text.clone());
    }
    let found = match skills.call_method1("get", (uid, skill_id)) {
        Ok(item) => item,
        Err(e) if e.matches(uid.py(), missing)? => return Ok(text.clone()),
        Err(e) => return Err(e),
    };
    if skills
        .getattr("SCOPES")?
        .get_item("chat")?
        .contains(found.get_item("scope")?)?
    {
        return skill_text(found.get_item("text")?.extract()?, text.extract()?)
            .into_bound_py_any(uid.py());
    }
    Ok(text.clone())
}

#[pyfunction]
fn dialog_todo_action<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    items: &Obj<'py>,
    bad: &Obj<'py>,
    saved: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    if items.is_none() {
        return Ok(obj!(py,"kind"=>"todo","error"=>bad));
    }
    let encoded = json_encode(items, false, true, false, None, None)?;
    dialog_update_todo(db, &encoded, &task.getattr("message_id")?)?;
    task.setattr("fresh", true)?;
    task.call_method1("put", ("todo", obj!(py,"items"=>items)))?;
    Ok(obj!(py,"kind"=>"todo","text"=>saved.call_method1("format",(items.len()?,))?))
}

#[pyfunction]
fn dialog_memory_action<'py>(
    task: &Obj<'py>,
    call: &Obj<'py>,
    memory: &Obj<'py>,
    checks: Checks<'py>,
    labels: Labels<'py>,
) -> PyResult<(Dict<'py>, Option<Dict<'py>>)> {
    let py = task.py();
    let (project, protected, parse, denied) = checks;
    let (off, private, saved, gone, forgotten) = labels;
    let save = call.getattr("name")?.eq("memory_save")?;
    let uid = task.getattr("user_id")?;
    let chat = task.getattr("chat_id")?;
    let scope = project.call1((&uid, &chat))?;
    let result = obj!(py,"kind"=>"memory","action"=>if save{"save"}else{"forget"});
    let fail = |words: Obj<'py>| -> PyResult<_> {
        result.set_item("error", words)?;
        Ok((result.clone(), None))
    };
    if !memory
        .call_method1("enabled", (&uid, &scope))?
        .is_truthy()?
    {
        return fail(off);
    }
    let args = parse.call1((call.getattr("arguments")?,))?;
    let args = if args.is_truthy()? {
        args.cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    if save {
        if task.getattr("protected")?.is_truthy()? || protected.call1((&uid, chat))?.is_truthy()? {
            return fail(private);
        }
        let Some(text) = turn_memory_text(&args, memory.getattr("ITEM_MAX")?.extract()?)? else {
            return fail(memory.getattr("INVALID")?.get_item("message")?);
        };
        if !call.is(task.getattr("confirmed")?) {
            return Ok((
                PyDict::new(py),
                Some(obj!(py,"memory_text"=>text.call_method0("strip")?)),
            ));
        }
        if let Err(e) = memory.call_method1("save", (uid, text, scope)) {
            if e.matches(py, &denied)? {
                return fail(e.value(py).getattr("detail")?.get_item("message")?);
            }
            return Err(e);
        }
        result.set_item("text", saved)?;
    } else {
        let ids = memory.call_method1("entry_ids", (&uid, &scope))?;
        let missing = || memory.getattr("EMPTY");
        if !ids.is_truthy()? {
            return Ok((turn_memory_refusal(true, &missing()?, &gone)?, None));
        }
        let handle = args
            .get_item("id")?
            .unwrap_or_else(|| py.None().into_bound(py));
        let removed = match memory_target(ids.extract()?, &handle) {
            Some(found) => memory
                .call_method1("forget", (uid, found, scope))?
                .is_truthy()?,
            None => false,
        };
        if !removed {
            return Ok((turn_memory_refusal(false, &missing()?, &gone)?, None));
        }
        result.set_item("text", forgotten)?;
    }
    Ok((result, None))
}

#[pyfunction]
fn dialog_project_command<'py>(
    task: &Obj<'py>,
    pid: &Obj<'py>,
    action: &str,
    args: &Dict<'py>,
    request: &Obj<'py>,
    normalize: &Obj<'py>,
    selected: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = task.py();
    let input = args.as_any();
    if matches!(action, "book_file" | "torrent_file") {
        let code = input.get_item("search_id")?;
        let number = input.get_item("row")?;
        if !task.call_method0("_web_on")?.is_truthy()?
            || !library_command(request.call1((task,))?.extract()?, action, &code, &number)?
        {
            return Err(PyValueError::new_err(()));
        }
        return (code, number).into_bound_py_any(py);
    }
    if action == "kb_file" {
        let id = input.get_item("document_id")?;
        if !project_document_id(&id, &request.call1((task,))?)? {
            return Err(PyValueError::new_err(()));
        }
        return Ok(id);
    }
    let (name, paths) = project_command_file(action, args, normalize)?;
    let sources = if paths.is_truthy()? || action == "pack_archive" {
        selected.call1((task, pid, &paths))?
    } else {
        PyDict::new(py).into_any()
    };
    (name, paths, sources).into_bound_py_any(py)
}

#[pyfunction]
fn dialog_project_verify<'py>(
    task: &Obj<'py>,
    pid: &Obj<'py>,
    action: &str,
    plan: &Obj<'py>,
    checks: Checks<'py>,
) -> PyResult<bool> {
    let (project, recall, document, selected) = checks;
    if !pid.eq(project.call1((task,))?)? {
        return Ok(false);
    }
    if matches!(action, "book_file" | "torrent_file") {
        return Ok(task.call_method0("_web_on")?.is_truthy()?
            && recall
                .call1((task.getattr("user_id")?, plan.get_item(0)?))?
                .is_truthy()?);
    }
    if action == "kb_file" {
        document.call1((task.getattr("user_id")?, plan))?;
        return Ok(true);
    }
    let sources = plan.get_item(2)?;
    Ok(!sources.is_truthy()? || sources.eq(selected.call1((task, pid, plan.get_item(1)?))?)?)
}

#[pyfunction]
fn dialog_command_inputs<'py>(
    py: Python<'py>,
    files: Vec<(Obj<'py>, PathBuf)>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for (label, path) in files {
        let data = py.detach(move || fs::read(path))?;
        out.append((label, PyBytes::new(py, &data)))?;
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_skill_preview, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_todo_action, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_memory_action, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_command, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_verify, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_command_inputs, m)?)?;

    Ok(())
}
