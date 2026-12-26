//! Представление событий и временных визуализаций для одного наблюдателя.
use crate::project_files::unsent_messages;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use regex::Regex;
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn receipt_response<'py>(op: &str, data: &Dict<'py>) -> PyResult<Dict<'py>> {
    if op == "turn" {
        let turn = data
            .get_item("turn")?
            .filter(|v| v.is_instance_of::<PyString>());
        return Ok(obj!(data.py(), "repeat" => "turn", "turn" => turn));
    }
    let result = data.copy()?;
    result.set_item("repeat", "steer")?;
    Ok(result)
}

// Событие может одновременно читать владелец. Меняем только копию для участника.
fn hide_overlay(data: &Dict<'_>) -> PyResult<()> {
    if data.contains("overlay")? {
        data.del_item("overlay")?;
    }
    if let Some(settings) = data
        .get_item("settings")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    {
        let copy = settings.copy()?;
        if copy.contains("overlay")? {
            copy.del_item("overlay")?;
        }
        data.set_item("settings", copy)?;
    }
    Ok(())
}

#[pyfunction]
pub fn without_overlay<'py>(data: &Dict<'py>) -> PyResult<Dict<'py>> {
    let result = data.copy()?;
    hide_overlay(&result)?;
    Ok(result)
}

#[pyfunction]
pub fn bridge_sse(event: &str, data: &Value<'_>) -> PyResult<String> {
    // Сохраняем представление чисел и одиночных суррогатов кодировщика Python.
    let py = data.py();
    let options = obj!(py, "ensure_ascii" => true, "allow_nan" => false);
    let json = py
        .import("json")?
        .call_method("dumps", (data,), Some(&options))?;
    Ok(format!(
        "event: {event}\ndata: {}\n\n",
        json.extract::<&str>()?
    ))
}

#[pyfunction]
pub fn bridge_event_line<'py>(
    event: &Dict<'py>,
    user_id: &Value<'py>,
    shared: bool,
) -> PyResult<Option<String>> {
    let py = event.py();
    let name = event.as_any().get_item("k")?;
    let kind = name.extract::<&str>()?;
    let data = event.copy()?;
    data.del_item("k")?;
    if kind == "done" {
        if let Some(items) = data.get_item("unsent")? {
            data.set_item("unsent", unsent_messages(&items, user_id)?)?;
        }
    } else if shared && matches!(kind, "settings" | "snapshot") {
        hide_overlay(&data)?;
    }
    match bridge_sse(kind, &data) {
        Ok(line) => Ok(Some(line)),
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok((kind == "done").then(|| "event: done\ndata: {}\n\n".to_owned()))
        }
        Err(e) => Err(e),
    }
}

fn drive(s: &str) -> bool {
    matches!(s.as_bytes(), [b'a'..=b'z' | b'A'..=b'Z', b':', ..])
}

#[pyfunction]
pub fn preview_directory(
    py: Python<'_>,
    source: &str,
    project_dir: &str,
) -> PyResult<Option<String>> {
    let mut source = source.replace('\\', "/");
    if source.starts_with('/') || drive(&source) {
        let root = project_dir.replace('\\', "/");
        // Мост и сервер могут работать на разных ОС. Сохраняем правила UNC и регистра pathlib.
        let flavor = if root.starts_with("//") || drive(&root) {
            "PureWindowsPath"
        } else {
            "PurePosixPath"
        };
        let path = py.import("pathlib")?.getattr(flavor)?;
        let base = path.call1((root,))?;
        if !base.call_method0("is_absolute")?.is_truthy()? {
            return Ok(None);
        }
        source = match path.call1((source,))?.call_method1("relative_to", (base,)) {
            Ok(p) => p.call_method0("as_posix")?.extract()?,
            Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
            Err(e) => return Err(e),
        };
    }
    if source.split('/').any(|p| matches!(p, "" | "." | "..")) {
        return Ok(None);
    }
    Ok(Some(
        source.rsplit_once('/').map_or("", |(dir, _)| dir).into(),
    ))
}

#[pyfunction]
pub fn preview_fragment(
    fragment: &str,
    tags: Vec<(usize, usize, usize, String)>,
) -> PyResult<String> {
    // HTMLParser считает столбцы и длину в символах, а не в байтах UTF-8.
    let mut out = String::with_capacity(fragment.len());
    let mut rest = fragment.chars();
    let mut position = (1, 0);
    for (row, column, size, replacement) in tags {
        let before = rest.as_str();
        while position < (row, column) {
            match rest.next() {
                Some('\n') => position = (position.0 + 1, 0),
                Some(_) => position.1 += 1,
                None => return Err(PyValueError::new_err("invalid tag position")),
            }
        }
        out.push_str(&before[..before.len() - rest.as_str().len()]);
        out.push_str(&replacement);
        for ch in rest.by_ref().take(size) {
            if ch == '\n' {
                position = (position.0 + 1, 0);
            } else {
                position.1 += 1;
            }
        }
    }
    out.push_str(rest.as_str());
    Ok(out)
}

#[pyfunction]
pub fn preview_policy(external: bool, cdns: &str, fonts: &str) -> String {
    let libraries = if external {
        format!(" {cdns}")
    } else {
        String::new()
    };
    let styles = if external {
        format!("{libraries} {fonts}")
    } else {
        String::new()
    };
    format!(
        "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' 'self'{libraries}; \
        style-src 'unsafe-inline'{styles}; img-src data: blob:; \
        font-src data:{styles}; media-src data: blob:; connect-src data: blob:; \
        worker-src blob:; frame-src 'none'; object-src 'none'; base-uri 'none'; \
        form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts"
    )
}

#[pyfunction]
pub fn preview_document(
    header: &str,
    fragment: &str,
    images: &Value<'_>,
    lucide: &str,
    image_script: &str,
) -> PyResult<String> {
    static ICONS: LazyLock<Regex> = LazyLock::new(|| Regex::new("(?i)luc[iİı]de").unwrap());
    let mut out = String::with_capacity(header.len() + fragment.len() + 256);
    out.push_str(header);
    out.push_str(fragment);
    if ICONS.is_match(fragment) {
        out.push_str(&format!("\n<script src=\"{lucide}\"></script>\n"));
        out.push_str(
            "<script>globalThis.lucide?.createIcons({attrs:{width:16,height:16}});</script>",
        );
    }
    if images.is_truthy()? {
        // Исходный атрибут в JSON не должен закрыть script.
        let json = images
            .py()
            .import("json")?
            .call_method1("dumps", (images,))?;
        out.push_str("<script type=\"application/json\">");
        out.push_str(&json.extract::<&str>()?.replace('<', r"\u003c"));
        out.push_str(&format!(
            "</script><script src=\"{image_script}\"></script>"
        ));
    }
    out.push_str("\n</body></html>");
    Ok(out)
}
