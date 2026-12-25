//! Ссылки на растровые изображения проекта внутри HTML. Доступ к файлам проверяет сервер.
use crate::selection::escape;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::HashSet;

#[pyclass]
pub struct ImageReferences {
    directory: String,
    path_max: usize,
    max_images: usize,
    max_refs: usize,
    suffixes: Vec<String>,
    paths: Vec<(String, Vec<String>)>,
    seen: HashSet<String>,
}

impl ImageReferences {
    fn add(&mut self, py: Python<'_>, value: &str) -> PyResult<bool> {
        if self.seen.contains(value) {
            return Ok(true);
        }
        if self.seen.len() >= self.max_refs
            || value.chars().count() > self.path_max
            || value.chars().any(char::is_control)
        {
            return Ok(false);
        }
        let parser = py.import("urllib.parse")?;
        let url = parser.call_method1("urlsplit", (value,))?;
        if url.getattr("scheme")?.is_truthy()? || url.getattr("netloc")?.is_truthy()? {
            return Ok(false);
        }
        let path = parser
            .call_method1("unquote", (url.getattr("path")?, "utf-8", "strict"))?
            .extract::<String>()?;
        let lower = path.to_lowercase();
        if path.starts_with('/')
            || path.contains('\\')
            || path.chars().any(char::is_control)
            || !self.suffixes.iter().any(|s| lower.ends_with(s))
        {
            return Ok(false);
        }
        let mut parts: Vec<_> = self
            .directory
            .split('/')
            .filter(|s| !s.is_empty())
            .collect();
        for part in path.split('/') {
            match part {
                "" | "." => (),
                ".." => {
                    if parts.pop().is_none() {
                        return Ok(false);
                    }
                }
                _ => parts.push(part),
            }
        }
        let path = parts.join("/");
        if path.chars().count() > self.path_max {
            return Ok(false);
        }
        if let Some((_, aliases)) = self.paths.iter_mut().find(|(k, _)| *k == path) {
            aliases.push(value.into());
        } else if self.paths.len() < self.max_images {
            self.paths.push((path, vec![value.into()]));
        } else {
            return Ok(false);
        }
        self.seen.insert(value.into());
        Ok(true)
    }
}

#[pymethods]
impl ImageReferences {
    #[new]
    fn new(
        directory: String,
        path_max: usize,
        max_images: usize,
        max_refs: usize,
        suffixes: Vec<String>,
    ) -> Self {
        Self {
            directory,
            path_max,
            max_images,
            max_refs,
            suffixes,
            paths: vec![],
            seen: HashSet::new(),
        }
    }

    fn rewrite(
        &mut self,
        py: Python<'_>,
        tag: &str,
        attrs: Vec<(String, Option<String>)>,
        original: &str,
    ) -> PyResult<Option<String>> {
        let attribute = match tag {
            "a" => "href",
            "img" => "src",
            _ => return Ok(None),
        };
        let Some(value) = attrs
            .iter()
            .find(|(k, _)| k == attribute)
            .and_then(|(_, v)| v.as_deref())
        else {
            return Ok(None);
        };
        match self.add(py, value) {
            Ok(true) => (),
            Ok(false) => return Ok(None),
            Err(err) if err.is_instance_of::<PyValueError>(py) => return Ok(None),
            Err(err) => return Err(err),
        }
        let marker = format!("data-studio-visualization-{attribute}");
        let mut out = format!("<{tag}");
        for (k, v) in &attrs {
            if k == attribute || k == &marker {
                continue;
            }
            out.push(' ');
            escape(&mut out, k, false);
            if let Some(v) = v {
                out.push_str("=\"");
                escape(&mut out, v, false);
                out.push('"');
            }
        }
        out.push(' ');
        out.push_str(&marker);
        out.push_str("=\"");
        escape(&mut out, value, false);
        out.push('"');
        if tag == "a" {
            out.push_str(" href=\"#\"");
        }
        out.push_str(if original.ends_with("/>") { "/>" } else { ">" });
        Ok(Some(out))
    }

    fn mapping<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        for (path, aliases) in &self.paths {
            out.set_item(path, aliases)?;
        }
        Ok(out)
    }
}
