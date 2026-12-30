//! Чтение ограниченных заголовков и сверка целых файлов выполняются без GIL.
use crate::bounded_body::picture_encoded;
use crate::digests::sized_digest;
use crate::picture_pipeline::{video_frame, video_motion};
use crate::version_data::approved_digest;
use crate::web_requests::approved_files;
use crate::wire::{mp3_header, mp3_offset};
use pyo3::exceptions::{PyUnicodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

type Value<'py> = Bound<'py, PyAny>;
type Format = (u8, u8, u8, bool);

#[pyfunction]
fn approved_program(directory: &Value<'_>, executable: &Value<'_>) -> PyResult<String> {
    let py = directory.py();
    let manifest = directory.call_method1("joinpath", ("current.sha256",))?;
    if !directory.call_method0("resolve")?.eq(directory)?
        || manifest.call_method0("is_symlink")?.is_truthy()?
        || manifest.call_method0("stat")?.getattr("st_size")?.gt(256)?
    {
        return Err(PyValueError::new_err(()));
    }
    let text = manifest.call_method("read_text", (), Some(&obj!(py,"encoding"=>"ascii")))?;
    let digest = approved_digest(text.extract()?)?;
    let program = directory.call_method1("joinpath", (format!("yt-dlp-{digest}"),))?;
    if program.call_method0("is_symlink")?.is_truthy()?
        || !executable.call1((&program,))?.is_truthy()?
    {
        return Err(PyValueError::new_err(()));
    }
    let metadata = PyList::empty(py);
    for path in [directory, &manifest, &program] {
        metadata.append(path.call_method0("stat")?)?;
    }
    let size = metadata.get_item(2)?.getattr("st_size")?.extract()?;
    if !approved_files(&metadata, size)? {
        return Err(PyValueError::new_err(()));
    }
    let path = program.extract::<PathBuf>()?;
    let actual = py.detach(|| sized_digest(path, size))?;
    if actual.as_deref() != Some(digest) {
        return Err(PyValueError::new_err(()));
    }
    program.str()?.extract()
}

fn mp3(path: &Path) -> Option<Format> {
    let mut file = File::open(path).ok()?;
    let mut data = Vec::with_capacity(4096);
    file.by_ref().take(10).read_to_end(&mut data).ok()?;
    file.seek(SeekFrom::Start(u64::from(mp3_offset(&data))))
        .ok()?;
    data.clear();
    file.take(4096).read_to_end(&mut data).ok()?;
    mp3_header(&data)
}

/// Версия MPEG, слой, индекс частоты и «моно» первого кадра mp3 (после тега ID3v2); не mp3 или не читается — None.
#[pyfunction]
fn audio_mp3_file(py: Python<'_>, path: PathBuf) -> Option<Format> {
    py.detach(|| mp3(&path))
}

#[pyfunction]
fn audio_mp3_files(py: Python<'_>, paths: Vec<PathBuf>) -> bool {
    py.detach(|| {
        let Some((head, others)) = paths.split_first() else {
            return false;
        };
        let Some(format) = mp3(head) else {
            return false;
        };
        others.iter().all(|p| mp3(p) == Some(format))
    })
}

#[pyfunction]
pub(super) fn video_prepare_frame<'py>(
    data: &Value<'py>,
    source: &Value<'py>,
    body: &Value<'py>,
    ops: &Value<'py>,
    blur: &Value<'py>,
    render: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<(Value<'py>, String)> {
    let py = data.py();
    let orientation = body.getattr("orientation")?;
    let (frame, encoded) = if orientation.eq("source")? {
        (source.clone(), data.clone())
    } else {
        let frame = video_frame(source, orientation.extract()?, ops, blur)?;
        let encoded = picture_encoded(&frame, "PNG", &PyDict::new(py))?;
        (frame, encoded)
    };
    match video_motion(&frame, body, render) {
        Ok(prompt) => Ok((encoded, prompt)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            Err(PyErr::from_value(error.call1((e.value(py).str()?,))?))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn mime_fallback<'py>(
    raw: &[u8],
    content_type: &Value<'py>,
    error: &Value<'py>,
    parse: &Value<'py>,
    entry: &Value<'py>,
) -> PyResult<(usize, Value<'py>)> {
    let py = content_type.py();
    let message = || -> PyResult<Value<'py>> {
        let header = content_type.call_method1("encode", ("ascii",))?;
        let mime = header.extract::<&[u8]>()?;
        let prefix = b"Content-Type: ";
        let separator = b"\r\nMIME-Version: 1.0\r\n\r\n";
        let length = prefix.len() + mime.len() + separator.len() + raw.len();
        let body = PyBytes::new_with(py, length, |mut out| {
            for chunk in [prefix.as_slice(), mime, separator.as_slice(), raw] {
                let (target, tail) = out.split_at_mut(chunk.len());
                target.copy_from_slice(chunk);
                out = tail;
            }
            Ok(())
        })?;
        parse.call1((body,))
    };
    let message = match message() {
        Err(e) if e.is_instance_of::<PyUnicodeError>(py) => {
            return Err(PyErr::from_value(
                error.call1(("некорректный Content-Type", 400))?,
            ));
        }
        result => result?,
    };
    if !message.call_method0("is_multipart")?.is_truthy()?
        || message.getattr("defects")?.is_truthy()?
    {
        return Err(PyErr::from_value(
            error.call1(("некорректный multipart", 400))?,
        ));
    }
    let parts = message
        .call_method0("iter_parts")?
        .try_iter()?
        .collect::<PyResult<Vec<_>>>()?;
    Ok((
        parts.len(),
        py.import("builtins")?.call_method1("map", (entry, parts))?,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(approved_program, m)?)?;
    m.add_function(wrap_pyfunction!(audio_mp3_file, m)?)?;
    m.add_function(wrap_pyfunction!(audio_mp3_files, m)?)?;
    m.add_function(wrap_pyfunction!(video_prepare_frame, m)?)?;
    m.add_function(wrap_pyfunction!(mime_fallback, m)?)?;
    Ok(())
}
