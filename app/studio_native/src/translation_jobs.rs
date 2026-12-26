//! Задания перевода. Строки хранилища, фрагменты MCP, глоссарий и двуязычная выдача.
use crate::generation::stream_json;
use crate::reading::photo_heads;
use crate::text::{
    glossary_indices, repeats, space, split_translation, translation_tail, trim,
    unwrap_translation, without_echo,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Pieces = Vec<(String, String)>;
type Row<'py> = (Value<'py>, usize, String, String, Option<Value<'py>>);

#[pyfunction]
pub fn translation_name(text: &str, maximum: usize) -> String {
    let line = trim(text.split_once('\n').map_or(text, |(s, _)| s));
    match line.char_indices().nth(maximum) {
        Some((index, _)) => format!("{}…", line[..index].trim_end_matches(space)),
        None => line.to_owned(),
    }
}

#[pyfunction]
pub fn translation_normalize<'py>(py: Python<'py>, text: &str) -> PyResult<Value<'py>> {
    let normal = py.import("unicodedata")?.getattr("normalize")?;
    let value = if text.contains('\r') {
        normal.call1(("NFC", text.replace("\r\n", "\n").replace('\r', "\n")))?
    } else {
        normal.call1(("NFC", text))?
    };
    value.call_method0("strip")
}

#[pyfunction]
pub fn translation_answer(
    py: Python<'_>,
    answer: &str,
    source: &str,
    context: &str,
) -> PyResult<String> {
    let unwrapped = trim(unwrap_translation(answer, source));
    let value = py
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", unwrapped))?;
    Ok(without_echo(value.extract()?, context).to_owned())
}

#[pyfunction]
pub fn translation_languages<'py>(languages: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    languages
        .iter()
        .map(|(code, names)| Ok(obj!(languages.py(), "code"=>code, "name"=>names.get_item(0)?)))
        .collect()
}

#[pyfunction]
pub fn translation_target<'a>(source: &str, target: &'a str) -> &'a str {
    if source != target {
        target
    } else if target == "en" {
        "ru"
    } else {
        "en"
    }
}

#[pyfunction]
pub fn translation_terms<'py>(
    glossary: &Value<'py>,
    text: &Value<'py>,
    stem: usize,
) -> PyResult<Vec<Value<'py>>> {
    let mut pairs = Vec::new();
    let mut keys = Vec::new();
    for pair in glossary.try_iter()? {
        let pair = pair?;
        if pair.len()? != 2 {
            return Err(PyValueError::new_err("glossary"));
        }
        keys.push(
            pair.get_item(0)?
                .call_method0("strip")?
                .call_method0("casefold")?
                .extract()?,
        );
        pairs.push(pair);
    }
    let folded = text.call_method0("casefold")?;
    Ok(glossary_indices(text.py(), folded.extract()?, keys, stem)
        .into_iter()
        .map(|i| pairs[i].clone())
        .collect())
}

#[pyfunction]
pub fn translation_glossary<'py>(
    pairs: &Value<'py>,
    tone: &Value<'py>,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = pairs.py();
    let mut values = Vec::new();
    for pair in pairs.try_iter()? {
        let pair = pair?;
        values.push(obj!(py,"term"=>pair.get_item(0)?,"translation"=>pair.get_item(1)?));
    }
    Ok(obj!(py,"tone"=>tone,"glossary"=>values,"max"=>maximum))
}

#[pyfunction]
pub fn translation_rows<'py>(
    tid: &Value<'py>,
    source: &Value<'py>,
    blocks: &Value<'py>,
    maximum: usize,
) -> PyResult<Vec<Row<'py>>> {
    let py = tid.py();
    let mut rows = Vec::new();
    if !blocks.is_none() {
        let dumps = py.import("json")?.getattr("dumps")?;
        for (i, block) in blocks.try_iter()?.enumerate() {
            let block = block?;
            let source = block.get_item("source")?.extract()?;
            let data = dumps.call1((block.get_item("box")?,))?;
            rows.push((tid.clone(), i + 1, source, "\n".to_owned(), Some(data)));
        }
    } else if source.is_truthy()? {
        for (part, sep) in split_translation(py, source.extract()?, maximum)? {
            rows.push((tid.clone(), rows.len() + 1, part, sep, None));
        }
    }
    Ok(rows)
}

#[pyfunction]
pub fn translation_parts<'py>(rows: &Value<'py>, repeat: bool) -> PyResult<Vec<Dict<'py>>> {
    let py = rows.py();
    let mut out = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let source = row.get_item("source")?;
        let raw = row.get_item("box")?;
        let layout = if repeat || raw.is_truthy()? {
            Some(stream_json(py, raw.extract()?)?)
        } else {
            None
        };
        let item = if repeat {
            obj!(py, "source"=>source,"box"=>layout)
        } else {
            let item = obj!(py, "n"=>row.get_item("n")?, "sep"=>row.get_item("sep")?, "box"=>layout,
                "text"=>row.get_item("text")?, "state"=>row.get_item("state")?, "detail"=>row.get_item("detail")?);
            if !source.is_none() {
                item.set_item("source", source)?;
            }
            item
        };
        out.push(item);
    }
    Ok(out)
}

#[pyfunction]
pub fn translation_previews<'py>(parts: &Value<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let py = parts.py();
    let out = PyDict::new(py);
    let mut group = PyList::empty(py);
    let mut key = None::<String>;
    for part in parts.try_iter()? {
        let part = part?;
        let id = part.get_item("translation_id")?.extract::<String>()?;
        if let Some(current) = key.as_ref().filter(|k| **k != id) {
            out.set_item(current, photo_heads(&group, maximum)?)?;
            group = PyList::empty(py);
        }
        key = Some(id);
        group.append(part)?;
    }
    if let Some(current) = key {
        out.set_item(current, photo_heads(&group, maximum)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn translation_pairs(parts: &Value<'_>) -> PyResult<Pieces> {
    let mut pairs = Vec::new();
    for part in parts.try_iter()? {
        let part = part?;
        if !part.get_item("state")?.eq("done")? {
            break;
        }
        let field = |key: &str| {
            Ok::<_, PyErr>(
                part.get_item(key)?
                    .extract::<Option<String>>()?
                    .unwrap_or_default(),
            )
        };
        pairs.push((field("source")?, field("text")?));
    }
    Ok(pairs)
}

#[pyfunction]
pub fn translation_context(
    previous: &Value<'_>,
    source: &str,
    limit: usize,
    count: usize,
) -> PyResult<String> {
    if previous.is_none() || repeats(previous.get_item("source")?.extract()?, source) {
        return Ok(String::new());
    }
    let text = previous.get_item("text")?;
    Ok(translation_tail(
        text.extract::<Option<&str>>()?.unwrap_or_default(),
        limit,
        count,
    ))
}

#[pyfunction]
pub fn translation_mcp<'py>(
    text: &str,
    properties: &Dict<'py>,
    arguments: &Dict<'py>,
) -> PyResult<(Pieces, bool, Value<'py>)> {
    let py = properties.py();
    let schema = |key: &str| -> PyResult<Dict<'py>> {
        Ok(properties
            .get_item(key)?
            .map(|v| v.cast_into::<PyDict>())
            .transpose()?
            .unwrap_or_else(|| PyDict::new(py)))
    };
    let maximum = schema("text")?
        .get_item("maxLength")?
        .filter(|v| v.is_exact_instance_of::<PyInt>())
        .and_then(|v| v.extract::<usize>().ok())
        .filter(|&n| n > 0 && n < text.chars().count());
    let pieces = if let Some(limit) = maximum {
        split_translation(py, text, limit)?
    } else {
        vec![(text.to_owned(), String::new())]
    };
    let schema = schema("instructions")?;
    let string = schema.call_method1("get", ("type",))?.eq("string")?;
    let free = string
        && !schema.contains("enum")?
        && !schema.contains("const")?
        && !schema.contains("pattern")?;
    let user = arguments
        .get_item("instructions")?
        .or(schema
            .get_item("default")?
            .filter(|v| v.is_instance_of::<PyString>()))
        .unwrap_or_else(|| PyString::new(py, "").into_any());
    if string && !user.is_instance_of::<PyString>() {
        return Err(PyValueError::new_err(
            "Значение «instructions» должно быть строкой",
        ));
    }
    Ok((pieces, free, user))
}

#[pyfunction]
pub fn translation_values<'py>(
    arguments: &Dict<'py>,
    text: &str,
    origin: &str,
    lang: &str,
    instructions: &Value<'py>,
    extra: &str,
) -> PyResult<Dict<'py>> {
    let values = arguments.copy()?;
    values.set_item("text", text)?;
    for key in ["source_lang", "source_language"] {
        values.set_item(key, origin)?;
    }
    for key in ["target_lang", "target_language"] {
        values.set_item(key, lang)?;
    }
    if !extra.is_empty() {
        let user = instructions.extract::<&str>()?;
        if user.is_empty() {
            values.set_item("instructions", extra)?;
        } else {
            values.set_item("instructions", format!("{user}\n\n{extra}"))?;
        }
    }
    Ok(values)
}
