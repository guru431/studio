//! План хода, подтверждение личной памяти и команды файлов проекта.
use crate::agent_json::json_encode;
use crate::assistant_tools::{job_tool_request, job_tool_rows, library_command};
use crate::conversation::memory_target;
use crate::dialog_messages::dialog_update_todo;
use crate::project_commands::{project_command_file, project_command_text, project_document_id};
use crate::project_files::project_listing;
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
pub(super) fn dialog_skill_preview<'py>(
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
pub(super) fn dialog_todo_action<'py>(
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
pub(super) fn dialog_memory_action<'py>(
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
pub(super) fn dialog_project_verify<'py>(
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

/// В фоновом потоке только проверенные пути. Соединение SQLite остаётся в цикле событий.
#[pyfunction]
fn project_command_render<'py>(
    py: Python<'py>,
    files: Vec<(Obj<'py>, PathBuf)>,
    pack: bool,
    args: &Dict<'py>,
) -> PyResult<Obj<'py>> {
    let data = dialog_command_inputs(py, files)?;
    if pack {
        return py.import("office_tools")?.call_method1("packed", (data,));
    }
    let plain = py.import("documents")?.getattr("_plain")?;
    Ok(project_command_text(&data, args, &plain, 16 << 20)?.into_any())
}

fn listing<'py>(rows: &Obj<'py>, ascii: bool) -> PyResult<Dict<'py>> {
    let text = json_encode(rows, ascii, true, false, None, None)?;
    Ok(obj!(rows.py(), "kind"=>"document", "text"=>text))
}

type Command<'py> = (Option<Obj<'py>>, Option<Obj<'py>>, Obj<'py>);

/// Возвращает операцию чтения, проект и план для повторной проверки при сохранении.
/// Если ответ готов синхронно, он занимает место плана.
#[pyfunction]
pub(super) fn project_tool_start<'py>(
    task: &Obj<'py>,
    action: &str,
    args: &Dict<'py>,
) -> PyResult<Command<'py>> {
    let py = task.py();
    let app = py.import("chat_native_tools")?;
    let uid = task.getattr("user_id")?;
    let pid = app.call_method1("project", (task,))?;
    if matches!(action, "list_jobs" | "job_status") {
        let (limit, id) = job_tool_request(action, args)?;
        let locked = py
            .import("lock_policy")?
            .getattr("RESTRICTED")?
            .call_method0("get")?;
        let operation = py.import("jobs")?.call_method(
            "history",
            (uid, locked, limit),
            Some(&obj!(py, "ident"=>id)),
        )?;
        return Ok((Some(operation), None, py.None().into_bound(py)));
    }
    if action == "list_files" {
        let entries = app.call_method1("entries", (uid, pid))?;
        let mask = args.call_method1("get", ("mask", "*"))?;
        let path = args
            .call_method1("get", ("path", ""))?
            .call_method1("strip", ("/",))?;
        let rows = project_listing(&entries, &mask, path.extract()?)?;
        return Ok((None, None, listing(&rows, false)?.into_any()));
    }
    let plan = dialog_project_command(
        task,
        &pid,
        action,
        args,
        &app.getattr("chat_documents")?.getattr("_request_text")?,
        &app.getattr("files")?.getattr("_name")?,
        &app.getattr("selected")?,
    )?;
    let op = match action {
        "torrent_file" | "book_file" => {
            let method = if action == "torrent_file" {
                "torrent"
            } else {
                "download"
            };
            app.getattr("library_search")?
                .call_method1(method, (uid, plan.get_item(0)?, plan.get_item(1)?))?
        }
        "kb_file" => app
            .getattr("knowledge_records")?
            .call_method1("read_original", (uid, &plan))?,
        _ => {
            let media = app.getattr("media")?;
            let sources = plan.get_item(2)?;
            let inputs = PyList::empty(py);
            for (label, mid) in sources.cast::<PyDict>()? {
                inputs.append((label, media.call_method1("path", (&uid, mid))?))?;
            }
            let render = app.getattr("core")?.getattr("project_command_render")?;
            py.import("asyncio")?.call_method1(
                "to_thread",
                (render, inputs, action == "pack_archive", args),
            )?
        }
    };
    Ok((Some(op), Some(pid), plan))
}

type ResultFile<'py> = (Obj<'py>, &'static str, Obj<'py>);

/// Журналы заданий, имена и подробности ошибок не должны попадать в запрос модели.
#[pyfunction]
pub(super) fn project_tool_result<'py>(
    action: &str,
    plan: &Obj<'py>,
    value: &Obj<'py>,
) -> PyResult<(Option<Dict<'py>>, Option<ResultFile<'py>>)> {
    let py = value.py();
    let binary = "application/octet-stream";
    let file = match action {
        "list_jobs" | "job_status" => {
            return Ok((Some(listing(job_tool_rows(value)?.as_any(), true)?), None));
        }
        "torrent_file" => {
            let magnet = value.get_item(0)?;
            if magnet.is_truthy()? {
                return Ok((Some(obj!(py, "kind"=>"document", "text"=>magnet)), None));
            }
            (
                "download.torrent".into_bound_py_any(py)?,
                "application/x-bittorrent",
                value.get_item(1)?,
            )
        }
        "book_file" => (
            "book.".into_bound_py_any(py)?.add(value.get_item(0)?)?,
            binary,
            value.get_item(1)?,
        ),
        "kb_file" => (
            value.get_item(0)?.get_item("name")?,
            binary,
            value.get_item(1)?,
        ),
        "pack_archive" => (plan.get_item(0)?, "application/zip", value.clone()),
        _ => (plan.get_item(0)?, "text/plain", value.clone()),
    };
    Ok((None, Some(file)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_tool_start, m)?)?;
    m.add_function(wrap_pyfunction!(project_tool_result, m)?)?;
    m.add_function(wrap_pyfunction!(project_command_render, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_skill_preview, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_todo_action, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_memory_action, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_command, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_verify, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_command_inputs, m)?)?;

    Ok(())
}
