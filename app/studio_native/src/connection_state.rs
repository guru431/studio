//! Подключения: параметры получателя, доступные поля карточки и выбор модели.
use crate::agent_json::{default_json, json_decode};
use crate::generation::thinking_mode;
use crate::providers::moved_options;
use crate::section_links::model_local;
use crate::sections::section_pair;
use crate::tool_models::model_api_id;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyList, PySlice, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Value<'py>, Value<'py>);

#[pyfunction]
pub(super) fn connection_record<'py>(
    row: &Value<'py>,
    owner: &Value<'py>,
    sections: &Value<'py>,
    proxied: bool,
    factory: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = row.py();
    let mut linked = vec![];
    // Разделы более новой схемы при откате не попадают в PATCH текущего сервера.
    for section in json_decode(&row.get_item("linked")?)?.try_iter()? {
        let section = section?;
        if sections.contains(&section)? {
            linked.push(section);
        }
    }
    let attrs = obj!(py, "id"=>row.get_item("id")?,"user_id"=>owner,"name"=>row.get_item("name")?,
        "kind"=>row.get_item("kind")?, "base_url"=>row.get_item("base_url")?,
        "sections"=>PyFrozenSet::new(py,linked)?, "proxied"=>proxied,"shared"=>row.get_item("user_id")?.is_none(),
        "model_options"=>json_decode(&row.get_item("model_options")?)?);
    for flag in [
        "server_only",
        "cleaner",
        "s06",
        "via_cleaner",
        "local_models",
    ] {
        attrs.set_item(flag, row.get_item(flag)?.is_truthy()?)?;
    }
    factory.call((), Some(&attrs))
}

fn endpoint<'py>(conn: &Value<'py>) -> PyResult<Vec<Value<'py>>> {
    ["id", "owner_id", "kind", "base_url"]
        .into_iter()
        .map(|name| conn.getattr(name))
        .collect()
}

#[pyfunction]
pub(super) fn connection_recipient<'py>(
    conn: &Value<'py>,
    model: &Value<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let mut values = endpoint(conn)?;
    for flag in ["cleaner", "s06", "via_cleaner", "routed", "proxied"] {
        values.push(conn.getattr(flag)?);
    }
    if !model.is_none() {
        let options = conn.getattr("model_options")?;
        if let Some(chat) = options.cast::<PyDict>()?.get_item("chat")? {
            let wire = model_api_id(chat.cast()?, model)?;
            if !wire.eq(model)? {
                values.push(wire);
            }
        }
    }
    PyTuple::new(conn.py(), values)
}

#[pyfunction]
pub(super) fn connection_snapshot<'py>(
    conn: &Value<'py>,
    row: &Value<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = conn.py();
    let mut values = endpoint(conn)?;
    values.push(if row.is_none() {
        py.None().into_bound(py)
    } else {
        row.get_item("token_enc")?
    });
    for flag in ["cleaner", "s06", "via_cleaner"] {
        values.push(
            u8::from(conn.getattr(flag)?.is_truthy()?)
                .into_pyobject(py)?
                .into_any(),
        );
    }
    PyTuple::new(py, values)
}

#[pyfunction]
pub(super) fn connection_patch_values<'py>(
    conn: &Value<'py>,
    body: &Value<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let sent = body.getattr("model_fields_set")?;
    let field = |key: &str| -> PyResult<Value<'py>> {
        let val = body.getattr(key)?;
        if !val.is_none() && (key == "s06" || sent.contains(key)?) {
            return Ok(val);
        }
        let old = conn.getattr(key)?;
        if key == "sections" {
            return conn.py().get_type::<PyList>().call1((old,));
        }
        Ok(old)
    };
    let kind = field("kind")?;
    let url = field("base_url")?;
    let kept = kind.eq(conn.getattr("kind")?)?
        && url
            .call_method0("strip")?
            .call_method1("rstrip", ("/",))?
            .eq(conn.getattr("base_url")?)?;
    (kind, url, field("sections")?, field("s06")?, kept).into_pyobject(conn.py())
}

#[pyfunction]
pub(super) fn connection_moved(
    changes: &Dict<'_>,
    conn: &Value<'_>,
    local: &Value<'_>,
    same: bool,
    admin: bool,
) -> PyResult<()> {
    let options = if same {
        moved_options(conn.getattr("model_options")?.cast()?)?
    } else {
        PyDict::new(conn.py())
    };
    changes.set_item("model_options", default_json(&options)?)?;
    let keep = if same && local.is_none() {
        conn.getattr("local_models")?.is_truthy()?
    } else {
        local.is_truthy()?
    };
    changes.set_item("local_models", u8::from(keep && admin))
}

#[pyfunction]
pub(super) fn connection_display(
    item: &Dict<'_>,
    conn: &Value<'_>,
    external: bool,
    cleaner: (Value<'_>, Value<'_>),
    suggestions: &Value<'_>,
    effort: bool,
    controls: &Value<'_>,
) -> PyResult<()> {
    let (forced, configured) = cleaner;
    let switchable =
        external && conn.getattr("kind")?.eq("openai")? && !conn.getattr("s06")?.is_truthy()?;
    item.set_item("external", external)?;
    item.set_item("cleaner_locked", switchable && forced.call0()?.is_truthy()?)?;
    item.set_item(
        "cleaner_offer",
        switchable
            && (conn.getattr("via_cleaner")?.is_truthy()? || configured.call0()?.is_truthy()?),
    )?;
    item.set_item("suggestions", suggestions)?;
    item.set_item("effort", effort)?;
    let shared = conn.getattr("shared")?.is_truthy()?;
    if !controls.is_none() && (!shared || conn.getattr("user_id")?.is_none()) {
        item.set_item("profile_set", controls.get_item(0)?)?;
        item.set_item("local_models", conn.getattr("local_models")?)?;
        item.set_item("admin_model_controls", controls.get_item(1)?)?;
    }
    if shared {
        item.set_item("shared", true)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn section_resolve<'py>(
    available: &Value<'py>,
    chosen: Option<Pair<'py>>,
    connection_id: &Value<'py>,
    model: &Value<'py>,
    title: &str,
) -> PyResult<Pair<'py>> {
    if connection_id.is_none() && !model.is_truthy()? {
        return chosen.ok_or_else(|| {
            PyValueError::new_err((
                "no_model",
                format!("выберите модель в настройках раздела «{title}»"),
                409,
            ))
        });
    }
    section_pair(available, chosen, connection_id, model)?.ok_or_else(|| {
        PyValueError::new_err((
            "model",
            "этой модели нет среди отмеченных в настройках раздела",
            422,
        ))
    })
}

#[pyfunction]
pub(super) fn section_ready<'py>(
    pairs: &Value<'py>,
    server: &Value<'py>,
    dropped: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(pairs.py());
    for pair in pairs.try_iter()? {
        let (key, chosen): Pair = pair?.extract()?;
        let ready = if chosen.is_none() {
            false
        } else {
            let conn = chosen.get_item(0)?;
            if server.contains(&key)? {
                conn.getattr("proxied")?.is_truthy()?
            } else {
                !dropped.call1((conn,))?.is_truthy()?
            }
        };
        out.set_item(key, ready)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn thinking_models<'py>(
    conn: &Value<'py>,
    models: &Value<'py>,
    options: &Dict<'py>,
    host: &str,
    profile: &str,
    spark: bool,
) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(conn.py());
    if !conn.getattr("cleaner")?.is_truthy()? {
        let s06 = conn.getattr("s06")?.is_truthy()?;
        for model in models.try_iter()? {
            let model = model?;
            let wire = model_api_id(options, &model)?;
            let local = spark || model_local(conn, &model, "chat")?;
            if !thinking_mode(wire.extract()?, host, profile, s06, local).is_empty() {
                result.append(model)?;
            }
        }
    }
    Ok(result)
}

#[pyfunction]
fn group_name<'py>(name: &Value<'py>) -> PyResult<Value<'py>> {
    let value = name.call_method0("strip")?;
    let invalid = || PyValueError::new_err("имя группы — от 1 до 60 знаков");
    if !(1..=60).contains(&value.len()?) {
        return Err(invalid());
    }
    for c in value.try_iter()? {
        if c?.lt(" ")? {
            return Err(invalid());
        }
    }
    Ok(value)
}

#[pyfunction]
pub(super) fn token_hint<'py>(secret: &Value<'py>) -> PyResult<Value<'py>> {
    let dots = "…".into_pyobject(secret.py())?;
    if secret.len()? > 8 {
        dots.add(secret.get_item(PySlice::new(secret.py(), -4, isize::MAX, 1))?)
    } else {
        Ok(dots.into_any())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(connection_record, m)?)?;
    m.add_function(wrap_pyfunction!(connection_recipient, m)?)?;
    m.add_function(wrap_pyfunction!(connection_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(connection_patch_values, m)?)?;
    m.add_function(wrap_pyfunction!(connection_moved, m)?)?;
    m.add_function(wrap_pyfunction!(connection_display, m)?)?;
    m.add_function(wrap_pyfunction!(section_resolve, m)?)?;
    m.add_function(wrap_pyfunction!(section_ready, m)?)?;
    m.add_function(wrap_pyfunction!(thinking_models, m)?)?;
    m.add_function(wrap_pyfunction!(group_name, m)?)?;
    m.add_function(wrap_pyfunction!(token_hint, m)?)?;
    Ok(())
}
