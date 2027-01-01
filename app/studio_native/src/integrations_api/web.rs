//! Планирование и запуск веб-инструментов. Загрузка ключа выполняется после
//! проверки вида инструмента, аргументов и происхождения адреса.
use super::{Dict, List, Obj, Task, Value, db};
use crate::catalogue_routes::{catalogue_account, catalogue_file_route, catalogue_recall};
use crate::directory_data::catalogue_categories;
use crate::directory_search::{web_available, web_exa_configured, web_exa_credential};
use crate::reader::{ddgs_results, web_specs};
use crate::video_results::yt_words;
use crate::web::{result_links, subtitle_track, video_transcript, web_links};
use crate::web_delivery::{web_page_document, web_run};
use crate::web_inputs::{web_environment, web_model_text, youtube_link};
use crate::web_requests::{
    catalogue_setting, catalogue_store, web_call_arguments, web_call_label, web_call_plan,
};
use crate::web_responses::exa_response;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::BTreeSet;

#[pyfunction]
#[pyo3(signature=(conn,*,mcp_model=false))]
fn web_enabled_tools<'py>(conn: &Obj<'py>, mcp_model: bool) -> PyResult<List<'py>> {
    let py = conn.py();
    web_available(
        conn,
        mcp_model,
        &py.import("cleaner_route")?.getattr("web_allowed")?,
        py.import("web")?.getattr("KINDS")?.cast()?,
    )
}

#[pyfunction]
fn web_tool_specs(py: Python<'_>, kinds: Vec<String>) -> PyResult<Vec<Dict<'_>>> {
    let app = py.import("web")?;
    web_specs(
        kinds,
        &app.getattr("_SPECS")?,
        app.getattr("PAGE_MAX")?.extract()?,
    )
}

#[pyfunction]
fn web_has_exa_key(user_id: &Obj<'_>) -> PyResult<bool> {
    web_exa_configured(&db(user_id.py())?, user_id)
}

#[pyfunction]
fn web_exa_key<'py>(user_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = user_id.py();
    let app = py.import("web")?;
    match web_exa_credential(
        &db(py)?,
        user_id,
        &py.import("security")?.getattr("decrypt")?,
    ) {
        Err(err) if err.matches(py, &app.getattr("InvalidToken")?)? => Err(PyErr::from_value(
            app.call_method1("ToolError", (app.getattr("NO_KEY")?,))?,
        )),
        other => other,
    }
}

#[pyfunction]
fn web_exa_error(r: &Obj<'_>) -> PyResult<Option<String>> {
    let key = r.py().import("web")?.getattr("BAD_KEY")?;
    Ok(exa_response(
        &r.getattr("content")?,
        r.getattr("status_code")?.extract()?,
        key.extract()?,
    )?
    .0)
}

#[pyfunction]
fn web_ytdlp_environment(py: Python<'_>) -> PyResult<Dict<'_>> {
    let os = py.import("os")?;
    let root = if os.getattr("name")?.eq("nt")? {
        Some(
            os.getattr("environ")?
                .call_method1("get", ("SYSTEMROOT", r"C:\Windows"))?
                .extract::<String>()?,
        )
    } else {
        None
    };
    let folder = py.import("web")?.getattr("YTDLP_CACHE")?;
    let deno = folder.call_method1("joinpath", ("deno",))?.str()?;
    let cache = folder.call_method1("joinpath", ("cache",))?.str()?;
    web_environment(py, deno.extract()?, cache.extract()?, root.as_deref())
}

#[pyfunction]
fn web_youtube_id(url: &Obj<'_>) -> PyResult<Option<String>> {
    youtube_link(url, &url.py().import("web")?.getattr("YOUTUBE_HOSTS")?)
}

#[pyfunction]
#[pyo3(signature=(info,requested=""))]
fn web_pick_track(info: &Dict<'_>, requested: &str) -> PyResult<Option<(String, bool)>> {
    subtitle_track(info, requested)
}

#[pyfunction]
fn web_vtt_text(py: Python<'_>, vtt: &str) -> PyResult<String> {
    video_transcript(
        py,
        vtt,
        py.import("web")?.getattr("PARAGRAPH_SEC")?.extract()?,
    )
}

#[pyfunction]
fn web_ytdlp_error(py: Python<'_>, err: &[u8]) -> PyResult<&'static str> {
    Ok(yt_words(
        err,
        py.import("web")?.getattr("_YT_CLOSED")?.extract()?,
    ))
}

fn limits(app: &Bound<'_, PyModule>) -> PyResult<(usize, usize)> {
    Ok((
        app.getattr("QUERY_MAX")?.extract()?,
        app.getattr("URL_MAX")?.extract()?,
    ))
}

#[pyfunction]
fn web_requested_args<'py>(kind: &Obj<'py>, arguments: &Obj<'py>) -> PyResult<Dict<'py>> {
    let app = kind.py().import("web")?;
    let (query, url) = limits(&app)?;
    web_call_arguments(kind, arguments, app.getattr("_SPECS")?.cast()?, query, url)
}

#[pyfunction]
fn web_requested_label(kind: &Obj<'_>, args: &Obj<'_>) -> PyResult<String> {
    let app = kind.py().import("web")?;
    web_call_label(
        kind,
        args,
        app.getattr("_SPECS")?.cast()?,
        app.getattr("LABEL_MAX")?.extract()?,
    )
}

#[pyfunction]
fn web_step_text<'py>(step: &Dict<'py>) -> PyResult<Obj<'py>> {
    web_model_text(
        step,
        step.py().import("web")?.getattr("NOTHING")?.extract()?,
    )
}

#[pyfunction]
#[pyo3(signature=(text,*,max_length=None))]
fn web_text_links<'py>(text: &Obj<'py>, max_length: Option<usize>) -> PyResult<Dict<'py>> {
    web_links(
        text.py(),
        if text.is_truthy()? {
            text.extract()?
        } else {
            ""
        },
        max_length,
    )
}

#[pyfunction]
fn web_result_links<'py>(step: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = step.py();
    let rows = step.call_method1("get", ("results",))?;
    if !rows.is_truthy()? {
        return Ok(PyDict::new(py));
    }
    result_links(py, &rows)
}

#[pyfunction]
fn web_ddgs_search<'py>(query: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = query.py();
    let ddgs = py.import("ddgs")?.getattr("DDGS")?;
    let options = obj!(py, "region"=>"ru-ru", "max_results"=>py.import("web")?.getattr("SEARCH_RESULTS")?, "backend"=>"yandex,yahoo");
    let rows = ddgs
        .call((), Some(&obj!(py,"timeout"=>5)))
        .and_then(|client| client.call_method("text", (query,), Some(&options)));
    match rows {
        Ok(data) => ddgs_results(&data).map(Some),
        // Диагностика провайдера может содержать запрос пользователя.
        Err(err) if err.is_instance_of::<PyException>(py) => Ok(None),
        Err(err) => Err(err),
    }
}

#[pyfunction]
fn web_extract_page(
    raw: &Obj<'_>,
    kind: &str,
    encoding: Option<&str>,
) -> PyResult<(String, String)> {
    let py = raw.py();
    let documents = if kind == "application/pdf" {
        py.import("documents")?.into_any()
    } else {
        py.None().into_bound(py)
    };
    web_page_document(
        raw,
        kind,
        encoding,
        py.import("web_page")?.getattr("IGNORED")?.cast()?,
        &documents,
    )
}

#[pyfunction]
fn web_invoke_tool<'py>(
    name: &Obj<'py>,
    arguments: &Obj<'py>,
    kinds: &Obj<'py>,
    known: Option<&Dict<'py>>,
    providers: (Value, Value, Value),
    page_cache: Value,
) -> PyResult<Task> {
    let py = name.py();
    let app = py.import("web")?;
    let bounds = limits(&app)?;
    let (refusal, plan) = web_call_plan(
        name,
        arguments,
        kinds,
        known,
        app.getattr("NAMES")?.cast()?,
        app.getattr("_SPECS")?.cast()?,
        &app.getattr("YOUTUBE_HOSTS")?,
        bounds,
        &app.getattr("NOT_OFFERED")?,
        &app.getattr("NOT_KNOWN")?,
    )?;
    if let Some(refusal) = refusal {
        let reply = refusal.into_any().unbind();
        return Ok(Task::new(move |_| async move { Ok(reply) }));
    }
    let limits = (
        app.getattr("SEARCH_RESULTS")?.extract()?,
        bounds.1,
        app.getattr("PAGE_MAX")?.extract()?,
    );
    let callbacks = (
        providers.0,
        providers.1,
        providers.2,
        app.getattr("ToolError")?.unbind(),
    );
    let request = plan.expect("accepted web request").extract()?;
    Ok(web_run(
        request,
        kinds.clone().unbind(),
        limits,
        callbacks,
        page_cache,
    ))
}

#[pyfunction]
fn catalogue_book_origin(py: Python<'_>, source: &str) -> PyResult<String> {
    catalogue_setting(
        source,
        &py.import("library_search")?.getattr("BOOKS")?,
        &py.import("os")?.getattr("environ")?,
    )
}

#[pyfunction]
fn catalogue_user_cookie(uid: &Obj<'_>) -> PyResult<String> {
    let accounts = uid
        .py()
        .import("os")?
        .call_method1("getenv", ("STUDIO_BOOK_ZLIB_ACCOUNTS", "{}"))?;
    catalogue_account(&accounts, uid)
}

#[pyfunction]
fn catalogue_download_route(py: Python<'_>, source: &str, link: &str) -> PyResult<String> {
    let origin = py
        .import("library_search")?
        .call_method1("origin", (source,))?;
    let key = format!("STUDIO_BOOK_{}_FILES", source.to_uppercase());
    let configured = py.import("os")?.call_method1("getenv", (key, ""))?;
    catalogue_file_route(py, origin.extract()?, link, configured.extract()?)
}

#[pyfunction]
fn catalogue_allowed_categories(py: Python<'_>) -> PyResult<BTreeSet<&'static str>> {
    let enabled = py
        .import("os")?
        .call_method1("getenv", ("STUDIO_TORRENT_CATEGORIES",))?;
    Ok(catalogue_categories(enabled.extract()?))
}

#[pyfunction]
fn catalogue_remember<'py>(uid: &Obj<'py>, rows: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    catalogue_store(
        &py.import("library_search")?.getattr("SEARCHES")?,
        uid,
        rows,
        py.import("clock")?.call_method0("NOW")?.extract()?,
        &py.import("secrets")?.call_method1("token_hex", (6,))?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,code,torrent=None))]
fn catalogue_recall_rows<'py>(
    uid: &Obj<'py>,
    code: &Obj<'py>,
    torrent: Option<bool>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    catalogue_recall(
        py.import("library_search")?.getattr("SEARCHES")?.cast()?,
        uid,
        code,
        py.import("clock")?.call_method0("NOW")?.extract()?,
        torrent,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(web_enabled_tools, m)?)?;
    m.add_function(wrap_pyfunction!(web_tool_specs, m)?)?;
    m.add_function(wrap_pyfunction!(web_has_exa_key, m)?)?;
    m.add_function(wrap_pyfunction!(web_exa_key, m)?)?;
    m.add_function(wrap_pyfunction!(web_exa_error, m)?)?;
    m.add_function(wrap_pyfunction!(web_ytdlp_environment, m)?)?;
    m.add_function(wrap_pyfunction!(web_youtube_id, m)?)?;
    m.add_function(wrap_pyfunction!(web_pick_track, m)?)?;
    m.add_function(wrap_pyfunction!(web_vtt_text, m)?)?;
    m.add_function(wrap_pyfunction!(web_ytdlp_error, m)?)?;
    m.add_function(wrap_pyfunction!(web_requested_args, m)?)?;
    m.add_function(wrap_pyfunction!(web_requested_label, m)?)?;
    m.add_function(wrap_pyfunction!(web_step_text, m)?)?;
    m.add_function(wrap_pyfunction!(web_text_links, m)?)?;
    m.add_function(wrap_pyfunction!(web_result_links, m)?)?;
    m.add_function(wrap_pyfunction!(web_ddgs_search, m)?)?;
    m.add_function(wrap_pyfunction!(web_extract_page, m)?)?;
    m.add_function(wrap_pyfunction!(web_invoke_tool, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_book_origin, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_user_cookie, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_download_route, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_allowed_categories, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_remember, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_recall_rows, m)?)
}
