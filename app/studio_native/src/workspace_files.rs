//! Запросы к файлам проекта. Ошибки пути, размера и ответа моста имеют разные статусы HTTP.
use crate::{
    agent_files::{
        project_edit, project_file_operation, project_preview_text, project_upload_name,
        visualization_source,
    },
    async_task::{Task, Value},
    events::project_path,
    file_zip::StoredZip,
    folder::{FolderArchive, bridge_strings, path_suggestions},
    remote_files::{TextPreview, folder_stats},
    sqlite::Obj,
    workspace_previews::{denied, workspace_raw},
};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;

#[pyclass(frozen)]
struct WorkspaceFiles {
    maximum: usize,
    refuse: Py<PyAny>,
    path: String,
    invalid: String,
    odd: String,
    large: String,
    raw_limit: String,
}

impl WorkspaceFiles {
    fn path_error(&self, py: Python<'_>) -> PyErr {
        denied(self.refuse.bind(py), 422, "path", &self.path)
    }
    fn large_error(&self, py: Python<'_>) -> PyErr {
        denied(self.refuse.bind(py), 413, "too_large", &self.large)
    }
    fn bridge_error(&self, py: Python<'_>) -> PyErr {
        denied(self.refuse.bind(py), 502, "bridge", &self.odd)
    }
    fn request_error(&self, py: Python<'_>, error: PyErr) -> PyErr {
        if error.is_instance_of::<PyOverflowError>(py) {
            self.large_error(py)
        } else if error.is_instance_of::<PyValueError>(py) {
            if error.value(py).to_string() == "path" {
                self.path_error(py)
            } else {
                denied(self.refuse.bind(py), 422, "invalid", &self.invalid)
            }
        } else {
            error
        }
    }
    fn reply<T>(&self, py: Python<'_>, result: PyResult<T>) -> PyResult<T> {
        result.map_err(|e| {
            if e.is_instance_of::<PyValueError>(py) {
                self.bridge_error(py)
            } else {
                e
            }
        })
    }
}

#[pymethods]
impl WorkspaceFiles {
    #[new]
    fn new(
        maximum: usize,
        refuse: Py<PyAny>,
        words: (String, String, String, String, String),
    ) -> Self {
        let (path, invalid, odd, large, raw_limit) = words;
        Self {
            maximum,
            refuse,
            path,
            invalid,
            odd,
            large,
            raw_limit,
        }
    }

    fn path<'py>(&self, path: &Obj<'py>, required: bool) -> PyResult<Obj<'py>> {
        if !project_path(path, self.maximum) || (required && !path.is_truthy()?) {
            return Err(self.path_error(path.py()));
        }
        Ok(path.clone())
    }

    fn edit<'py>(&self, raw: &Obj<'py>, limit: usize) -> PyResult<Dict<'py>> {
        if raw.is_none() {
            return Err(self.large_error(raw.py()));
        }
        project_edit(raw, self.maximum, limit).map_err(|e| self.request_error(raw.py(), e))
    }

    fn operation<'py>(
        &self,
        body: &Obj<'py>,
        request: &Obj<'py>,
        aid: i64,
        pid: &Obj<'py>,
        editable: &Obj<'py>,
        require: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let options = project_file_operation(
            body.getattr("operation")?.extract()?,
            &body.getattr("path")?,
            &body.getattr("destination")?,
            self.maximum,
        )
        .map_err(|e| self.request_error(body.py(), e))?;
        // Наблюдатель получает readonly раньше проверки возможностей старого моста.
        editable.call1((request, aid, pid))?;
        require.call1((aid, "file_operations"))?;
        Ok(options)
    }

    fn upload_path(&self, request: &Obj<'_>, aid: i64, require: &Obj<'_>) -> PyResult<String> {
        let name = request
            .getattr("headers")?
            .call_method1("get", ("x-studio-name", ""))?;
        let path = project_upload_name(name.extract()?, self.maximum)
            .map_err(|e| self.request_error(request.py(), e))?;
        require.call1((aid, "file_upload"))?;
        Ok(path)
    }

    fn visualization(
        &self,
        agent: &Obj<'_>,
        uid: i64,
        aid: i64,
        source: &str,
        suffixes: Vec<String>,
        require: &Obj<'_>,
    ) -> PyResult<bool> {
        let (raster, absolute) = visualization_source(source, suffixes);
        if raster {
            require.call1((aid, "visualization_images"))?;
        }
        // Прежний мост разрешал абсолютный путь к визуализациям других проектов владельца.
        if absolute && agent.get_item("user_id")?.ne(uid)? {
            require.call1((aid, "visualization_scope"))?;
        }
        Ok(raster)
    }

    fn suggestions<'py>(&self, data: &Obj<'py>) -> PyResult<Dict<'py>> {
        self.reply(data.py(), path_suggestions(data, self.maximum))
    }

    fn skill<'py>(
        &self,
        data: &Obj<'py>,
        limit: usize,
        request: &Obj<'py>,
        aid: i64,
        warn: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = data.py();
        match project_preview_text(data, limit, true) {
            Ok(text) => Ok(obj!(py, "text"=>text)),
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                let error = self.bridge_error(py);
                warn.call1((request, aid, "skill", error.value(py)))?;
                Err(error)
            }
            Err(e) => Err(e),
        }
    }

    fn stats_path<'py>(&self, value: &Obj<'py>, link: &Obj<'py>) -> PyResult<Obj<'py>> {
        let path = self.path(value, false)?;
        if !link.is_none()
            && !link
                .getattr("hello")?
                .call_method1("get", ("file_stats",))?
                .is_truthy()?
        {
            return Err(denied(
                self.refuse.bind(value.py()),
                409,
                "unsupported",
                "обновите мост на компьютере для подсчёта всех подпапок",
            ));
        }
        Ok(path)
    }

    fn stats<'py>(&self, data: &Obj<'py>, path: &str) -> PyResult<Dict<'py>> {
        self.reply(data.py(), folder_stats(data, path, self.maximum))
    }

    fn strings<'py>(&self, data: &Dict<'py>, names: &Bound<'py, PyTuple>) -> PyResult<Dict<'py>> {
        self.reply(data.py(), bridge_strings(data, names))
    }

    fn raw<'py>(&self, data: &Obj<'py>, limit: usize) -> PyResult<Obj<'py>> {
        workspace_raw(
            data,
            limit,
            &self.raw_limit,
            self.refuse.bind(data.py()),
            &self.odd,
        )
    }

    fn archive(&self, body: &Obj<'_>, limit: usize) -> PyResult<WorkspaceArchive> {
        let selection = || {
            FolderArchive::new(
                body.getattr("paths")?.extract()?,
                body.getattr("directories")?.extract()?,
                self.maximum,
                1000,
            )
        };
        let mut plan = selection().map_err(|e| {
            if e.is_instance_of::<PyValueError>(body.py()) {
                self.path_error(body.py())
            } else {
                e
            }
        })?;
        let current = plan.pop();
        Ok(WorkspaceArchive {
            plan,
            current,
            zip: StoredZip::new(body.py(), 64 << 20)?,
            limit,
        })
    }
}

// Имена, каталог и счётчики принадлежат архиву. Между шагами сервер ждёт
// ровно одну просьбу, каждый раз заново проверяя доступ к проекту.
#[pyclass]
struct WorkspaceArchive {
    plan: FolderArchive,
    current: Option<(String, String, bool)>,
    zip: StoredZip,
    limit: usize,
}

#[pymethods]
impl WorkspaceArchive {
    fn request(&self) -> Option<(&'static str, &str)> {
        self.current
            .as_ref()
            .map(|(path, _, dir)| (if *dir { "files" } else { "raw" }, path.as_str()))
    }

    fn append(&mut self, data: &Obj<'_>, files: &WorkspaceFiles, now: &Obj<'_>) -> PyResult<()> {
        let py = data.py();
        let (path, name, dir) = self
            .current
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("closed"))?;
        if *dir {
            self.plan.expand(path, name, data).map_err(|e| {
                if e.is_instance_of::<PyOverflowError>(py) {
                    denied(
                        files.refuse.bind(py),
                        413,
                        "too_large",
                        "В архиве больше 1000 файлов и папок",
                    )
                } else if e.is_instance_of::<PyValueError>(py) && e.value(py).to_string() == "path"
                {
                    files.path_error(py)
                } else if e.is_instance_of::<PyValueError>(py) {
                    files.bridge_error(py)
                } else {
                    e
                }
            })?;
            self.zip.add(
                &format!("{name}/"),
                &PyBytes::new(py, b""),
                now.call0()?.extract()?,
            )?;
        } else {
            let raw = files.raw(data, self.limit)?;
            self.zip.add(name, raw.cast()?, now.call0()?.extract()?)?;
        }
        self.current = self.plan.pop();
        Ok(())
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        if self.current.is_some() {
            return Err(PyValueError::new_err("incomplete"));
        }
        self.zip.finish(py)
    }
}

// Не выдавать ни одного байта, пока не проверены привязка всех блоков
// к одному снимку и конец последней многобайтовой последовательности.
#[pyclass]
struct WorkspaceText {
    preview: TextPreview,
    content: Py<PyAny>,
}

#[pymethods]
impl WorkspaceText {
    #[new]
    fn new(py: Python<'_>, maximum: usize, chunk: usize) -> PyResult<Self> {
        if chunk == 0 {
            return Err(PyValueError::new_err("chunk"));
        }
        Ok(Self {
            preview: TextPreview::new(maximum, chunk),
            content: py.import("io")?.call_method0("BytesIO")?.unbind(),
        })
    }

    fn request<'py>(&self, py: Python<'py>) -> PyResult<Option<Dict<'py>>> {
        if self.preview.complete() {
            return Ok(None);
        }
        Ok(Some(
            obj!(py, "offset"=>self.preview.offset, "expected"=>self.preview.snapshot.as_deref()),
        ))
    }

    fn append(&mut self, part: &Obj<'_>, files: &WorkspaceFiles) -> PyResult<()> {
        let py = part.py();
        if self.preview.complete() {
            return Err(PyValueError::new_err("closed"));
        }
        let bytes = self.preview.append(part).map_err(|e| {
            if !e.is_instance_of::<PyValueError>(py) {
                e
            } else if e.value(py).to_string() == "binary" {
                denied(files.refuse.bind(py), 415, "binary", "двоичный файл")
            } else {
                files.bridge_error(py)
            }
        })?;
        self.content.bind(py).call_method1("write", (bytes,))?;
        Ok(())
    }

    fn finish<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        if !self.preview.complete() {
            return Err(PyValueError::new_err("incomplete"));
        }
        self.content.bind(py).call_method0("getvalue")
    }
}

#[pyfunction]
fn workspace_pack(
    request: Value,
    aid: i64,
    pid: Value,
    archive: Py<WorkspaceArchive>,
    files: Value,
) -> Task {
    Task::new(move |io| async move {
        while let Some((op, path)) = Python::attach(|py| {
            archive
                .borrow(py)
                .request()
                .map(|(op, path)| (op, path.to_owned()))
        }) {
            let data = io
                .wait(|py| {
                    py.import("code_transport")?.call_method(
                        "ask",
                        (&request, aid, op),
                        Some(&obj!(py,"project"=>&pid,"path"=>path)),
                    )
                })
                .await?;
            io.wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        archive.getattr(py, "append")?,
                        data,
                        &files,
                        py.import("clock")?.getattr("NOW")?,
                    ),
                )
            })
            .await?;
        }
        Python::attach(|py| {
            archive
                .borrow_mut(py)
                .finish(py)
                .map(|data| data.into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_read_parts(
    request: Value,
    aid: i64,
    pid: Value,
    path: Value,
    limits: (usize, usize),
    files: Value,
) -> Task {
    Task::new(move |io| async move {
        let preview =
            Python::attach(|py| Py::new(py, WorkspaceText::new(py, limits.0, limits.1)?))?;
        while let Some(fields) =
            Python::attach(|py| preview.borrow(py).request(py).map(|v| v.map(Bound::unbind)))?
        {
            let disconnected = io
                .wait(|py| request.bind(py).call_method0("is_disconnected"))
                .await?;
            if Python::attach(|py| disconnected.is_truthy(py))? {
                return Ok(Python::attach(|py| py.None()));
            }
            let part = io
                .wait(|py| {
                    let options = fields.into_bound(py);
                    options.set_item("project", &pid)?;
                    options.set_item("path", &path)?;
                    py.import("code_transport")?.call_method(
                        "ask",
                        (&request, aid, "read_part"),
                        Some(&options),
                    )
                })
                .await?;
            io.wait(|py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (preview.getattr(py, "append")?, part, &files))
            })
            .await?;
        }
        Python::attach(|py| preview.borrow(py).finish(py).map(Bound::unbind))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_pack, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_read_parts, m)?)?;
    m.add_class::<WorkspaceText>()?;
    m.add_class::<WorkspaceFiles>()?;
    m.add_class::<WorkspaceArchive>()?;
    Ok(())
}
