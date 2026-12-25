//! Представление писем EML и MSG. Потоки OLE и декодирование MIME у вызывающей стороны.
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList, PyString};
use std::collections::BTreeSet;

#[pyfunction]
pub fn sent_micros(props: &[u8]) -> Option<u64> {
    let mut time = None;
    for field in props.get(32..)?.chunks_exact(16) {
        let tag = u32::from_le_bytes(field[..4].try_into().ok()?);
        if matches!(tag, 0x00390040 | 0x0e060040) {
            time = Some(u64::from_le_bytes(field[8..].try_into().ok()?) / 10);
            if tag == 0x00390040 {
                break;
            }
        }
    }
    time
}

#[pyfunction]
pub fn attachment_folders(paths: Vec<Vec<String>>) -> Vec<String> {
    paths
        .iter()
        .filter_map(|p| p.first())
        .filter(|s| s.starts_with("__attach_version1.0_"))
        .map(|s| format!("{s}/"))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

#[pyfunction]
pub fn mail_text(headers: &Bound<'_, PyAny>, body: &Bound<'_, PyAny>) -> PyResult<String> {
    let mut lines = Vec::new();
    for key in ["From", "To", "Cc", "Date", "Subject"] {
        lines.push(format!(
            "{key}: {}",
            headers.call_method1("get", (key, ""))?
        ));
    }
    Ok(format!("{}\n\n{}", lines.join("\n"), body))
}

#[pyfunction]
pub fn mail_files<'py>(
    files: &Bound<'py, PyAny>,
    clean: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = files.py();
    let out = PyList::empty(py);
    for (index, entry) in files.try_iter()?.enumerate() {
        let entry = entry?;
        let data = entry.get_item(1)?;
        if !data.is_instance_of::<PyBytes>() {
            continue;
        }
        let name = entry.get_item(0)?;
        let name = if name.is_truthy()? {
            name.str()?
        } else {
            PyString::new(py, "file")
        };
        let safe = clean.call1((name,))?;
        out.append((format!("{}-{safe}", index + 1), data))?;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    #[test]
    fn sent_precedes_delivery_and_partial_fields_are_ignored() {
        let mut props = vec![0; 32];
        for (tag, ticks) in [
            (0x0e060040u32, 154u64),
            (0x00390040, 121),
            (0x00390040, 100),
        ] {
            props.extend_from_slice(&tag.to_le_bytes());
            props.extend_from_slice(&[0; 4]);
            props.extend_from_slice(&ticks.to_le_bytes());
        }
        assert_eq!(super::sent_micros(&props[..47]), None);
        assert_eq!(super::sent_micros(&props[..63]), Some(15));
        assert_eq!(super::sent_micros(&props), Some(12));
    }
}
