//! Проверка возможностей подключённого моста. При обрыве связи отказ выдаёт канал.
use crate::agent_dispatch::engine_error;
use crate::device_catalog::hex_id;
use crate::events::chat_id;
use crate::sqlite::Obj;
use crate::workspace_previews::denied;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn workspace_require_engine(
    link: &Obj<'_>,
    engine: &str,
    refuse: &Obj<'_>,
) -> PyResult<()> {
    let hello = if link.is_none() {
        link.clone()
    } else {
        link.getattr("hello")?
    };
    if let Some(reason) = engine_error(&hello, engine)? {
        return Err(denied(refuse, 409, "unsupported", &reason));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_require_feature(
    link: &Obj<'_>,
    engine: Option<&str>,
    feature: &str,
    refuse: &Obj<'_>,
) -> PyResult<()> {
    if link.is_none() {
        return Ok(());
    }
    let py = link.py();
    let hello = link.getattr("hello")?;
    if let Some(engine) = engine {
        let catalog = hello.call_method1("get", (engine, PyDict::new(py)))?;
        let features = catalog.call_method1("get", ("features", PyTuple::empty(py)))?;
        if !features.contains(feature)? {
            return Err(denied(
                refuse,
                409,
                "unsupported",
                "Этот режим или действие недоступны у выбранного помощника",
            ));
        }
    } else if !hello
        .call_method1("get", (feature,))?
        .is(PyBool::new(py, true))
    {
        return Err(denied(
            refuse,
            409,
            "unsupported",
            "Обновите мост на компьютере для этой возможности",
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_identifier<'py>(
    value: &Obj<'py>,
    project: bool,
    refuse: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if project {
        if !hex_id(value, 16) {
            return Err(denied(refuse, 422, "project", "неверный проект"));
        }
    } else if !chat_id(value) {
        return Err(denied(refuse, 422, "chat", "неверный чат"));
    }
    Ok(value.clone())
}

#[pyfunction]
pub(super) fn workspace_check_turn(
    link: &Obj<'_>,
    args: &Dict<'_>,
    data: &Obj<'_>,
    refuse: &Obj<'_>,
) -> PyResult<()> {
    if let Some(turn) = args.get_item("studio_turn")? {
        if link
            .getattr("hello")?
            .call_method1("get", ("android_v1",))?
            .is_truthy()?
            && data.call_method1("get", ("turn",))?.ne(turn)?
        {
            return Err(denied(
                refuse,
                409,
                "conflict",
                "Проверьте принятый ход в истории телефона",
            ));
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_mirror_support(
    link: &Obj<'_>,
    capability: &str,
    discovery: bool,
) -> PyResult<bool> {
    if !link.is_truthy()? {
        return Ok(false);
    }
    let hello = link.getattr("hello")?;
    if discovery {
        Ok(hello
            .call_method1("get", ("project_mirror",))?
            .is_truthy()?
            && hello.call_method1("get", (capability,))?.is_truthy()?)
    } else {
        Ok(hello
            .call_method1("get", (capability,))?
            .is(PyBool::new(link.py(), true)))
    }
}

#[pyfunction]
fn workspace_image_tag(parser: &Obj<'_>, tag: &str, attrs: &Obj<'_>, limit: usize) -> PyResult<()> {
    if !matches!(tag, "img" | "a") {
        return Ok(());
    }
    let tags = parser.getattr("tags")?;
    if tags.len()? >= limit {
        return Ok(());
    }
    let original = parser.call_method0("get_starttag_text")?;
    let replacement = parser
        .getattr("references")?
        .call_method1("rewrite", (tag, attrs, &original))?;
    if !replacement.is_none() {
        let (row, col): (usize, usize) = parser.call_method0("getpos")?.extract()?;
        tags.call_method1("append", ((row, col, original.len()?, replacement),))?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_require_engine, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_require_feature, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_identifier, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_check_turn, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_mirror_support, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_image_tag, m)?)?;
    Ok(())
}
