//! Параметры профиля и представление групп. Состав входных строк определяет сервер.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::text::trim;

#[pyfunction]
pub fn agent_choices<'py>(
    value: Option<&Dict<'py>>,
    models: &Dict<'py>,
    fallback: &Value<'py>,
    studio_efforts: &Value<'py>,
    codex_efforts: &Value<'py>,
    access: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let invalid = || PyValueError::new_err("code_defaults");
    let value = value.ok_or_else(invalid)?;
    if let Some(claude) = value.get_item("claude")? {
        let effort = claude.getattr("effort")?;
        if !effort.is_none()
            && !matches!(
                effort.extract::<&str>()?,
                "low" | "medium" | "high" | "xhigh" | "max"
            )
        {
            return Err(invalid());
        }
    }
    for (engine, choice) in value {
        let model = choice.getattr("model")?;
        let effort = choice.getattr("effort")?;
        if engine.eq("studio")?
            && (!model.is_none() || (!effort.is_none() && !studio_efforts.contains(&effort)?))
        {
            return Err(PyValueError::new_err("studio"));
        }
        if !model.is_none() {
            let pattern = models
                .get_item(&engine)?
                .unwrap_or_else(|| fallback.clone());
            if pattern.call_method1("fullmatch", (model,))?.is_none() {
                return Err(PyValueError::new_err("model"));
            }
        }
        if engine.eq("codex")? && !effort.is_none() && !codex_efforts.contains(&effort)? {
            return Err(PyValueError::new_err("effort"));
        }
        let requested = choice.getattr("access")?;
        if !requested.is_none() && !access.get_item(engine)?.contains(requested)? {
            return Err(PyValueError::new_err("access"));
        }
    }
    Ok(value.clone())
}

#[pyfunction]
pub fn profile_patch<'py>(
    body: &Value<'py>,
    themes: &Value<'py>,
    accents: &Value<'py>,
    sections: &Value<'py>,
    modes: &Value<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = body.py();
    let sent = body.getattr("model_fields_set")?;
    let changes = PyDict::new(py);
    if sent.contains("name")? {
        let raw = body.getattr("name")?;
        let name = trim(raw.extract::<&str>().unwrap_or_default());
        let category = py.import("unicodedata")?.getattr("category")?;
        if name.is_empty()
            || name.chars().any(|c| {
                category
                    .call1((c,))
                    .and_then(|v| v.extract::<String>())
                    .map_or(true, |s| s.starts_with('C'))
            })
        {
            return Err(PyValueError::new_err((
                "name",
                "Введите имя без управляющих символов.",
            )));
        }
        changes.set_item("name", name)?;
    }
    for (field, code, message) in [
        ("timezone", "timezone", "укажите часовой пояс"),
        (
            "computer_pin_timeout",
            "timeout",
            "укажите таймер PIN компьютера",
        ),
    ] {
        if sent.contains(field)? {
            let v = body.getattr(field)?;
            if v.is_none() {
                return Err(PyValueError::new_err((code, message)));
            }
            changes.set_item(field, v)?;
        }
    }
    if sent.contains("theme")? {
        let theme = body.getattr("theme")?;
        if !themes.contains(&theme)? {
            return Err(PyValueError::new_err((
                "theme",
                "тема — auto, dark или light",
            )));
        }
        changes.set_item("theme", theme)?;
    }
    let accent = sent.contains("accent")?;
    if accent {
        let color = body.getattr("accent")?;
        if !color.is_instance_of::<PyString>() || !accents.contains(color)? {
            let allowed = PyString::new(py, ", ").call_method1("join", (accents,))?;
            return Err(PyValueError::new_err((
                "accent",
                format!("акцент — {allowed}"),
            )));
        }
    }
    let memory = body.getattr("memory_on")?;
    if !memory.is_none() {
        changes.set_item("memory_on", u8::from(memory.is_truthy()?))?;
    }
    let views =
        if sent.contains("views")? || accent || !body.getattr("model_source_order")?.is_none() {
            let views = if sent.contains("views")? {
                let invalid = || {
                    PyValueError::new_err((
                        "views",
                        "вид ленты — preview, tiles или table у photo, video и speech",
                    ))
                };
                let data = body
                    .getattr("views")?
                    .cast_into::<PyDict>()
                    .map_err(|_| invalid())?;
                for (k, v) in &data {
                    if !sections.contains(k)? || !modes.contains(v)? {
                        return Err(invalid());
                    }
                }
                data.copy()?
            } else {
                PyDict::new(py)
            };
            if accent {
                views.set_item("accent", body.getattr("accent")?)?;
            }
            Some(views)
        } else {
            None
        };
    let choices = if sent.contains("code_defaults")? {
        let out = PyDict::new(py);
        let kwargs = obj!(py,"exclude_unset"=>true);
        for (engine, choice) in body.getattr("code_defaults")?.cast::<PyDict>()? {
            out.set_item(engine, choice.call_method("model_dump", (), Some(&kwargs))?)?;
        }
        Some(out)
    } else {
        None
    };
    (changes, views, choices).into_pyobject(py)
}

#[pyfunction]
pub fn access_groups<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    let mut groups = std::collections::HashMap::new();
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?.extract::<i64>()?;
        let members = match groups.entry(id) {
            std::collections::hash_map::Entry::Occupied(value) => value.into_mut(),
            std::collections::hash_map::Entry::Vacant(slot) => {
                let members = PyList::empty(py);
                let group = obj!(py,"id"=>id,"name"=>row.get_item("name")?,"members"=>&members);
                let fixed = row.get_item("system_key")?;
                if !fixed.is_none() {
                    group.set_item("fixed", true)?;
                    group.set_item("system_key", fixed)?;
                }
                out.append(group)?;
                slot.insert(members)
            }
        };
        let uid = row.get_item("user_id")?;
        if !uid.is_none() {
            members.append(uid)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn access_tools<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let out = PyDict::new(py);
    for pair in rows.try_iter()? {
        let pair = pair?;
        let key = pair.get_item(0)?;
        let group = pair.get_item(1)?;
        let values = match out.get_item(&key)? {
            Some(list) => list.cast_into::<PyList>()?,
            None => {
                let list = PyList::empty(py);
                out.set_item(key, &list)?;
                list
            }
        };
        if !group.is_none() {
            values.append(group)?;
        }
    }
    Ok(out)
}
