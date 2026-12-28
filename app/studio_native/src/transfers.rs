//! Состояние одной загрузки или обработки, включая отдельные дорожки и стадию склейки.
use crate::progress::{download_event, merge_percent, track_duration, track_percent};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Event<'py> = (bool, bool, Option<(Bound<'py, PyAny>, Option<String>)>);

#[pyclass]
pub struct TransferProgress {
    status: Py<PyDict>,
    #[pyo3(get)]
    pub(super) rows: Py<PyList>,
    #[pyo3(get)]
    pub(super) current: Option<Py<PyDict>>,
    #[pyo3(get)]
    pub(super) duration: f64,
}

fn rounded(value: f64) -> f64 {
    format!("{value:.1}").parse().unwrap_or_default()
}

impl TransferProgress {
    fn clear_retry(&self, py: Python<'_>) -> PyResult<()> {
        let status = self.status.bind(py);
        if status.contains("retry")? {
            status.del_item("retry")?;
        }
        Ok(())
    }
    fn update(
        &self,
        py: Python<'_>,
        phase: &str,
        percent: f64,
        index: usize,
        total: usize,
    ) -> PyResult<()> {
        let row = self
            .current
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("progress"))?
            .bind(py);
        let phase = if row.contains("file")? { "file" } else { phase };
        if percent >= 100. {
            row.set_item(phase, 100)?;
        } else if percent <= 0. {
            row.set_item(phase, 0)?;
        } else {
            row.set_item(phase, percent)?;
        }
        let mut sum = 0.;
        let mut correction = 0.;
        for (k, v) in row.iter() {
            if k.eq("name")? {
                continue;
            }
            let n = v.extract::<f64>()?;
            let next = sum + n;
            correction += if sum >= n {
                (sum - next) + n
            } else {
                (n - next) + sum
            };
            sum = next;
        }
        let value = (sum + correction) / (row.len() - 1) as f64;
        let status = self.status.bind(py);
        status.set_item("file_progress", rounded(value))?;
        status.set_item(
            "progress",
            rounded((index as f64 * 100. + value) / total as f64),
        )?;
        self.clear_retry(py)
    }
}

#[pymethods]
impl TransferProgress {
    #[new]
    pub(super) fn new(status: &Dict<'_>) -> PyResult<Self> {
        let rows = status
            .call_method1("setdefault", ("transfers", PyList::empty(status.py())))?
            .cast_into::<PyList>()?;
        Ok(Self {
            status: status.clone().unbind(),
            rows: rows.unbind(),
            current: None,
            duration: 0.,
        })
    }

    pub(super) fn begin(
        &mut self,
        py: Python<'_>,
        name: &Bound<'_, PyString>,
        split: bool,
        duration: f64,
    ) -> PyResult<()> {
        let name = name.get_item(PySlice::new(py, 0, 240, 1))?;
        let row = if split {
            obj!(py,"name"=>name,"audio"=>0,"video"=>0,"merge"=>0)
        } else {
            obj!(py,"name"=>name,"file"=>0)
        };
        self.rows.bind(py).append(&row)?;
        self.current = Some(row.unbind());
        self.duration = duration;
        self.clear_retry(py)
    }

    pub(super) fn accept<'py>(
        &mut self,
        py: Python<'py>,
        line: &str,
        index: usize,
        total: usize,
        track: Option<&Dict<'py>>,
    ) -> PyResult<Event<'py>> {
        let handled = (true, false, None);
        let ignored = (false, false, None);
        if let Some(track) = track {
            if self.duration == 0. {
                let start = track.get_item("start")?;
                let length = track.get_item("length")?;
                self.duration = track_duration(
                    line,
                    start.as_ref().and_then(|v| v.extract().ok()),
                    length.as_ref().and_then(|v| v.extract().ok()),
                )?
                .unwrap_or_default();
            }
            if let Some(value) = track_percent(line, self.duration) {
                self.update(py, "file", value, index, total)?;
                return Ok(handled);
            }
        }
        let Some(event) = download_event(py, line)? else {
            return Ok(ignored);
        };
        let current = || self.current.as_ref().map(|r| r.bind(py));
        match event.get_item(0)?.extract::<&str>()? {
            "begin" => {
                let split = event.get_item(2)?.is_truthy()?;
                self.begin(
                    py,
                    event.get_item(1)?.cast()?,
                    split,
                    event.get_item(3)?.extract()?,
                )?;
                self.update(py, if split { "video" } else { "file" }, 0., index, total)?;
                Ok((true, true, None))
            }
            "step" => {
                if current().is_none() {
                    self.begin(py, &PyString::new(py, ""), false, 0.)?;
                }
                if let Some(value) = event.get_item(2)?.extract::<Option<f64>>()? {
                    self.update(py, event.get_item(1)?.extract()?, value, index, total)?;
                }
                Ok(handled)
            }
            "done" => {
                let file = event.get_item(1)?;
                let archive = event.get_item(2)?.extract()?;
                if let Some(row) = current() {
                    for k in row.keys() {
                        if !k.eq("name")? {
                            row.set_item(k, 100)?;
                        }
                    }
                    self.update(
                        py,
                        if row.contains("file")? {
                            "file"
                        } else {
                            "merge"
                        },
                        100.,
                        index,
                        total,
                    )?;
                    self.current = None;
                }
                Ok((true, false, Some((file, archive))))
            }
            "retry" => {
                self.status.bind(py).set_item(
                    "retry",
                    PyList::new(py, [event.get_item(1)?, event.get_item(2)?])?,
                )?;
                Ok(ignored)
            }
            _ => {
                let name = event.get_item(1)?;
                if current().is_none()
                    || name.is_truthy()?
                        && !current().unwrap().as_any().get_item("name")?.eq(&name)?
                {
                    self.begin(py, name.cast()?, false, 0.)?;
                }
                if self.current.as_ref().unwrap().bind(py).contains("file")? {
                    self.update(py, "file", event.get_item(2)?.extract()?, index, total)?;
                }
                Ok(ignored)
            }
        }
    }

    pub(super) fn merging(
        &self,
        py: Python<'_>,
        data: &[u8],
        index: usize,
        total: usize,
    ) -> PyResult<()> {
        if let Some(value) = merge_percent(data, self.duration) {
            self.update(py, "merge", value, index, total)?;
        }
        Ok(())
    }
}
