//! Потоковый ZIP_STORED. Содержимое файлов не попадает в память ядра.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::collections::{HashMap, HashSet};

#[pyfunction]
pub fn archive_name(value: &Bound<'_, PyAny>, fallback: &str) -> String {
    let Some(name) = value
        .extract::<&str>()
        .ok()
        .and_then(|s| s.rsplit(['/', '\\']).next())
    else {
        return fallback.to_owned();
    };
    let name: String = name
        .chars()
        .map(|c| {
            if c.is_ascii_control() || "<>:\"|?*".contains(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    let name = name.trim_matches([' ', '.']);
    if name.is_empty() {
        fallback.to_owned()
    } else {
        name.chars().take(120).collect()
    }
}

fn media_name(name: &str) -> String {
    if name.is_empty() {
        return "file".to_owned();
    }
    let mut out = String::new();
    if name.starts_with('.') {
        out.push('_');
    }
    out.extend(name.trim_start_matches('.').chars().map(|ch| {
        if ch.is_ascii_control() || matches!(ch, '/' | '\\') {
            '_'
        } else {
            ch
        }
    }));
    out
}

#[pyclass]
#[derive(Default)]
pub struct ArchiveNames {
    used: HashSet<String>,
    next: HashMap<String, usize>,
}

impl ArchiveNames {
    pub(super) fn media(&mut self, name: &str) -> String {
        self.unique(&media_name(name), false)
    }

    fn unique(&mut self, plain: &str, chat: bool) -> String {
        let key = plain.to_lowercase();
        if self.used.insert(key.clone()) {
            return plain.to_owned();
        }
        let (stem, suffix) = match plain.rfind('.') {
            Some(i) if i > 0 => plain.split_at(i),
            _ => (plain, ""),
        };
        let n = self.next.entry(key).or_insert(1);
        loop {
            *n += 1;
            let name = if chat {
                format!("{stem} ({n}){suffix}")
            } else {
                format!("{stem}-{n}{suffix}")
            };
            if self.used.insert(name.to_lowercase()) {
                return name;
            }
        }
    }
}

#[pymethods]
impl ArchiveNames {
    #[new]
    fn new() -> Self {
        Self::default()
    }
    fn chat(&mut self, plain: &str) -> String {
        self.unique(plain, true)
    }
}

#[pyfunction]
pub fn media_names(rows: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    let mut names = ArchiveNames::default();
    rows.try_iter()?
        .map(|row| {
            let name = row?.get_item("download_name")?;
            Ok(names.media(name.extract()?))
        })
        .collect()
}

// Поля ZIP записываются без выравнивания, младший байт первым.
macro_rules! fields {
    ($buf:expr, $($n:expr),+ $(,)?) => {$( $buf.extend_from_slice(&$n.to_le_bytes()); )+};
}

#[pyclass]
pub struct ZipDirectory {
    threshold: u64,
    central: Vec<u8>,
    offset: u64,
    file_attributes: bool,
    #[pyo3(get)]
    count: u64,
}

fn overflow() -> PyErr {
    PyOverflowError::new_err("ZIP64")
}

impl ZipDirectory {
    pub(super) fn for_files() -> Self {
        Self {
            file_attributes: true,
            ..Self::new(u32::MAX)
        }
    }
}

#[pymethods]
impl ZipDirectory {
    #[new]
    fn new(threshold: u32) -> Self {
        Self {
            threshold: threshold.into(),
            central: vec![],
            offset: 0,
            file_attributes: false,
            count: 0,
        }
    }

    pub(super) fn entry<'py>(
        &mut self,
        py: Python<'py>,
        name: &str,
        dos: (u16, u16),
        crc: u32,
        size: u64,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let len = u16::try_from(name.len()).map_err(|_| PyValueError::new_err("ZIP name"))?;
        let flags = if name.is_ascii() { 0u16 } else { 0x800 };
        let big = size >= self.threshold;
        let far = self.offset >= self.threshold;
        let version = if big || far { 45u16 } else { 20 };
        let field = if big { u32::MAX } else { size as u32 };
        let here = if far { u32::MAX } else { self.offset as u32 };
        let (time, date) = dos;
        // Выделенные файлы сохраняют атрибуты прежнего zipfile.writestr.
        let attrs = match (self.file_attributes, name.ends_with('/')) {
            (true, true) => 0o40775u32 << 16 | 0x10,
            (true, false) => 0o600u32 << 16,
            (false, true) => 0o40755u32 << 16 | 0x10,
            (false, false) => 0o100644u32 << 16,
        };
        // CRC и размер сразу в локальном заголовке, без необязательного дескриптора данных.
        let mut local = Vec::with_capacity(name.len() + 50);
        let extra = if big { 20u16 } else { 0 };
        fields!(
            local,
            0x04034b50u32,
            version,
            flags,
            0u16,
            time,
            date,
            crc,
            field,
            field,
            len,
            extra
        );
        local.extend_from_slice(name.as_bytes());
        if big {
            fields!(local, 1u16, 16u16, size, size);
        }
        let next = self
            .offset
            .checked_add(local.len() as u64)
            .and_then(|n| n.checked_add(size))
            .ok_or_else(overflow)?;

        let data = 16 * u16::from(big) + 8 * u16::from(far);
        let extra = if data > 0 { data + 4 } else { 0 };
        let made = if self.file_attributes && cfg!(windows) {
            version
        } else {
            (3 << 8) | version
        };
        let row = &mut self.central;
        fields!(
            row,
            0x02014b50u32,
            made,
            version,
            flags,
            0u16,
            time,
            date,
            crc,
            field,
            field,
            len,
            extra,
            0u16,
            0u16,
            0u16,
            attrs,
            here
        );
        row.extend_from_slice(name.as_bytes());
        if data > 0 {
            fields!(row, 1u16, data);
        }
        if big {
            fields!(row, size, size);
        }
        if far {
            fields!(row, self.offset);
        }
        self.count += 1;
        self.offset = next;
        Ok(PyBytes::new(py, &local))
    }

    pub(super) fn end<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let (count, start, size) = (self.count, self.offset, self.central.len() as u64);
        let mut end = Vec::with_capacity(98);
        if count >= u16::MAX as u64 || start >= self.threshold || size >= self.threshold {
            let offset = start.checked_add(size).ok_or_else(overflow)?;
            fields!(
                end,
                0x06064b50u32,
                44u64,
                0x032du16,
                45u16,
                0u32,
                0u32,
                count,
                count,
                size,
                start
            );
            fields!(end, 0x07064b50u32, 0u32, offset, 1u32);
        }
        let entries = u16::try_from(count).unwrap_or(u16::MAX);
        let size = u32::try_from(size).unwrap_or(u32::MAX);
        let start = u32::try_from(start).unwrap_or(u32::MAX);
        fields!(
            end,
            0x06054b50u32,
            0u16,
            0u16,
            entries,
            entries,
            size,
            start,
            0u16
        );
        PyBytes::new_with(py, self.central.len() + end.len(), |buf| {
            let (catalog, trailer) = buf.split_at_mut(self.central.len());
            catalog.copy_from_slice(&self.central);
            trailer.copy_from_slice(&end);
            Ok(())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn occupied_suffixes_and_case_collisions() {
        let mut names = ArchiveNames::default();
        assert_eq!(names.unique("Отчёт.csv", false), "Отчёт.csv");
        assert_eq!(names.unique("отчёт-2.CSV", false), "отчёт-2.CSV");
        assert_eq!(names.unique("ОТЧЁТ.csv", false), "ОТЧЁТ-3.csv");
        assert_eq!(names.unique("отчёт.csv", false), "отчёт-4.csv");
        assert_eq!(media_name(".../a\\b\x7f"), "__a_b_");
    }
}
