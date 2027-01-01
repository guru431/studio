//! Снимок версии, статические импорты и шаблоны из одного набора байтов.
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

use crate::http_views::{static_entry, static_reply};
use crate::prompt_rules::static_targets;
use pyo3::exceptions::PyValueError;
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};

struct Snapshot<'py> {
    entries: Dict<'py>,
    digest: Sha256,
}

impl<'py> Snapshot<'py> {
    fn new(py: Python<'py>) -> Self {
        Self {
            entries: PyDict::new(py),
            digest: Sha256::new(),
        }
    }

    fn insert(
        &mut self,
        name: &str,
        raw: &Bound<'py, PyBytes>,
        guess: &Value<'py>,
    ) -> PyResult<()> {
        self.digest.update(name.as_bytes());
        self.digest.update([0]);
        self.digest.update(raw.as_bytes());
        let mime = if name.ends_with(".js") || name.ends_with(".mjs") {
            Some("text/javascript".to_owned())
        } else {
            guess
                .call1((name,))?
                .get_item(0)?
                .extract::<Option<String>>()?
        };
        self.entries
            .set_item(name, static_entry(raw, mime.as_deref())?)
    }

    fn finish(self) -> (String, Dict<'py>) {
        (
            format!("{:x}", self.digest.finalize())[..12].to_owned(),
            self.entries,
        )
    }
}

#[pyfunction]
fn static_snapshot<'py>(entries: &Value<'py>, guess: &Value<'py>) -> PyResult<(String, Dict<'py>)> {
    let mut snapshot = Snapshot::new(entries.py());
    for row in entries.try_iter()? {
        let row = row?;
        let path = row.get_item(0)?;
        let name = path.extract::<&str>()?;
        let bytes = row.get_item(1)?;
        let raw = bytes.cast::<PyBytes>()?;
        snapshot.insert(name, raw, guess)?;
    }
    Ok(snapshot.finish())
}

// Сортировка pathlib идёт по компонентам, на Windows — без учёта регистра.
// Относительное имя входит в хеш, разыменованный путь нужен только для чтения.
fn static_files(root: &Path) -> std::io::Result<Vec<(String, PathBuf)>> {
    let mut files = Vec::new();
    let mut pending = vec![(root.to_owned(), String::new())];
    while let Some((directory, prefix)) = pending.pop() {
        for entry in std::fs::read_dir(&directory)? {
            let entry = entry?;
            let path = entry.path();
            let kind = entry.file_type()?;
            let Some(name) = entry.file_name().to_str().map(|n| format!("{prefix}{n}")) else {
                return Err(std::io::Error::from(std::io::ErrorKind::InvalidData));
            };
            if kind.is_dir() {
                #[cfg(windows)]
                {
                    use std::os::windows::fs::MetadataExt;
                    // Точки соединения каталогов могут ссылаться на родителя.
                    if entry.metadata()?.file_attributes() & 0x400 != 0 {
                        continue;
                    }
                }
                if path.canonicalize()?.starts_with(root) {
                    pending.push((path, format!("{name}/")));
                }
            } else if kind.is_file() || (kind.is_symlink() && path.is_file()) {
                let resolved = path.canonicalize()?;
                if resolved.starts_with(root) {
                    files.push((name, resolved));
                }
            }
        }
    }
    files.sort_by_cached_key(|(name, _)| {
        name.split('/')
            .map(|part| {
                if cfg!(windows) {
                    part.to_lowercase()
                } else {
                    part.to_owned()
                }
            })
            .collect::<Vec<_>>()
    });
    Ok(files)
}

#[pyfunction]
fn static_directory<'py>(directory: PathBuf, guess: &Value<'py>) -> PyResult<(String, Dict<'py>)> {
    let py = guess.py();
    let files = py.detach(|| static_files(&directory.canonicalize()?))?;
    let mut snapshot = Snapshot::new(py);
    for (name, path) in files {
        let raw = py.detach(|| std::fs::read(path))?;
        snapshot.insert(&name, &PyBytes::new(py, &raw), guess)?;
    }
    Ok(snapshot.finish())
}

#[pyfunction]
fn static_response<'py>(
    assets: &Dict<'py>,
    path: &str,
    scope: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = assets.py();
    let module = py.import("static_assets")?;
    let reply = match static_reply(assets, path, scope) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let status = e.value(py).getattr("args")?.get_item(0)?;
            return Err(PyErr::from_value(
                module.call_method1("HTTPException", (status,))?,
            ));
        }
        reply => reply?,
    };
    module.call_method("Response",(reply.get_item(1)?,),Some(&obj!(py,
        "status_code"=>reply.get_item(0)?,"media_type"=>reply.get_item(2)?,"headers"=>reply.get_item(3)?)))
}

#[pyfunction]
fn snapshot_text(assets: &Dict<'_>, name: &str) -> PyResult<String> {
    let record = assets.as_any().get_item(name)?;
    let raw = record.get_item(0)?;
    let source = std::str::from_utf8(raw.extract::<&[u8]>()?)?;
    Ok(source.replace("\r\n", "\n").replace('\r', "\n"))
}

fn invalid() -> PyErr {
    PyValueError::new_err("Invalid local module dependency")
}

// Разрешаем импорты в пространстве имён снимка, без повторного чтения дерева
// после возможной смены каталога при выкладке.
fn child_path(parent: &str, absolute: bool, target: &str) -> PyResult<String> {
    if target.starts_with('/') {
        return Err(invalid());
    }
    let mut parts = Vec::new();
    if !absolute {
        parts.extend(parent.split('/'));
        parts.pop();
    }
    for part in target.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                parts.pop().ok_or_else(invalid)?;
            }
            _ => parts.push(part),
        }
    }
    Ok(parts.join("/"))
}

#[pyfunction]
fn snapshot_preloads<'py>(assets: &Dict<'py>, sections: Vec<String>) -> PyResult<Dict<'py>> {
    let mut cache = HashMap::<String, Vec<String>>::new();
    let mut visit = |entries: &[&str]| -> PyResult<BTreeSet<String>> {
        let mut pending = entries
            .iter()
            .map(|name| format!("js/{name}.js"))
            .collect::<Vec<_>>();
        let mut found = BTreeSet::new();
        while let Some(name) = pending.pop() {
            if !found.insert(name.clone()) {
                continue;
            }
            if let Some(children) = cache.get(&name) {
                pending.extend(children.iter().cloned());
                continue;
            }
            if !assets.contains(&name)? {
                return Err(invalid());
            }
            let source = snapshot_text(assets, &name)?;
            let children = static_targets(&source)
                .into_iter()
                .map(|(absolute, target)| child_path(&name, absolute, &target))
                .collect::<PyResult<Vec<_>>>()?;
            pending.extend(children.iter().cloned());
            cache.insert(name, children);
        }
        Ok(found)
    };
    let shell = visit(&["app", "lock-start"])?;
    let out = PyDict::new(assets.py());
    out.set_item("shell", shell.iter().collect::<Vec<_>>())?;
    for name in sections {
        let group = visit(&[&name])?;
        out.set_item(name, group.difference(&shell).collect::<Vec<_>>())?;
    }
    out.set_item(
        "markdown",
        vec![
            "vendor/marked.min.js",
            "vendor/purify.min.js",
            "vendor/highlight.min.js",
        ],
    )?;
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(static_directory, m)?)?;
    m.add_function(wrap_pyfunction!(static_response, m)?)?;
    m.add_function(wrap_pyfunction!(static_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_text, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_preloads, m)?)?;
    Ok(())
}
