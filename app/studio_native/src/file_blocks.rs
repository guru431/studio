//! Контрольные суммы над блоками, полученными от сервера, и проверка предков файла ссылки.
use crate::digests::hex;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use sha2::{Digest, Sha256};
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn zip_sums(blocks: &Value<'_>, sha: bool) -> PyResult<(u32, u64, Option<String>)> {
    zip_blocks(blocks.py(), blocks.try_iter()?, sha)
}

pub(super) fn zip_blocks<'py>(
    py: Python<'py>,
    blocks: impl Iterator<Item = PyResult<Value<'py>>>,
    sha: bool,
) -> PyResult<(u32, u64, Option<String>)> {
    let mut digest = sha.then(Sha256::new);
    let mut crc = crc32fast::Hasher::new();
    let mut size = 0;
    for block in blocks {
        let block = block?;
        let data = block.extract::<&[u8]>()?;
        size += data.len() as u64;
        py.detach(|| {
            crc.update(data);
            if let Some(h) = &mut digest {
                h.update(data);
            }
        });
    }
    Ok((
        crc.finalize(),
        size,
        digest.map(|h| hex(h.finalize().into())),
    ))
}

#[pyfunction]
pub fn file_sha256(blocks: &Value<'_>) -> PyResult<String> {
    sha_blocks(blocks.py(), blocks.try_iter()?)
}

pub(super) fn sha_blocks<'py>(
    py: Python<'py>,
    blocks: impl Iterator<Item = PyResult<Value<'py>>>,
) -> PyResult<String> {
    let mut digest = Sha256::new();
    for block in blocks {
        let block = block?;
        let data = block.extract::<&[u8]>()?;
        py.detach(|| digest.update(data));
    }
    Ok(hex(digest.finalize().into()))
}

#[pyclass]
pub struct LinkDigest {
    expected: Option<u64>,
    size: u64,
    digest: Sha256,
}

#[pymethods]
impl LinkDigest {
    #[new]
    pub(super) fn new(expected: Option<u64>) -> Self {
        Self {
            expected,
            size: 0,
            digest: Sha256::new(),
        }
    }

    pub(super) fn update(&mut self, py: Python<'_>, block: &[u8]) -> PyResult<()> {
        let size = self
            .size
            .checked_add(block.len() as u64)
            .ok_or_else(|| PyValueError::new_err("size"))?;
        if self.expected.is_some_and(|n| size > n) {
            return Err(PyValueError::new_err("size"));
        }
        py.detach(|| self.digest.update(block));
        self.size = size;
        Ok(())
    }

    pub(super) fn finish(&self) -> PyResult<(String, u64)> {
        if self.expected.is_some_and(|n| self.size != n) {
            return Err(PyValueError::new_err("size"));
        }
        Ok((hex(self.digest.clone().finalize().into()), self.size))
    }
}

#[pyfunction]
pub fn project_parent_path<'py>(
    node: &Value<'py>,
    root: &Value<'py>,
    entry: &Value<'py>,
    maximum: usize,
) -> PyResult<String> {
    project_ancestor_path(node, root, maximum, |parent| entry.call1((parent,)))
}

pub(super) fn project_ancestor_path<'py>(
    node: &Value<'py>,
    root: &Value<'py>,
    maximum: usize,
    entry: impl Fn(Value<'py>) -> PyResult<Value<'py>>,
) -> PyResult<String> {
    let invalid = || PyValueError::new_err("path");
    let mut node = node.clone();
    let mut parts = vec![node.get_item("name")?.extract::<String>()?];
    while !node.get_item("id")?.eq(root)? {
        let parent = node.get_item("parent_id")?;
        if !parent.is_truthy()? || parts.len() > maximum {
            return Err(invalid());
        }
        // Сервер повторно сверяет владельца, проект и срок жизни для каждого предка.
        node = entry(parent)?;
        if !node.get_item("media_id")?.is_none() {
            return Err(invalid());
        }
        if !node.get_item("id")?.eq(root)? {
            parts.push(node.get_item("name")?.extract()?);
        }
    }
    parts.reverse();
    Ok(parts.join("/"))
}
