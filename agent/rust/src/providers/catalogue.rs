//! Каталоги моделей, выбор усилия и соответствие внешних сессий чатам проекта.
use super::acp::{acp_options, acp_values};
use super::*;
use pyo3::types::PySet;
use std::collections::HashSet;

type Catalogue<'py> = (Dict<'py>, Dict<'py>, Vec<String>, Obj<'py>);

#[pyfunction]
fn codex_catalogue<'py>(
    data: &Dict<'py>,
    version: &Obj<'py>,
    levels: Vec<String>,
) -> PyResult<Option<Catalogue<'py>>> {
    let py = data.py();
    let pattern = crate::values::agent_module(py, "limits")?.getattr("MODEL_ID")?;
    let models = PyList::empty(py);
    let defaults = PyDict::new(py);
    let mut available = HashSet::new();
    let mut default = None;
    for row in data.array("data")?.iter() {
        let Ok(row) = row.cast::<PyDict>() else {
            continue;
        };
        let id = row.field("model")?;
        if default.is_none() && row.field("isDefault")?.is_truthy()? {
            default = Some(id.clone());
        }
        if !id.is_instance_of::<PyString>() {
            continue;
        }
        defaults.set_item(&id, row.field("defaultReasoningEffort")?)?;
        if models.len() >= 50
            || row.field("hidden")?.is_truthy()?
            || pattern.call_method1("fullmatch", (&id,))?.is_none()
        {
            continue;
        }
        let mut supported = HashSet::new();
        for row in row.array("supportedReasoningEfforts")?.iter() {
            if let Ok(option) = row.cast::<PyDict>() {
                supported.insert(option.tag("reasoningEffort")?);
            }
        }
        let efforts = levels
            .iter()
            .filter(|e| supported.contains(*e))
            .collect::<Vec<_>>();
        available.extend(supported);
        let name = first([row.field("displayName")?], id.clone())?.str()?;
        models.append(row!(py,"id"=>id,"label"=>prefix(&name,100)?,"efforts"=>efforts))?;
    }
    if models.is_empty() {
        return Ok(None);
    }
    let efforts = levels
        .into_iter()
        .filter(|e| available.contains(e))
        .collect::<Vec<_>>();
    // Старые серверы не понимают persistent в общем списке hello. У модели он сохраняется.
    let common = efforts
        .iter()
        .filter(|e| *e != "persistent")
        .collect::<Vec<_>>();
    let catalog = row!(py,"version"=>version,"models"=>models,"efforts"=>common);
    Ok(Some((
        catalog,
        defaults,
        efforts,
        default.unwrap_or_else(|| py.None().into_bound(py)),
    )))
}

#[pyfunction]
fn codex_effort<'py>(
    models: &List<'py>,
    defaults: &Dict<'py>,
    model: &Obj<'py>,
    requested: &Obj<'py>,
    saved: &Obj<'py>,
    native: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let py = models.py();
    let mut saved = saved.clone();
    let mut native = native.clone();
    for row in models.iter() {
        let row = row.cast::<PyDict>()?;
        if !row.field("id")?.eq(model)? {
            continue;
        }
        let levels = row.field("efforts")?;
        if levels.is_none() {
            break;
        }
        if requested.is_truthy()? && !levels.contains(requested)? {
            return Ok(None);
        }
        if !levels.contains(&saved)? {
            saved = py.None().into_bound(py);
        }
        // app-server иногда возвращает глобальный persistent у несовместимой модели.
        if native.eq("persistent")? && !levels.contains(&native)? {
            native = py.None().into_bound(py);
        }
        break;
    }
    let choice = first([requested.clone()], saved)?;
    let fallback = defaults
        .get_item(model)?
        .unwrap_or_else(|| py.None().into_bound(py));
    let actual = first([choice.clone(), native], fallback)?;
    Ok(Some((choice, actual)))
}

#[pyfunction]
fn acp_models<'py>(data: &Dict<'py>, pattern: &Obj<'py>) -> PyResult<List<'py>> {
    let py = data.py();
    let models = PyList::empty(py);
    for row in acp_values(&acp_options(data, "model")?)?.iter() {
        let row = row.cast::<PyDict>()?;
        let id = row.field("value")?;
        if pattern.call_method1("fullmatch", (&id,))?.is_none() {
            continue;
        }
        let name = first([row.field("name")?], id.clone())?.str()?;
        models.append(row!(py,"id"=>id,"label"=>prefix(&name,100)?))?;
        if models.len() == 500 {
            break;
        }
    }
    Ok(models)
}

#[pyfunction]
fn acp_efforts<'py>(
    data: &Dict<'py>,
    key: &str,
    pattern: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let efforts = PySet::empty(data.py())?;
    for row in acp_values(&acp_options(data, key)?)?.iter() {
        let id = row.get_item("value")?;
        if !pattern.call_method1("fullmatch", (&id,))?.is_none() {
            efforts.add(id)?;
        }
    }
    Ok(efforts)
}

fn aliases<'py>(
    saved: &Dict<'py>,
    project: &Obj<'py>,
    key: &str,
    belongs: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = saved.py();
    let result = PyDict::new(py);
    for (chat, row) in saved.iter() {
        let Ok(row) = row.cast::<PyDict>() else {
            continue;
        };
        let target = row.field(key)?;
        if target.is_instance_of::<PyString>()
            && belongs
                .call1((row.field("project")?, project))?
                .is_truthy()?
        {
            result.set_item(target, chat)?;
        }
    }
    Ok(result)
}

fn add_live(item: &Dict<'_>, live: &Dict<'_>, chat: &Obj<'_>) -> PyResult<()> {
    item.set_item("running", live.contains(chat)?)?;
    item.set_item(
        "asking",
        live.get_item(chat)?
            .map(|v| v.is_truthy())
            .transpose()?
            .unwrap_or(false),
    )
}

#[pyfunction]
fn codex_listing<'py>(
    rows: &List<'py>,
    saved: &Dict<'py>,
    project: &Obj<'py>,
    live: &Dict<'py>,
    belongs: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let reverse = aliases(saved, project, "thread", belongs)?;
    let result = PyList::empty(py);
    for row in rows.iter() {
        let thread = row.cast::<PyDict>()?;
        let id = thread.field("id")?;
        let alias = reverse.get_item(&id)?;
        let tag = alias.as_ref().map(|_| "studio");
        let chat = alias.unwrap_or(id);
        let title = first(
            [thread.field("name")?, thread.field("preview")?],
            PyString::new(py, "").into_any(),
        )?;
        let item = row!(py,"chat"=>&chat,"engine"=>"codex","title"=>prefix(&title,200)?,
            "created"=>thread.field("createdAt")?,"modified"=>thread.field("updatedAt")?,"tag"=>tag);
        add_live(&item, live, &chat)?;
        result.append(item)?;
    }
    Ok(result)
}

#[pyfunction]
fn acp_listing<'py>(
    runner: &Obj<'py>,
    rows: &List<'py>,
    saved: &Dict<'py>,
    project: &Obj<'py>,
    belongs: &Obj<'py>,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = runner.py();
    let engine = runner.getattr("ENGINE")?;
    let pi = engine.eq("pi")?;
    let uuid5 = py.import("uuid")?.getattr("uuid5")?;
    let namespace = runner.getattr("NAMESPACE")?;
    let timestamp = crate::values::agent_module(py, "acp")?.getattr("timestamp")?;
    let reverse = aliases(saved, project, "session", belongs)?;
    let live = if pi {
        None
    } else {
        Some(runner.call_method0("live")?.cast_into::<PyDict>()?)
    };
    let added = PyDict::new(py);
    let items = PyList::empty(py);
    for row in rows.iter() {
        let row = row.cast::<PyDict>()?;
        let target = row.as_any().get_item("sessionId")?;
        let (chat, alias) = if let Some(chat) = reverse.get_item(&target)? {
            let alias = saved.as_any().get_item(&chat)?.cast_into::<PyDict>()?;
            (chat, alias)
        } else {
            let name = if pi {
                project.str()?.add(":")?.add(&target)?
            } else {
                target.clone()
            };
            let chat = uuid5.call1((&namespace, name))?.str()?.into_any();
            let alias = row!(py,"project"=>project.call_method0("resolve")?.str()?,"session"=>target,"studio"=>false);
            added.set_item(&chat, &alias)?;
            (chat, alias)
        };
        let tag = alias.field("studio")?.is_truthy()?.then_some("studio");
        let item = if let Some(live) = &live {
            let title = first(
                [alias.field("title")?, row.field("title")?],
                PyString::new(py, "").into_any(),
            )?
            .str()?;
            let item = row!(py,"chat"=>&chat,"engine"=>&engine,"title"=>prefix(&title,200)?,
                "created"=>timestamp.call1((row.field("createdAt")?,))?,
                "modified"=>timestamp.call1((row.field("updatedAt")?,))?,"tag"=>tag);
            add_live(&item, live, &chat)?;
            item
        } else {
            row!(py,"chat"=>chat,"engine"=>&engine,"title"=>row.field("title")?,
                "created"=>row.field("createdAt")?,"modified"=>row.field("updatedAt")?.div(1e9)?,"tag"=>tag)
        };
        items.append(item)?;
    }
    Ok((items, added))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        codex_catalogue,
        codex_effort,
        acp_models,
        acp_efforts,
        codex_listing,
        acp_listing
    )
}
