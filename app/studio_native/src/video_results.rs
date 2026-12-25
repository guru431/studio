//! Ответы поиска по видео. Загрузка и чтение дорожек остаются в клиенте.
use crate::schema::{at, is, items};
use crate::web::video_clock;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn nonempty<'py>(row: &Value<'py>, k: &str) -> Option<Value<'py>> {
    at(row, &[k]).filter(|v| v.is_truthy().unwrap_or(false))
}

#[pyfunction]
pub fn yt_words(err: &[u8], closed: Vec<String>) -> &'static str {
    let s = String::from_utf8_lossy(err);
    if s.contains("HTTP Error 429") {
        "YouTube временно ограничил запросы — попробуйте позже"
    } else if s.to_lowercase().contains("not a bot") {
        "YouTube требует подтверждения, что запрос не от бота — с адреса сервера субтитры сейчас не получить"
    } else if closed.iter().any(|key| s.contains(key)) {
        "ролик закрыт или недоступен"
    } else {
        "субтитры не получены"
    }
}

#[pyfunction]
pub fn playlist_view<'py>(data: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let mut count = nonempty(data, "playlist_count");
    let entries = PyList::empty(py);
    for row in data.get_item("entries")?.try_iter()?.take(30) {
        let row = row?;
        if !row.is_instance_of::<PyDict>() {
            continue;
        }
        if count.is_none() {
            count = nonempty(&row, "playlist_count");
        }
        entries.append(
            obj!(py, "title" => at(&row, &["title"]), "duration" => at(&row, &["duration"])),
        )?;
    }
    if count.is_none() && entries.len() < 30 {
        count = Some(entries.len().into_pyobject(py)?.into_any());
    }
    Ok(obj!(py, "title" => at(data, &["title"]), "count" => count, "entries" => entries))
}

#[pyfunction]
pub fn video_details<'py>(info: &Value<'py>, url: &str) -> PyResult<Dict<'py>> {
    let py = info.py();
    let live = nonempty(info, "is_live").is_some()
        || is(info, &["live_status"], "is_live")
        || is(info, &["live_status"], "is_upcoming");
    let audio = items(at(info, &["formats"])).any(|f| {
        at(&f, &["acodec"]).is_some_and(|v| !v.is_none() && !v.eq("none").unwrap_or(false))
    });
    let lang = nonempty(info, "language").unwrap_or_else(|| PyString::new(py, "").into_any());
    Ok(
        obj!(py, "public" => is(info, &["availability"],"public"), "live" => live, "url" => url,
            "language" => lang, "audio" => audio),
    )
}

#[pyfunction]
pub fn timed_track<'py>(
    info: &Value<'py>,
    key: &str,
    auto: bool,
    text: &Value<'py>,
    srt: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let translated = auto
        && items(at(info, &["automatic_captions", key]))
            .any(|row| at(&row, &["url"]).is_some_and(|v| v.to_string().contains("tlang=")));
    Ok(obj!(info.py(), "text" => text, "srt" => srt,
            "language" => key.strip_suffix("-orig").unwrap_or(key), "automatic" => auto,
            "translated" => translated))
}

#[pyfunction]
pub fn youtube_result<'py>(
    info: &Value<'py>,
    vid: &str,
    url: &str,
    key: &str,
    body: &str,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let py = info.py();
    let empty = || PyString::new(py, "").into_any();
    let title = nonempty(info, "title").unwrap_or_else(empty);
    let channel = nonempty(info, "channel")
        .or_else(|| nonempty(info, "uploader"))
        .unwrap_or_else(empty);
    let duration = if let Some(sec) = nonempty(info, "duration") {
        py.get_type::<PyInt>().call1((sec,))?
    } else {
        0i32.into_pyobject(py)?.into_any()
    };
    let clock = video_clock(duration.extract()?);
    let lang = key.strip_suffix("-orig").unwrap_or(key);
    let mut text = format!("{title} — {channel}, {clock}, язык {lang}\n{url}\n\n");
    if let Some((end, _)) = body.char_indices().nth(limit) {
        text.push_str(&body[..end]);
        text.push_str("\n\n[субтитры обрезаны]");
    } else {
        text.push_str(body);
    }
    Ok(
        obj!(py, "kind" => "youtube", "id" => vid, "url" => url, "title" => title,
            "channel" => channel, "duration" => duration, "lang" => lang, "text" => text),
    )
}
