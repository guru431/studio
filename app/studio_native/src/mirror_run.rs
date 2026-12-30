//! Порядок отправки и фиксации копии. _ask проверяет текущую сессию
//! владельца для каждого блока, включая повторную сверку перед применением.
use crate::async_task::{Io, Task, Value};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn mirror_record_pair(
    db: Value,
    ids: (i64, i64),
    states: Py<PyTuple>,
    settings: Py<PyTuple>,
    addresses: Value,
    checks: Value,
) -> Task {
    Task::new(move |io| async move {
        // Читаем и записываем на цикле. В потоке шифруем только копию
        // снимка. Если трижды опередили, считаем под блокировкой записи.
        for _ in 0..3 {
            let snap = Python::attach(|py| -> PyResult<_> {
                Ok(py
                    .import("mirror_groups")?
                    .call_method1("snapshot", ids)?
                    .unbind())
            })?;
            let prepared = io
                .wait(|py| {
                    let compute = py.import("mirror_groups")?.getattr("compute")?;
                    let pair = states.bind(py);
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (compute, &snap, pair.get_item(0)?, pair.get_item(1)?),
                    )
                })
                .await?;
            let saved = Python::attach(|py| {
                checks
                    .bind(py)
                    .call_method1(
                        "save_pair",
                        (&db, ids, (snap, prepared), &settings, &addresses),
                    )?
                    .is_truthy()
            })?;
            if saved {
                return Ok(Python::attach(|py| py.None()));
            }
        }
        Python::attach(|py| {
            checks.call_method1(
                py,
                "save_pair",
                (db, ids, (py.None(), states), settings, addresses),
            )?;
            Ok(py.None())
        })
    })
}

struct Copy {
    request: Value,
    comparison: Value,
    transfer: Value,
    progress: Py<PyDict>,
    source: i64,
    project: Value,
    destination: i64,
    ticket: String,
}

impl Copy {
    async fn apply(&self, io: &Io) -> PyResult<Value> {
        io.wait(|py| {
            let fields = self
                .comparison
                .bind(py)
                .getattr("to")?
                .cast::<PyDict>()?
                .copy()?;
            self.send(py, "mirror_begin", &fields)
        })
        .await?;
        let mut size = 0u128;
        loop {
            let reads = Python::attach(|py| -> PyResult<_> {
                Ok(py
                    .import("builtins")?
                    .call_method1("next", (&self.transfer, py.None()))?
                    .unbind())
            })?;
            if Python::attach(|py| reads.is_none(py)) {
                break;
            }
            let data = io
                .wait(|py| {
                    let fields =
                        obj!(py, "project"=>&self.project,"reads"=>&reads,"background"=>true);
                    py.import("project_mirrors")?.call_method(
                        "_ask",
                        (&self.request, self.source, "mirror_read"),
                        Some(&fields),
                    )
                })
                .await?;
            let (chunks, bytes) = Python::attach(|py| -> PyResult<(Value, usize)> {
                py.import("project_mirrors")?
                    .getattr("_checks")?
                    .call_method1("chunks", (reads, data))?
                    .extract()
            })?;
            io.wait(|py| self.send(py, "mirror_chunk", &obj!(py,"chunks"=>chunks)))
                .await?;
            size += bytes as u128;
            Python::attach(|py| self.progress.bind(py).set_item("bytes", size))?;
        }
        let latest = io
            .wait(|py| {
                let app = py.import("project_mirrors")?;
                let fields = obj!(py,"project"=>&self.project,"background"=>true);
                fields.call_method1("update", (self.comparison.getattr(py, "exclude")?,))?;
                fields.call_method1("update", (app.call_method1("_reasons", (self.source,))?,))?;
                app.call_method(
                    "_listed",
                    (&self.request, self.source, "mirror_scan"),
                    Some(&fields),
                )
            })
            .await?;
        let options = io
            .wait(|py| {
                let app = py.import("project_mirrors")?;
                let prepare = app.getattr("_checks")?.getattr("application")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        prepare,
                        &self.transfer,
                        &self.comparison,
                        latest,
                        app.getattr("_entries")?,
                        app.getattr("_portable")?,
                    ),
                )
            })
            .await?;
        let reply = io
            .wait(|py| {
                let project = self
                    .comparison
                    .bind(py)
                    .getattr("result")?
                    .get_item("project")?;
                py.import("project_mirrors")?
                    .call_method1("_private_destination", (self.destination, project))?;
                self.send(py, "mirror_apply", options.bind(py).cast()?)
            })
            .await?;
        Python::attach(|py| reply.call_method1(py, "get", ("revisions",)))
    }

    fn send<'py>(
        &self,
        py: Python<'py>,
        command: &str,
        fields: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        fields.set_item("ticket", &self.ticket)?;
        fields.set_item("background", true)?;
        py.import("project_mirrors")?.call_method(
            "_ask",
            (&self.request, self.destination, command),
            Some(fields),
        )
    }

    async fn run(self, io: Io, source_id: i64, report: Value) -> PyResult<Value> {
        let start = Python::attach(|py| {
            self.transfer
                .bind(py)
                .call_method1("begin", (&self.progress,))?
                .is_truthy()
        })?;
        let reported = if start {
            match self.apply(&io).await {
                Ok(revisions) => revisions,
                Err(failure) => {
                    // Сначала показываем причину ожидающему окну. Подтверждение
                    // отмены от второго компьютера может занять несколько секунд.
                    let result = Python::attach(|py| {
                        report.call1(py, (failure.value(py),))?;
                        Ok(py.None())
                    });
                    let aborted = io
                        .wait(|py| self.send(py, "mirror_abort", &obj!(py,"timeout"=>5)))
                        .await;
                    if let Err(error) = aborted {
                        let http = Python::attach(|py| -> PyResult<_> {
                            Ok(error.is_instance(
                                py,
                                &py.import("project_mirrors")?.getattr("HTTPException")?,
                            ))
                        })?;
                        if !http {
                            return Err(error);
                        }
                    }
                    return result;
                }
            }
        } else {
            Python::attach(|py| py.None())
        };
        // После успешного apply новая копия уже на диске. При ошибке
        // записи истории не посылаем abort завершённой передачи.
        let states = io
            .wait(|py| {
                let compute = self.transfer.getattr(py, "states")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (compute, &self.comparison, reported))
            })
            .await?;
        io.wait(|py| {
            let states = states.bind(py);
            let now = py.import("clock")?.call_method0("NOW")?;
            let pair = (
                source_id,
                self.comparison.getattr(py, "copy")?,
                states.get_item(0)?,
                states.get_item(1)?,
                now,
            );
            py.import("project_mirrors")?.call_method(
                "_record",
                pair,
                Some(&obj!(py,"revisions"=>states.get_item(2)?)),
            )
        })
        .await?;
        Python::attach(|py| {
            self.progress.bind(py).set_item("state", "done")?;
            Ok(py.None())
        })
    }
}

#[pyfunction]
fn mirror_transfer_run(
    request: Value,
    pair: (Value, Value),
    selected: Value,
    progress: Py<PyDict>,
    ticket: String,
    comparison: Option<Value>,
    report: Value,
) -> Task {
    let (mine, other) = pair;
    Task::new(move |io| async move {
        let (source_id, source, project, destination) =
            Python::attach(|py| -> PyResult<(i64, i64, Value, i64)> {
                let row = mine.bind(py);
                Ok((
                    row.get_item("id")?.extract()?,
                    row.get_item("agent")?.extract()?,
                    row.get_item("project")?.unbind(),
                    other.bind(py).get_item("agent")?.extract()?,
                ))
            })?;
        let comparison = match comparison {
            Some(ready) => ready,
            None => {
                io.wait(|py| {
                    py.import("project_mirrors")?.call_method(
                        "_compare",
                        (&request, mine, other),
                        Some(&obj!(py,"background"=>true)),
                    )
                })
                .await?
            }
        };
        let transfer = io
            .wait(|py| {
                let app = py.import("project_mirrors")?;
                let prepare = app.getattr("_checks")?.getattr("transfer")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        prepare,
                        &comparison,
                        selected,
                        app.getattr("_selection")?,
                        app.getattr("CHUNK")?,
                    ),
                )
            })
            .await?;
        let copy = Copy {
            request,
            comparison,
            transfer,
            progress,
            source,
            project,
            destination,
            ticket,
        };
        copy.run(io, source_id, report).await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_transfer_run, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_record_pair, m)?)?;
    Ok(())
}
