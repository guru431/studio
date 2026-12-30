//! Поиск записей и экспорт. Соединение читателя создаётся только внутри рабочего потока.
use crate::async_task::{Io, Task, Value};
use crate::evidence::record_table;
use crate::knowledge_provider::{knowledge_query_finish, knowledge_query_start};
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn export(io: &Io, uid: &Value, body: &Value, result: Value) -> PyResult<Value> {
    let (mode, format) = Python::attach(|py| {
        let body = body.bind(py);
        Ok::<_, PyErr>((
            body.getattr("mode")?.extract::<String>()?,
            body.getattr("export")?.extract::<String>()?,
        ))
    })?;
    if format.is_empty() || !matches!(mode.as_str(), "meetings" | "deadlines") {
        return Ok(result);
    }
    let raw = io
        .wait(|py| {
            let records = py.import("knowledge_records")?;
            let items = result.bind(py).get_item("items")?;
            if !items.is_truthy()? {
                let detail = obj!(py, "code"=>"empty","message"=>"нет строк для выгрузки");
                return Err(PyErr::from_value(
                    records.call_method1("HTTPException", (422, detail))?,
                ));
            }
            let english = body.bind(py).getattr("lang")?.eq("en")?;
            let rows = record_table(&items, mode == "meetings", english)?;
            if format == "xlsx" {
                let create = py.import("office_tools")?.getattr("spreadsheet")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (create, rows))
            } else {
                records.call_method1("_export_pdf", (uid, rows))
            }
        })
        .await?;
    Python::attach(|py| {
        py.import("file_tools")?
            .call_method1("download", (format!("{mode}.{format}"), raw))
            .map(Bound::unbind)
    })
}

#[pyfunction]
fn knowledge_lookup(request: Value, uid: Value, body: Value, slots: Value) -> Task {
    Task::new(move |io| async move {
        let (bases, today, reader) = Python::attach(|py| {
            let app = py.import("knowledge_records")?;
            let zone = app.getattr("media")?.getattr("user_zone")?;
            let clock = app.getattr("clock")?.getattr("NOW")?;
            let list = app.getattr("knowledge")?.getattr("bases")?;
            let (bases, today) = knowledge_query_start(
                uid.bind(py),
                body.bind(py),
                &zone,
                &clock,
                &list,
                &app.getattr("HTTPException")?,
            )?;
            let reader = app
                .getattr("db")?
                .call_method1("reader", (app.getattr("state")?.getattr("DB")?,))?;
            if slots.bind(py).call_method0("locked")?.is_truthy()? {
                let detail =
                    obj!(py,"code"=>"busy","message"=>"Дождитесь завершения поиска по базе знаний");
                return Err(PyErr::from_value(
                    app.call_method1("HTTPException", (429, detail))?,
                ));
            }
            Ok((bases.unbind(), today.unbind(), reader.unbind()))
        })?;
        io.wait(|py| slots.bind(py).call_method0("acquire")).await?;
        let fetched = async {
            let result = io
                .wait(|py| {
                    let app = py.import("knowledge_records")?;
                    let args = (
                        app.getattr("_read_records")?,
                        reader,
                        &uid,
                        &bases,
                        &body,
                        today,
                    );
                    py.import("async_file")?.call_method1("file_io", args)
                })
                .await?;
            export(&io, &uid, &body, result).await
        }
        .await;
        Python::attach(|py| {
            slots.bind(py).call_method0("release")?;
            let result = fetched?;
            let app = py.import("knowledge_records")?;
            let checks = (
                app.getattr("auth")?.getattr("recheck")?,
                app.getattr("knowledge")?.getattr("visible_ids")?,
                app.getattr("HTTPException")?,
            );
            let mode = body.bind(py).getattr("mode")?;
            knowledge_query_finish(
                uid.bind(py),
                bases.bind(py),
                result.bind(py),
                mode.extract()?,
                request.bind(py),
                app.getattr("_DEADLINES")?.cast()?,
                checks,
            )
            .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_lookup, m)?)?;
    Ok(())
}
