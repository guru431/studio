//! Один последовательный Rust future на задачу asyncio. Точки приостановки
//! Io::wait и Io::emit разделяют один канал с обратным давлением. Python получает awaitable и возвращает его результат
//! либо исключение, включая отмену. Вызовов Python под блокировкой нет.
use crate::sqlite::Obj;
use pyo3::exceptions::{PyRuntimeError, PyStopAsyncIteration};
use pyo3::prelude::*;
use std::future::{Future, poll_fn};
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll, Waker};

pub(super) type Value = Py<PyAny>;
type Reply = PyResult<Value>;
type Operation = Pin<Box<dyn Future<Output = Reply> + Send + Sync>>;

/// Каждое обращение к компьютеру выполняется в собственной задаче с копией контекста.
pub(super) fn gather(py: Python<'_>, tasks: Vec<Task>) -> PyResult<Bound<'_, PyAny>> {
    let execute = py.import("studio_native")?.getattr("execute")?;
    let pending = tasks
        .into_iter()
        .map(|task| execute.call1((task,)))
        .collect::<PyResult<Vec<_>>>()?;
    py.import("asyncio")?
        .call_method1("gather", pyo3::types::PyTuple::new(py, pending)?)
}

#[derive(Default)]
struct Slot {
    value: Option<Reply>,
    emitting: bool,
}

#[derive(Default, Clone)]
pub(super) struct Io(Arc<Mutex<Slot>>);

impl Io {
    pub(super) async fn next(&self, iterator: &Value) -> PyResult<Option<Value>> {
        match self
            .wait(|py| iterator.bind(py).call_method0("__anext__"))
            .await
        {
            Ok(value) => Ok(Some(value)),
            Err(error) if Python::attach(|py| error.is_instance_of::<PyStopAsyncIteration>(py)) => {
                Ok(None)
            }
            Err(error) => Err(error),
        }
    }

    pub(super) async fn wait(
        &self,
        call: impl for<'py> FnOnce(Python<'py>) -> PyResult<Obj<'py>>,
    ) -> Reply {
        // Ни Bound, ни токен Python не переходят через await.
        let request = Python::attach(|py| call(py).map(Bound::unbind))?;
        self.suspend(request, false).await
    }

    /// Отдаём один блок потребителю. До следующего anext чтение источника остановлено.
    pub(super) async fn emit(&self, block: Value) -> PyResult<()> {
        self.suspend(block, true).await.map(drop)
    }

    async fn suspend(&self, value: Value, emitting: bool) -> Reply {
        let mut request = Some(value);
        poll_fn(|_| {
            let mut slot = self.0.lock().unwrap();
            if let Some(awaitable) = request.take() {
                slot.emitting = emitting;
                slot.value = Some(Ok(awaitable));
                Poll::Pending
            } else {
                Poll::Ready(slot.value.take().expect("missing asyncio response"))
            }
        })
        .await
    }
}

#[pyclass(module = "studio_native._core")]
pub(super) struct Task {
    io: Io,
    operation: Option<Operation>,
    started: bool,
    discard_result: bool,
}

impl Task {
    pub(super) fn new<F>(build: impl FnOnce(Io) -> F) -> Self
    where
        F: Future<Output = Reply> + Send + Sync + 'static,
    {
        let io = Io::default();
        Self {
            operation: Some(Box::pin(build(io.clone()))),
            io,
            started: false,
            discard_result: false,
        }
    }

    /// Методы без результата передают исключения и отмену, но не возвращают
    /// служебный ответ последнего ожидания вызывающему коду.
    pub(super) fn discard_result(mut self) -> Self {
        self.discard_result = true;
        self
    }

    fn advance(&mut self, reply: Option<Reply>) -> PyResult<(bool, Value)> {
        if self.started != reply.is_some() {
            return Err(PyRuntimeError::new_err("invalid operation state"));
        }
        let mut op = self
            .operation
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("operation already finished"))?;
        self.started = true;
        self.io.0.lock().unwrap().value = reply;
        // Пробуждение только через resume из execute. Другие исполнители не участвуют.
        match op.as_mut().poll(&mut Context::from_waker(Waker::noop())) {
            Poll::Ready(result) => {
                let value = result?;
                Ok((
                    false,
                    if self.discard_result {
                        Python::attach(|py| py.None())
                    } else {
                        value
                    },
                ))
            }
            Poll::Pending => {
                let request = self
                    .io
                    .0
                    .lock()
                    .unwrap()
                    .value
                    .take()
                    .expect("missing asyncio request")?;
                self.operation = Some(op);
                Ok((true, request))
            }
        }
    }
}

#[pymethods]
impl Task {
    #[getter]
    fn emitting(&self) -> bool {
        self.io.0.lock().unwrap().emitting
    }

    fn start(&mut self) -> PyResult<(bool, Value)> {
        self.advance(None)
    }

    fn resume(&mut self, value: Obj<'_>, failed: bool) -> PyResult<(bool, Value)> {
        let reply = if failed {
            Err(PyErr::from_value(value))
        } else {
            Ok(value.unbind())
        };
        self.advance(Some(reply))
    }
}
