//! Локальные настройки провайдеров. Выдаём только данные выбранной модели.
//! Чтение файлов и проверка адресата запроса остаются на стороне адаптеров.
use super::get;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use regex::Regex;
use std::sync::LazyLock;

// Пропускаем строки целиком, в том числе URL, экранированные кавычки и запятые.
// После удаления комментариев ещё раз проверяем запятые перед закрывающей скобкой.
fn strip_jsonc(text: &str) -> String {
    static TOKENS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#""(?:\\.|[^"\\])*"|//[^\r\n]*|/\*(?s:.*?)\*/|,"#).unwrap());
    let mut output = String::with_capacity(text.len());
    let mut copied = 0;
    for token in TOKENS.find_iter(text) {
        if token.as_str().starts_with('"')
            || token.as_str() == "," && !text[token.end()..].trim_start().starts_with(['}', ']'])
        {
            continue;
        }
        output.push_str(&text[copied..token.start()]);
        copied = token.end();
    }
    output.push_str(&text[copied..]);
    output
}

#[pyfunction]
fn opencode_jsonc(text: &str) -> String {
    strip_jsonc(&strip_jsonc(text))
}

type Setting<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>, Bound<'py, PyAny>);

#[pyfunction]
fn opencode_selection<'py>(
    documents: &Bound<'py, PyAny>,
    model: &Bound<'py, PyAny>,
    folder: &Bound<'py, PyAny>,
) -> PyResult<Option<Setting<'py>>> {
    let py = documents.py();
    let providers = PyDict::new(py);
    let mut default = py.None().into_bound(py);
    for pair in documents.try_iter()? {
        let pair = pair?;
        let (raw, parent): (Bound<'py, PyDict>, Bound<'py, PyAny>) = pair.extract()?;
        if let Some(selected) = raw.get_item("model")? {
            default = selected;
        }
        for field in ["provider", "providers"] {
            if let Some(entries) = raw.get_item(field)? {
                for (id, provider) in entries.cast::<PyDict>()? {
                    if provider.is_instance_of::<PyDict>() {
                        providers.set_item(id, (provider, &parent))?;
                    }
                }
            }
        }
    }
    let chosen = if model.is_truthy()? { model } else { &default };
    if !chosen.is_instance_of::<PyString>() || !chosen.contains("/")? {
        return Ok(None);
    }
    let id = chosen.call_method1("partition", ("/",))?.get_item(0)?;
    let Some(pair) = providers.get_item(&id)? else {
        return Ok(Some((id, PyDict::new(py).into_any(), folder.clone())));
    };
    let provider = pair.get_item(0)?;
    let mut settings = get(&provider, "settings")?;
    if !settings.is_truthy()? {
        settings = get(&provider, "options")?;
    }
    if !settings.is_truthy()? {
        settings = PyDict::new(py).into_any();
    }
    Ok(Some((id, settings, pair.get_item(1)?)))
}

fn dotenv_pair(line: &str) -> Option<(&str, &str)> {
    let line = line.trim();
    let line = line
        .strip_prefix("export ")
        .map(str::trim_start)
        .unwrap_or(line);
    let (name, value) = line.split_once('=')?;
    Some((name.trim(), value.trim().trim_matches(['\'', '"'])))
}

#[pyfunction]
fn deepseek_env_names<'py>(text: &Bound<'py, PyString>) -> PyResult<Bound<'py, PySet>> {
    let names = PySet::empty(text.py())?;
    for line in text.call_method0("splitlines")?.cast::<PyList>()? {
        let line = line.extract::<String>()?;
        if let Some((name, value)) = dotenv_pair(&line)
            && !name.starts_with('#')
            && !value.is_empty()
        {
            names.add(name)?;
        }
    }
    Ok(names)
}

#[pyfunction]
fn deepseek_env_value(text: &Bound<'_, PyString>, name: &str) -> PyResult<Option<String>> {
    let mut found = None;
    for line in text.call_method0("splitlines")?.cast::<PyList>()? {
        let line = line.extract::<String>()?;
        if let Some((key, value)) = dotenv_pair(&line)
            && key == name
        {
            found = (!value.is_empty()).then(|| value.to_owned());
        }
    }
    Ok(found)
}

fn simple_value(raw: &str) -> Option<&str> {
    let raw = raw.trim();
    let value = if let Some(quote @ ('\'' | '"')) = raw.chars().next() {
        raw[1..].split_once(quote)?.0
    } else {
        let comment = raw
            .match_indices('#')
            .find(|(i, _)| raw[..*i].ends_with(char::is_whitespace));
        raw[..comment.map_or(raw.len(), |(i, _)| i)].trim()
    };
    if !(1..=512).contains(&value.len())
        || !value.bytes().all(|c| c.is_ascii_graphic())
        || b"|>[{&*!%@`".contains(&value.as_bytes()[0])
    {
        return None;
    }
    Some(value)
}

#[pyfunction]
fn deepseek_reference(text: &Bound<'_, PyString>, name: &str) -> PyResult<Option<String>> {
    static HEADER: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^refs\s*:\s*(?:#.*)?$").unwrap());
    static ENTRY: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]*(.*)$").unwrap());
    let mut inside = false;
    for line in text.call_method0("splitlines")?.cast::<PyList>()? {
        let line = line.extract::<String>()?;
        let line = line.trim_end();
        if line.is_empty() || line.trim_start().starts_with('#') {
            continue;
        }
        if !line.starts_with(char::is_whitespace) {
            inside = HEADER.is_match(line);
            continue;
        }
        if inside
            && let Some(entry) = ENTRY.captures(line)
            && &entry[1] == name
        {
            return Ok(simple_value(&entry[2]).map(str::to_owned));
        }
    }
    Ok(None)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(opencode_jsonc, module)?)?;
    module.add_function(wrap_pyfunction!(opencode_selection, module)?)?;
    module.add_function(wrap_pyfunction!(deepseek_env_names, module)?)?;
    module.add_function(wrap_pyfunction!(deepseek_env_value, module)?)?;
    module.add_function(wrap_pyfunction!(deepseek_reference, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn comments_after_commas_and_inside_values() {
        let input = r#"{"url":"https://example.test/a/*b*/","text":"\"//,}",/* tail */}"#;
        assert_eq!(
            opencode_jsonc(input),
            r#"{"url":"https://example.test/a/*b*/","text":"\"//,}"}"#
        );
    }

    #[test]
    fn literal_values_only() {
        assert_eq!(simple_value("'sample' # note"), Some("sample"));
        assert_eq!(simple_value("text#suffix # note"), Some("text#suffix"));
        assert_eq!(simple_value("[list]"), None);
        assert_eq!(simple_value("two words"), None);
        assert_eq!(
            dotenv_pair(" export NAME='sample' "),
            Some(("NAME", "sample"))
        );
    }
}
