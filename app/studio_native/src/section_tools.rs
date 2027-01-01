//! Карточки инструментов после проверки прав и параметры моделей звука.
use crate::arguments::section_spec;
use crate::mcp_models::section_card;
use crate::media_gateway::diarizes;
use crate::narration::asr_tool_seconds;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Declaration<'py> = (Value<'py>, Dict<'py>, Dict<'py>);
type Sources<'py> = (Dict<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(crate) fn section_offer<'py>(
    section: &str,
    declaration: Declaration<'py>,
    fields: &Dict<'py>,
    has_upload: bool,
    jobs: bool,
    edits: &Value<'py>,
    maximum: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (name, tool, schema) = declaration;
    let transcribe = section == "transcribe";
    let upscale = name.eq("upscale_image")?;
    let edit = section == "photo" && edits.contains(&name)?;
    let Some((schema, files)) =
        section_spec(&schema, fields, has_upload, upscale, edit, transcribe)?
    else {
        return Ok(None);
    };
    let none = tool.py().None().into_bound(tool.py());
    let seconds = asr_tool_seconds(&tool)?;
    section_card(
        &tool,
        &schema,
        &files,
        jobs,
        seconds.as_ref().unwrap_or(&none),
        if transcribe { maximum } else { &none },
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn mcp_rule_block(
    servers: &Value<'_>,
    files: &Value<'_>,
    frame: &str,
    cut: &str,
    limit: usize,
    total: usize,
) -> PyResult<String> {
    let normalize = servers.py().import("unicodedata")?.getattr("normalize")?;
    let mut rules = Vec::new();
    for row in servers.try_iter()? {
        let (name, content): (Value, Value) = row?.extract()?;
        let text = if content.is_truthy()? {
            normalize.call1(("NFC", content))?.extract()?
        } else {
            String::new()
        };
        rules.push((normalize.call1(("NFC", name))?.extract()?, text));
    }
    let mut lines = Vec::new();
    for line in files.try_iter()? {
        let line = line?;
        if line.is_truthy()? {
            lines.push(line.extract()?);
        }
    }
    Ok(crate::instructions::mcp_instructions(
        rules, lines, frame, cut, limit, total,
    ))
}

#[pyfunction]
pub(super) fn diarize_models<'py>(
    conn: &Value<'py>,
    models: &Value<'py>,
    options: &Dict<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(conn.py());
    let kind = conn.getattr("kind")?;
    let s06 = conn.getattr("s06")?.is_truthy()?;
    let empty = PyDict::new(conn.py());
    for model in models.try_iter()? {
        let model = model?;
        let option = options.get_item(&model)?;
        if diarizes(
            kind.extract()?,
            s06,
            model.extract()?,
            option.as_ref().unwrap_or(empty.as_any()),
        ) {
            out.append(model)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn dub_sources<'py>(
    mode: &str,
    choices: &Value<'py>,
    trusted: &Value<'py>,
) -> PyResult<Sources<'py>> {
    let out = PyDict::new(choices.py());
    let mut last = None;
    // Сервер выдаёт подключения последовательно. После отказа не запрашиваем следующую модель.
    for choice in choices.try_iter()? {
        let (kind, (conn, model)): (Value, (Value, Value)) = choice?.extract()?;
        if !trusted.call1((&conn,))?.is_truthy()? || !conn.getattr("proxied")?.is_truthy()? {
            return Err(PyValueError::new_err(
                "Для озвучки по репликам нужны внутренние подключения",
            ));
        }
        out.set_item(
            kind,
            (conn.getattr("id")?, &model, conn.getattr("base_url")?),
        )?;
        last = Some((conn, model));
    }
    let (conn, model) = last.ok_or_else(|| PyValueError::new_err("Нет моделей озвучки"))?;
    if mode == "samples" && !conn.getattr("kind")?.eq("srvllm")? {
        return Err(PyValueError::new_err(
            "Для временных образцов нужен голосовой шлюз",
        ));
    }
    Ok((out, conn, model))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(section_offer, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_rule_block, m)?)?;
    m.add_function(wrap_pyfunction!(diarize_models, m)?)?;
    m.add_function(wrap_pyfunction!(dub_sources, m)?)?;
    Ok(())
}
