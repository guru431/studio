//! Страницы истории, поиск сообщения и сверка границы ветки до и после RPC.
use super::*;
use crate::values::refused;

#[pyfunction]
fn provider_page<'py>(
    items: &List<'py>,
    before: Option<usize>,
    limit: usize,
    engine: &str,
) -> PyResult<Dict<'py>> {
    let py = items.py();
    let total = items.len();
    let end = before.unwrap_or(total).min(total);
    let slice = items.get_slice(end.saturating_sub(limit), end);
    let page = crate::values::agent_module(py, "sessions")?.call_method(
        "fit",
        (slice,),
        Some(&row!(py,"budget"=>512*1024)),
    )?;
    Ok(row!(py,"items"=>&page,"start"=>end-page.len()?,"total"=>total,"engine"=>engine))
}

#[pyfunction]
fn codex_dialog<'py>(thread: &Dict<'py>) -> PyResult<List<'py>> {
    let items = codex::codex_history(thread.array("turns")?.as_any())?;
    if let Some((_, id)) = codex::codex_editable_prompt(thread)? {
        for message in items.iter().rev() {
            if message.get_item("role")?.eq("user")? && message.get_item("id")?.eq(&id)? {
                message.set_item("editable", true)?;
                break;
            }
        }
    }
    Ok(items)
}

fn user_message<'py>(
    turns: &List<'py>,
    id: &Obj<'py>,
) -> PyResult<Option<(usize, usize, Dict<'py>)>> {
    for (index, turn) in turns.iter().enumerate() {
        for (i, item) in turn.cast::<PyDict>()?.array("items")?.iter().enumerate() {
            let item = item.cast_into::<PyDict>()?;
            if item.field("type")?.eq("userMessage")? && item.field("id")?.eq(id)? {
                return Ok(Some((index, i, item)));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
fn codex_image_content<'py>(source: &Dict<'py>, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let Some((_, _, message)) = user_message(&source.array("turns")?, id)? else {
        return Err(refused(
            source.py(),
            "not_found",
            "Сообщение отсутствует в этом чате",
        ));
    };
    message.field("content")
}

type Revert<'py> = (&'static str, Dict<'py>, List<'py>);

#[pyfunction]
fn codex_revert<'py>(
    source: &Dict<'py>,
    target: &Obj<'py>,
    message_id: &Obj<'py>,
) -> PyResult<Revert<'py>> {
    let py = source.py();
    let conflict = || {
        refused(
            py,
            "conflict",
            "Выбранное сообщение больше не является последним отдельным заданием",
        )
    };
    let (turn, id) = codex::codex_editable_prompt(source)?.ok_or_else(conflict)?;
    if !id.eq(message_id)? {
        return Err(conflict());
    }
    let turns = source.array("turns")?;
    let expected = PyList::empty(py);
    for turn in turns.iter().take(turns.len() - 1) {
        expected.append(turn.get_item("id")?)?;
    }
    if source.field("historyMode")?.eq("paginated")? {
        Ok((
            "thread/revert",
            row!(py,"threadId"=>target,"beforeTurnId"=>turn),
            expected,
        ))
    } else {
        Ok((
            "thread/rollback",
            row!(py,"threadId"=>target,"numTurns"=>1),
            expected,
        ))
    }
}

#[pyfunction]
fn codex_turns_match(thread: &Dict<'_>, expected: &List<'_>) -> PyResult<bool> {
    let Ok(actual) = thread.field("turns")?.cast_into::<PyList>() else {
        return Ok(false);
    };
    if actual.len() != expected.len() {
        return Ok(false);
    }
    for (turn, id) in actual.iter().zip(expected.iter()) {
        if !turn.cast::<PyDict>()?.field("id")?.eq(id)? {
            return Ok(false);
        }
    }
    Ok(true)
}

type Fork<'py> = (Obj<'py>, Option<Dict<'py>>, Option<List<'py>>);

#[pyfunction]
fn codex_fork<'py>(
    source: &Dict<'py>,
    target: &Obj<'py>,
    project: &Obj<'py>,
    before: &Obj<'py>,
) -> PyResult<Fork<'py>> {
    let py = source.py();
    let turns = source.array("turns")?;
    for turn in turns.iter() {
        if turn.cast::<PyDict>()?.field("status")?.eq("inProgress")? {
            return Err(refused(
                py,
                "running",
                "Дождитесь завершения исходной сессии",
            ));
        }
    }
    let params = row!(py,"threadId"=>target,"cwd"=>project.str()?,"excludeTurns"=>true);
    if before.is_none() {
        return Ok((PyString::new(py, "").into_any(), Some(params), None));
    }
    let Some((index, item_index, item)) = user_message(&turns, before)? else {
        return Err(refused(
            py,
            "invalid",
            "Точка ветвления отсутствует в истории",
        ));
    };
    if item_index != 0 {
        return Err(refused(
            py,
            "unsupported",
            "Codex поддерживает ветвление по началу хода; выберите его первое сообщение",
        ));
    }
    let chunks = PyList::empty(py);
    for block in item.array("content")?.iter() {
        let block = block.cast::<PyDict>()?;
        if block.field("type")?.eq("text")? {
            chunks.append(block.get_or("text", "")?)?;
        }
    }
    let draft = prefix(
        &PyString::new(py, "\n").call_method1("join", (chunks,))?,
        100_000,
    )?;
    // Ветка от самого начала — пустой чат Studio, без захвата writer в Codex.
    if index == 0 {
        return Ok((draft, None, None));
    }
    let last = turns.get_item(index - 1)?.get_item("id")?;
    if last.is_none() {
        return Ok((draft, Some(params), None));
    }
    params.set_item("lastTurnId", last)?;
    let expected = PyList::empty(py);
    for turn in turns.iter().take(index) {
        expected.append(turn.cast::<PyDict>()?.field("id")?)?;
    }
    Ok((draft, Some(params), Some(expected)))
}

#[pyfunction]
fn opencode_draft<'py>(items: &List<'py>, message_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    for item in items.iter() {
        if item.get_item("id")?.eq(message_id)? && item.get_item("role")?.eq("user")? {
            return prefix(&item.get_item("text")?, 100_000);
        }
    }
    Err(refused(
        items.py(),
        "invalid",
        "Точка ветвления отсутствует в истории",
    ))
}

#[pyfunction]
fn opencode_missing<'py>(
    missing: &List<'py>,
    saved: &Dict<'py>,
    live: &Obj<'py>,
    project: &Obj<'py>,
) -> PyResult<()> {
    let py = saved.py();
    let same = !live.is_none() && live.getattr("project")?.eq(project)?;
    let metrics = crate::values::agent_module(py, "task_metrics")?;
    let statuses = saved.object("subagent_statuses")?;
    let records = saved.object("subagent_metrics")?;
    for row in missing.iter() {
        let row = row.cast::<PyDict>()?;
        let sid = row.field("id")?;
        let current = if same {
            live.getattr("child_states")?.call_method1("get", (&sid,))?
        } else {
            py.None().into_bound(py)
        };
        let end = if current.is_truthy()? {
            row.set_item("status", current.get_item("status")?)?;
            crate::values::get(&current, "ended_at")?
        } else if statuses.call_method1("get", (&sid,))?.eq("stopped")?
            && row.contains("updated_at")?
        {
            // Отметка остановки устаревает при следующем запуске сессии.
            let record = records.call_method1("get", (&sid,))?;
            let ended =
                metrics.call_method1("number", (crate::values::get(&record, "ended_at")?,))?;
            if ended.is_none() || ended.lt(row.field("updated_at")?)? {
                continue;
            }
            row.set_item("status", "stopped")?;
            ended
        } else {
            continue;
        };
        if !end.is_none() && !row.field("started_at")?.is_none() {
            crate::histories::task_update(row.clone(), &end, false, true, None, None)?;
        }
    }
    Ok(())
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        provider_page,
        codex_dialog,
        codex_image_content,
        codex_revert,
        codex_turns_match,
        codex_fork,
        opencode_draft,
        opencode_missing
    )
}
