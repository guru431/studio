//! Состав снимка без текста сообщений и содержимого вложений.
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;

fn entry<'py>(files: &Bound<'py, PyList>, file: &Value<'py>) -> PyResult<()> {
    let py = file.py();
    let empty = PyString::new(py, "").into_any();
    files.append(
        obj!(py, "name" => at(file, &["name"]).unwrap_or_else(||empty.clone()),
        "file" => at(file, &["file"]).unwrap_or(empty)),
    )
}

#[pyfunction]
pub fn share_inventory<'py>(snapshot: &Value<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = snapshot.py();
    let item = at(snapshot, &["item"]).unwrap_or_else(|| PyDict::new(py).into_any());
    let messages: Vec<_> = items(at(snapshot, &["messages"])).collect();
    let files = PyList::empty(py);
    for group in std::iter::once(&item).chain(messages.iter()) {
        for name in items(at(group, &["files"])).filter(|n| n.is_instance_of::<PyString>()) {
            files.append(obj!(py, "name" => name, "file" => ""))?;
        }
        for image in items(at(group, &["images"])).filter(|v| v.is_instance_of::<PyDict>()) {
            let digest = if let Some(data) =
                at(&image, &["data"]).filter(|v| v.is_truthy().unwrap_or(false))
            {
                py.import("hashlib")?
                    .call_method1("sha256", (data.call_method0("encode")?,))?
                    .call_method0("hexdigest")?
            } else {
                PyString::new(py, "").into_any()
            };
            let name = at(&image, &["name"])
                .filter(|v| v.is_truthy().unwrap_or(false))
                .unwrap_or_else(|| PyString::new(py, "image").into_any());
            files.append(obj!(py, "name" => name, "file" => digest))?;
        }
        for attachment in items(at(group, &["attachments"])) {
            entry(&files, &attachment)?;
        }
    }
    for file in at(&item, &["file"])
        .into_iter()
        .chain(items(at(&item, &["records"])).filter_map(|r| at(&r, &["file"])))
    {
        if file.is_instance_of::<PyDict>() {
            entry(&files, &file)?;
        }
    }
    let reasoning = messages
        .iter()
        .any(|m| at(m, &["reasoning"]).is_some_and(|v| v.is_truthy().unwrap_or(false)));
    let source = at(&item, &["attachments"]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    let out = obj!(py, "files" => files, "reasoning" => reasoning, "source" => source,
        "messages" => if item.is_truthy()? { 0 } else { messages.len() });
    if let Some(segments) = at(&item, &["segments"]) {
        out.set_item("segments", segments.len()?)?;
    }
    Ok(out)
}
