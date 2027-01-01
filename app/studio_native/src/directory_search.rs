//! Внешние справочники и инструменты поиска. Адрес назначения, токен и результат
//! выбираются локально. Асинхронная отправка и повторная проверка сессии остаются у сервера.
use crate::{
    agent_json::json_decode,
    catalogue_routes::{catalogue_response, catalogue_selection},
    catalogues::{catalogue_books, catalogue_merge, catalogue_torrents},
    directory_replies::{catalogue_channel, reference_rates},
    directory_requests::reference_http,
    lookup_requests::{
        mts_credential, mts_requests, research_page, video_overview, youtube_command,
    },
    reader::subtitle_request,
    sqlite::{Db, Obj},
    video_results::{playlist_view, timed_track, youtube_result},
    web::video_transcript,
    web_inputs::youtube_link,
    web_requests::catalogue_search,
    web_responses::{
        catalogue_download_request, catalogue_payload, exa_response, web_cached_page, web_limits,
        youtube_metadata,
    },
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
use std::fs::File;
use std::io::Read;
use std::path::PathBuf;

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

type ServiceRequest<'py> = (&'static str, &'static str, Dict<'py>);
type CatalogueRequest<'py> = (&'static str, Obj<'py>, Dict<'py>);
type CatalogueFile<'py> = (String, String, String, Option<(String, Dict<'py>)>);
type NumberRequests<'py> = (Vec<String>, List<'py>, String);
type YoutubeMetadata<'py> = (
    Option<Dict<'py>>,
    Option<(Dict<'py>, String, bool, Vec<String>)>,
);

#[pyfunction]
pub(super) fn web_available<'py>(
    connection: &Obj<'py>,
    mcp: bool,
    allowed: &Obj<'py>,
    kinds: &Bound<'py, PyTuple>,
) -> PyResult<List<'py>> {
    if (mcp || (!connection.is_none() && connection.getattr("proxied")?.is_truthy()?))
        && allowed.call1((connection,))?.is_truthy()?
    {
        PyList::new(connection.py(), kinds.iter())
    } else {
        Ok(PyList::empty(connection.py()))
    }
}

#[pyfunction]
pub(super) fn web_exa_configured<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<bool> {
    let row = db.one("SELECT exa_key IS NOT NULL FROM users WHERE id = ?", (uid,))?;
    Ok(row.is_truthy()? && row.get_item(0)?.is_truthy()?)
}

#[pyfunction]
pub(super) fn web_exa_credential<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    decrypt: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one("SELECT exa_key FROM users WHERE id = ?", (uid,))?;
    if row.is_none() {
        return Ok(None);
    }
    let encrypted = row.get_item(0)?;
    if encrypted.is_none() {
        Ok(None)
    } else {
        Ok(Some(decrypt.call1((encrypted,))?))
    }
}

#[pyfunction]
pub(crate) fn web_exa_result<'py>(
    response: &Obj<'py>,
    bad_key: &str,
    error: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (failure, data) = exa_response(
        &response.getattr("content")?,
        response.getattr("status_code")?.extract()?,
        bad_key,
    )?;
    if let Some(reason) = failure {
        return Err(PyErr::from_value(error.call1((reason,))?));
    }
    Ok(data)
}

fn token<'py>(key: &Obj<'py>) -> PyResult<Obj<'py>> {
    if key.is_callable() {
        key.call0()
    } else {
        Ok(key.clone())
    }
}

#[pyfunction]
pub(crate) fn web_cache_request<'py>(
    url: &Obj<'py>,
    key: &Obj<'py>,
    cache: &Obj<'py>,
    limit: usize,
) -> PyResult<Pair<'py>> {
    let none = url.py().None().into_bound(url.py());
    Ok(match web_cached_page(url, cache, &none, limit)? {
        Some(data) => (data, none),
        None => (none, token(key)?),
    })
}

pub(super) fn check_web(active: &Obj<'_>, error: &Obj<'_>) -> PyResult<()> {
    if !active.is_none() && !active.call0()?.is_truthy()? {
        return Err(PyErr::from_value(error.call1(("Интернет выключен",))?));
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn web_research_source(
    row: &Obj<'_>,
    limit: usize,
    active: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<Option<String>> {
    check_web(active, error)?;
    Ok(research_page(row.get_item("url")?.extract()?, limit).map(str::to_owned))
}

#[pyfunction]
pub(super) fn web_search_choice<'py>(
    args: &Dict<'py>,
    kinds: &Obj<'py>,
    maximum: usize,
    preferred: &Obj<'py>,
    key: &Obj<'py>,
    active: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(usize, Option<Obj<'py>>)> {
    check_web(active, error)?;
    let count = web_limits(args, true, kinds, maximum, error)?;
    let fallback = if preferred.is_none() {
        Some(token(key)?)
    } else {
        None
    };
    Ok((count, fallback))
}

#[pyfunction]
pub(super) fn web_video_request<'py>(
    url: &Obj<'py>,
    hosts: &Obj<'py>,
    program: &str,
    error: &Obj<'py>,
) -> PyResult<(String, Vec<String>, String)> {
    let Some(vid) = youtube_link(url, hosts)? else {
        return Err(PyErr::from_value(
            error.call1(("это не адрес ролика YouTube",))?,
        ));
    };
    let (base, canon) = youtube_command(program, &vid);
    Ok((vid, base, canon))
}

#[pyfunction]
fn web_video_playlist<'py>(raw: &Obj<'py>, error: &Obj<'py>) -> PyResult<Dict<'py>> {
    let data = youtube_metadata(raw, true, error)?;
    playlist_view(data.as_any())
}

#[pyfunction]
pub(super) fn web_video_track<'py>(
    raw: &Obj<'py>,
    error: &Obj<'py>,
    options: (bool, bool, bool),
    language: &str,
    base: Vec<String>,
    prefix: &str,
    canon: &str,
) -> PyResult<YoutubeMetadata<'py>> {
    let (info_only, timed, fallback) = options;
    let info = youtube_metadata(raw, false, error)?;
    if info_only {
        return Ok((Some(video_overview(info.as_any(), canon)?), None));
    }
    match subtitle_request(&info, language, fallback, timed, base, prefix, canon) {
        Ok(Some((key, auto, command))) => Ok((None, Some((info, key, auto, command)))),
        Ok(None) => Ok((Some(obj!(raw.py(),"missing_track"=>true)), None)),
        Err(e) if e.is_instance_of::<PyValueError>(raw.py()) => Err(PyErr::from_value(
            error.call1((e.value(raw.py()).to_string(),))?,
        )),
        Err(e) => Err(e),
    }
}

// Эквивалент read_text(errors="replace") с универсальными окончаниями строк.
// Проверяем предел также при чтении, если файл вырос после stat.
fn read_vtt(path: PathBuf, timed: bool) -> std::io::Result<Option<String>> {
    const LIMIT: u64 = 8 << 20;
    let file = File::open(path)?;
    if timed && file.metadata()?.len() > LIMIT {
        return Ok(None);
    }
    let mut bytes = Vec::new();
    file.take(if timed { LIMIT + 1 } else { u64::MAX })
        .read_to_end(&mut bytes)?;
    if timed && bytes.len() as u64 > LIMIT {
        return Ok(None);
    }
    let text = match String::from_utf8(bytes) {
        Ok(text) => text,
        Err(e) => String::from_utf8_lossy(e.as_bytes()).into_owned(),
    };
    Ok(Some(if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text
    }))
}

#[pyfunction]
pub(super) fn web_video_subtitles<'py>(
    path: PathBuf,
    info: &Obj<'py>,
    identity: (&str, &str, &str),
    auto: bool,
    format: &Obj<'py>,
    limits: (f64, usize),
    error: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = info.py();
    let timed = !format.is_none();
    let Some(text) = py.detach(|| read_vtt(path, timed))? else {
        return Err(PyErr::from_value(
            error.call1(("слишком большая дорожка субтитров",))?,
        ));
    };
    let (vid, canon, key) = identity;
    let transcript = video_transcript(py, &text, limits.0)?;
    if timed {
        let srt = format.call((text,), Some(&obj!(py,"vtt"=>true)))?;
        timed_track(
            info,
            key,
            auto,
            PyString::new(py, &transcript).as_any(),
            &srt,
        )
    } else {
        youtube_result(info, vid, canon, key, &transcript, limits.1)
    }
}

#[pyfunction]
pub(super) fn catalogue_connection<'py>(
    source: &str,
    route: &str,
    cookie: &Obj<'py>,
    download: bool,
    payload: Pair<'py>,
    providers: Triple<'py>,
) -> PyResult<CatalogueRequest<'py>> {
    let py = cookie.py();
    let (env, origin, file_route) = providers;
    let key = if source == "jackett" {
        env.get_item("STUDIO_JACKETT_KEY")?
    } else {
        py.None().into_bound(py)
    };
    let (method, options) = catalogue_channel(
        source, route, cookie, download, &key, &payload.0, &payload.1,
    )?;
    let url = if download {
        file_route.call1((source, route))?
    } else {
        origin.call1((source,))?.add(route)?
    };
    Ok((method, url, options))
}

#[pyfunction]
pub(super) fn catalogue_book_request<'py>(
    source: &str,
    query: &str,
    fmt: &str,
    uid: &Obj<'py>,
    origin: &Obj<'py>,
    account: &Obj<'py>,
) -> PyResult<(Obj<'py>, &'static str, Dict<'py>)> {
    let base = origin.call1((source,))?;
    let (route, options) = catalogue_search(uid.py(), source, query, fmt)?;
    if source == "zlib" {
        options.set_item("cookie", account.call1((uid,))?)?
    }
    Ok((base, route, options))
}

#[pyfunction]
pub(super) fn catalogue_book_rows<'py>(
    source: &str,
    fmt: &str,
    base: &str,
    raw: &Obj<'py>,
    cookie: &Obj<'py>,
) -> PyResult<(List<'py>, Obj<'py>, bool)> {
    let (items, user) = catalogue_payload(source, raw)?;
    let signed = cookie.is_truthy()?;
    let profile = source == "zlib" && signed && !user.contains("downloads_limit")?;
    let rows = catalogue_books(source, fmt, base, &items, signed)?;
    Ok((rows, user, profile))
}

#[pyfunction]
pub(super) fn catalogue_profile<'py>(raw: &Obj<'py>) -> PyResult<Obj<'py>> {
    let user = json_decode(raw)?.call_method1("get", ("user",))?;
    if user.is_truthy()? {
        Ok(user)
    } else {
        Ok(PyDict::new(raw.py()).into_any())
    }
}

#[pyfunction]
pub(super) fn catalogue_torrent_rows<'py>(
    name: &str,
    category: &str,
    kinds: &Bound<'py, PySet>,
    raw: &Obj<'py>,
) -> PyResult<List<'py>> {
    catalogue_torrents(
        name,
        category,
        kinds,
        &json_decode(raw)?.get_item("Results")?,
    )
}

#[pyfunction]
pub(super) fn catalogue_results<'py>(
    uid: &Obj<'py>,
    sources: Vec<String>,
    found: &List<'py>,
    limit: usize,
    remember: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let (rows, missing, quota) = catalogue_merge(sources, found, limit)?;
    let code = remember.call1((uid, &rows))?;
    let missing = missing.into_pyobject(py)?;
    let quota = quota.unwrap_or_else(|| py.None().into_bound(py));
    catalogue_response(&rows, &code, missing.as_any(), &quota)
}

#[pyfunction]
pub(super) fn catalogue_book_selection<'py>(
    uid: &Obj<'py>,
    rows: &List<'py>,
    number: i64,
    formats: &Obj<'py>,
    origin: &Obj<'py>,
    account: &Obj<'py>,
) -> PyResult<CatalogueFile<'py>> {
    let (source, key, fmt) = catalogue_selection(rows, number, formats, origin)?;
    let cookie = if source == "zlib" {
        account.call1((uid,))?
    } else {
        uid.py().None().into_bound(uid.py())
    };
    let lookup = catalogue_download_request(&source, &key, &cookie)?;
    Ok((source, key, fmt, lookup))
}

#[pyfunction]
pub(super) fn reference_transport<'py>(
    url: &Obj<'py>,
    auth: &Obj<'py>,
    payload: Triple<'py>,
    parse: &Obj<'py>,
    connection: &Obj<'py>,
) -> PyResult<ServiceRequest<'py>> {
    let mts = !auth.is_none();
    let host = if mts {
        String::new()
    } else {
        parse.call1((url,))?.getattr("host")?.extract()?
    };
    let (params, body, headers) = payload;
    let (service, method, options) = reference_http(&host, mts, &params, &body, &headers)?;
    if mts {
        options.set_item(
            "conn",
            connection.call((), Some(&obj!(url.py(),"id"=>"mts")))?,
        )?;
        options.set_item("auth", auth)?;
    }
    Ok((service, method, options))
}

#[pyfunction]
pub(super) fn reference_rate_series<'py>(
    raw: &Obj<'py>,
    query: &Obj<'py>,
    parse: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let (problem, result, requests) = reference_rates(&parse.call1((raw,))?, query)?;
    if let Some(problem) = problem {
        error.call1((problem,))?;
    }
    Ok((result, requests.unwrap_or_else(|| PyList::empty(raw.py()))))
}

#[pyfunction]
pub(super) fn reference_phone_requests<'py>(
    action: &str,
    query: &Obj<'py>,
    base: &str,
    checks: Triple<'py>,
) -> PyResult<NumberRequests<'py>> {
    let (period, allowed, error) = checks;
    let (numbers, requests) = match mts_requests(action, query, &period) {
        Err(e) if e.is_instance_of::<PyValueError>(query.py()) => {
            error.call1((e.value(query.py()).to_string(),))?;
            return Err(e);
        }
        other => other?,
    };
    let route = requests.get_item(0)?.get_item(0)?;
    if !allowed.call1((format!("{base}{route}"),))?.is_truthy()? {
        error.call1(("Администратору нужно разрешить api.mts.ru", 403))?;
        return Err(PyValueError::new_err(()));
    }
    let field = query.getattr("token")?;
    let token = if field.is_truthy()? {
        field
            .call_method0("get_secret_value")?
            .extract::<String>()?
    } else {
        String::new()
    };
    let Some(token) = mts_credential(&token) else {
        error.call1(("Нужен токен МТС Бизнес API",))?;
        return Err(PyValueError::new_err(()));
    };
    Ok((numbers, requests, format!("Bearer {token}")))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(web_available, m)?)?;
    m.add_function(wrap_pyfunction!(web_exa_configured, m)?)?;
    m.add_function(wrap_pyfunction!(web_exa_credential, m)?)?;
    m.add_function(wrap_pyfunction!(web_exa_result, m)?)?;
    m.add_function(wrap_pyfunction!(web_cache_request, m)?)?;
    m.add_function(wrap_pyfunction!(web_research_source, m)?)?;
    m.add_function(wrap_pyfunction!(web_search_choice, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_request, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_playlist, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_track, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_subtitles, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_connection, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_book_request, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_book_rows, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_profile, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_torrent_rows, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_results, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_book_selection, m)?)?;
    m.add_function(wrap_pyfunction!(reference_transport, m)?)?;
    m.add_function(wrap_pyfunction!(reference_rate_series, m)?)?;
    m.add_function(wrap_pyfunction!(reference_phone_requests, m)?)?;
    Ok(())
}
