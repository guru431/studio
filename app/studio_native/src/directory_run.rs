//! Порядок справочных запросов. Адреса проверяет штатный клиент fetch.
//! Параллельное чтение календарей и каталогов остаётся в текущем цикле asyncio.
use super::{
    CatalogueDownload, catalogue_search_plan, reference_mobile, reference_request, reference_result,
};
use crate::{
    async_task::{Task, Value},
    calendar::calendar_report,
    directory_data::rate_history,
    directory_replies::reference_day_codes,
    directory_requests::{MtsBatch, calendar_requests},
    directory_search::{catalogue_results, reference_rate_series},
    lookup_requests::rates_params,
    sqlite::Obj,
};
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn reference_run(action: &str, query: &Obj<'_>, request: &Obj<'_>, top: &str) -> PyResult<Task> {
    let (route, arg, pending) = reference_request(action, query, request, top)?;
    let (arg, pending) = (arg.unbind(), pending.unbind());
    let (query, request) = (query.clone().unbind(), request.clone().unbind());
    Ok(Task::new(move |io| async move {
        let reply = io.wait(|py| Ok(pending.into_bound(py))).await;
        let (mut data, output) = Python::attach(|py| {
            let app = py.import("reference_tools")?;
            let result = reply.and_then(|data| {
                let uid = request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?;
                let remember = app.getattr("library_search")?.getattr("remember")?;
                let (data, output) = reference_result(
                    route,
                    arg.bind(py),
                    query.bind(py),
                    &uid,
                    data.bind(py),
                    &remember,
                    &app.getattr("error")?,
                )?;
                Ok((data.unbind(), output))
            });
            if let Err(e) = &result {
                if matches!(route, "catalogue-book" | "catalogue")
                    && (e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyKeyError>(py)
                        || e.is_instance(py, &app.getattr("upstream")?.getattr("UpstreamRefused")?))
                {
                    app.call_method1(
                        "error",
                        ("Проверьте код поиска, запрос и доступные каталоги",),
                    )?;
                }
            } else if matches!(route, "catalogue-book" | "catalogue" | "book") {
                app.getattr("auth")?.call_method1("recheck", (&request,))?;
            }
            result
        })?;
        let Some((name, convert)) = output else {
            return Ok(data);
        };
        if let Some(fmt) = convert.filter(|s| !s.is_empty()) {
            data = io
                .wait(|py| {
                    py.import("office_preview")?
                        .call_method1("convert", (data, ".epub", fmt))
                })
                .await?;
            Python::attach(|py| {
                py.import("auth")?
                    .call_method1("recheck", (request,))
                    .map(drop)
            })?;
        }
        Python::attach(|py| {
            Ok(py
                .import("file_tools")?
                .call_method1("download", (name, data))?
                .unbind())
        })
    }))
}

#[pyfunction]
fn reference_calendar_run(query: Value, unavailable: Value) -> Task {
    Task::new(move |io| async move {
        let (urls, fallback) = Python::attach(|py| -> PyResult<_> {
            let q = query.bind(py);
            let (urls, fallback) = calendar_requests(&q.getattr("start")?, &q.getattr("end")?)?;
            Ok((urls, fallback.map(Bound::unbind)))
        })?;
        let calendar = io
            .wait(|py| {
                py.import("reference_tools")?
                    .call_method1("xml_days", (&query, urls))
            })
            .await;
        let (source, days) = match calendar {
            Ok(days) => ("xmlcalendar.ru", days),
            Err(error) => {
                let Some(params) = fallback
                    .filter(|_| Python::attach(|py| error.is_instance(py, unavailable.bind(py))))
                else {
                    return Err(error);
                };
                let raw = io
                    .wait(|py| {
                        py.import("reference_tools")?.call_method(
                            "fetch",
                            ("https://isdayoff.ru/api/getdata", &params),
                            Some(&obj!(py,"raw"=>true)),
                        )
                    })
                    .await?;
                let days = Python::attach(|py| -> PyResult<_> {
                    let fail = py.import("reference_tools")?.getattr("error")?;
                    Ok(reference_day_codes(raw.bind(py), params.bind(py), &fail)?
                        .into_any()
                        .unbind())
                })?;
                ("isdayoff.ru", days)
            }
        };
        Python::attach(|py| {
            let q = query.bind(py);
            Ok(calendar_report(
                &q.getattr("start")?,
                &q.getattr("end")?,
                q.getattr("hours")?.extract()?,
                days.bind(py).cast()?,
                source,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn reference_rates_run(query: Value, parse: Value) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                let q = query.bind(py);
                let params = rates_params(
                    &q.getattr("start")?,
                    &q.getattr("end")?,
                    &py.None().into_bound(py),
                )?;
                py.import("reference_tools")?.call_method(
                    "fetch",
                    ("https://www.cbr.ru/scripts/XML_daily.asp", params),
                    Some(&obj!(py,"raw"=>true)),
                )
            })
            .await?;
        let (result, requests) = Python::attach(|py| -> PyResult<_> {
            let fail = py.import("reference_tools")?.getattr("error")?;
            let (result, requests) =
                reference_rate_series(raw.bind(py), query.bind(py), parse.bind(py), &fail)?;
            Ok((result.unbind(), requests.extract::<Vec<(Value, Value)>>()?))
        })?;
        for (code, params) in requests {
            let raw = io
                .wait(|py| {
                    py.import("reference_tools")?.call_method(
                        "fetch",
                        ("https://www.cbr.ru/scripts/XML_dynamic.asp", params),
                        Some(&obj!(py,"raw"=>true)),
                    )
                })
                .await?;
            Python::attach(|py| {
                let history = rate_history(&parse.bind(py).call1((raw,))?)?;
                result
                    .bind(py)
                    .as_any()
                    .get_item("series")?
                    .set_item(code, history)
            })?;
        }
        Ok(result.into_any())
    })
}

#[pyfunction]
fn reference_mobile_run(
    py: Python<'_>,
    action: String,
    query: Value,
    request: Value,
    base: String,
) -> PyResult<Task> {
    let app = py.import("reference_tools")?;
    let tools = app.getattr("mts_tools")?;
    let checks = (
        app.getattr("period")?,
        app.getattr("upstream")?.getattr("is_allowed")?,
        app.getattr("error")?,
    );
    let response = reference_mobile(
        &action,
        query.bind(py),
        request.bind(py),
        &base,
        &tools,
        &app.getattr("auth")?.getattr("require_admin")?,
        checks,
    )?;
    let (local, plan): (Option<Value>, Obj<'_>) = response.extract()?;
    if let Some(local) = local {
        return Ok(Task::new(move |_| async move { Ok(local) }));
    }
    let (numbers, calls, credential, admin) =
        plan.extract::<(Vec<String>, Vec<(String, Value, Value)>, Value, bool)>()?;
    let mut batch = MtsBatch::new(
        &action,
        numbers,
        admin,
        query.bind(py).getattr("excel")?.is_truthy()?,
    );
    let app = app.unbind();
    Ok(Task::new(move |io| async move {
        for (route, params, body) in calls {
            let value = io
                .wait(|py| {
                    let app = app.bind(py);
                    app.getattr("auth")?.call_method1("recheck", (&request,))?;
                    let headers = app
                        .getattr("mts_tools")?
                        .call_method1("headers", (&action, &query))?;
                    let fields = obj!(py, "body"=>body, "auth"=>&credential, "headers"=>headers);
                    app.call_method("fetch", (format!("{base}{route}"), params), Some(&fields))
                })
                .await?;
            Python::attach(|py| batch.append(value.bind(py)))?;
        }
        let result = Python::attach(|py| -> PyResult<_> {
            let result = batch.result(py)?;
            app.bind(py)
                .getattr("auth")?
                .call_method1("recheck", (request,))?;
            if !batch.excel {
                return Ok(obj!(py,"result"=>result).into_any().unbind());
            }
            Ok(result.unbind())
        })?;
        if !batch.excel {
            return Ok(result);
        }
        let file = io
            .wait(|py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (app.getattr(py, "statement")?, result))
            })
            .await?;
        Python::attach(|py| {
            Ok(py
                .import("file_tools")?
                .call_method1("download", ("statement.xlsx", file))?
                .unbind())
        })
    }))
}

#[pyfunction]
fn catalogue_lookup_run(
    py: Python<'_>,
    uid: Value,
    query: Value,
    torrent: bool,
    enabled: &str,
) -> PyResult<Task> {
    let app = py.import("library_search")?;
    let plan = catalogue_search_plan(
        uid.bind(py),
        query.bind(py),
        torrent,
        &app.getattr("BOOKS")?,
        enabled,
        &app.getattr("recall")?,
    )?;
    let (known, sources, calls): (Option<Value>, Option<Vec<String>>, Vec<Py<PyTuple>>) =
        plan.extract()?;
    let search = app
        .getattr(if torrent { "torrents" } else { "books" })?
        .unbind();
    Ok(Task::new(move |io| async move {
        if let Some(answer) = known {
            return Ok(answer);
        }
        let found = io
            .wait(|py| {
                let pending = calls
                    .into_iter()
                    .map(|args| search.bind(py).call1(args))
                    .collect::<PyResult<Vec<_>>>()?;
                py.import("asyncio")?.call_method(
                    "gather",
                    PyTuple::new(py, pending)?,
                    Some(&obj!(py,"return_exceptions"=>true)),
                )
            })
            .await?;
        Python::attach(|py| {
            let limit = query.bind(py).getattr("limit")?.extract()?;
            let remember = py.import("library_search")?.getattr("remember")?;
            Ok(catalogue_results(
                uid.bind(py),
                sources.unwrap_or_default(),
                found.bind(py).cast()?,
                limit,
                &remember,
            )?
            .into_any()
            .unbind())
        })
    }))
}

#[pyfunction]
fn catalogue_download_run(uid: &Obj<'_>, code: &Obj<'_>, number: i64) -> PyResult<Task> {
    let py = uid.py();
    let app = py.import("library_search")?;
    let mut book = CatalogueDownload::new(
        uid,
        code,
        number,
        &app.getattr("recall")?,
        &app.getattr("FORMATS")?,
        &app.getattr("origin")?,
        &app.getattr("zlib_user")?,
    )?;
    let app = app.unbind();
    Ok(Task::new(move |io| async move {
        let mut raw = Python::attach(|py| py.None());
        loop {
            let step = Python::attach(|py| -> PyResult<_> {
                let app = app.bind(py);
                let limit = app.getattr("documents")?.getattr("DOC_MAX")?.extract()?;
                Ok(book
                    .step(raw.bind(py), &app.getattr("file_route")?, limit)?
                    .map(|(path, options)| (path.unbind(), options.unbind())))
            })?;
            let Some((path, options)) = step else { break };
            raw = io
                .wait(|py| {
                    app.bind(py).call_method(
                        "request",
                        (&book.source, path),
                        Some(options.bind(py)),
                    )
                })
                .await?;
        }
        io.wait(|py| {
            let checked = Bound::new(py, book)?.getattr("checked")?;
            py.import("asyncio")?.call_method1(
                "to_thread",
                (checked, raw, py.import("office_tools")?.getattr("unpack")?),
            )
        })
        .await
    }))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reference_run, m)?)?;
    m.add_function(wrap_pyfunction!(reference_rates_run, m)?)?;
    m.add_function(wrap_pyfunction!(reference_calendar_run, m)?)?;
    m.add_function(wrap_pyfunction!(reference_mobile_run, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_lookup_run, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_download_run, m)?)?;
    Ok(())
}
