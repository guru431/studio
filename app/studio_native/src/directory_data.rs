//! Ответы справочных служб и подготовка параметров поиска по каталогам.
//! Сетевые обращения, перечни разрешённых адресов и ключи остаются у сервера.
use crate::services::{rate_codes, rate_series};
use crate::text::trim;
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
use std::collections::BTreeSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Params = Vec<(&'static str, String)>;

fn add_price<'py>(row: &Dict<'py>, item: &Value<'py>) -> PyResult<()> {
    let nominal = row
        .py()
        .get_type::<PyInt>()
        .call1((item.call_method1("findtext", ("Nominal",))?,))?;
    row.set_item("nominal", nominal)?;
    row.set_item("rub", item.call_method1("findtext", ("Value",))?)
}

// Для периода возвращаем только соответствие ISO-кодов идентификаторам сервиса.
#[pyfunction]
pub fn rate_snapshot<'py>(
    root: &Value<'py>,
    query: &Bound<'py, PyString>,
    period: bool,
) -> PyResult<(Option<&'static str>, Dict<'py>)> {
    let py = root.py();
    let items = PyDict::new(py);
    let names = PyDict::new(py);
    for item in root.call_method1("findall", ("Valute",))?.try_iter()? {
        let item = item?;
        let key = item.call_method1("findtext", ("CharCode",))?;
        names.set_item(&key, item.call_method1("findtext", ("Name",))?)?;
        items.set_item(key, item)?;
    }
    let codes = rate_codes(&names, query, period)?;
    let rates = PyDict::new(py);
    if codes.is_empty() || (period && codes.len() > 10) {
        return Ok((
            Some(if codes.is_empty() {
                "Курс не опубликован"
            } else {
                "За период выберите до 10 валют"
            }),
            rates,
        ));
    }
    for code in codes {
        let item = items.as_any().get_item(&code)?;
        if period {
            rates.set_item(code, item.getattr("attrib")?.get_item("ID")?)?;
        } else {
            let row = PyDict::new(py);
            add_price(&row, &item)?;
            rates.set_item(code, row)?;
        }
    }
    if period {
        return Ok((None, rates));
    }
    Ok((
        None,
        obj!(py,"date"=>root.call_method1("get",("Date",))?,"rates"=>rates),
    ))
}

#[pyfunction]
pub fn rate_history<'py>(root: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = root.py();
    let rows = PyList::empty(py);
    for item in root.call_method1("findall", ("Record",))?.try_iter()? {
        let item = item?;
        let row = obj!(py, "date"=>item.call_method1("get",("Date",))?);
        add_price(&row, &item)?;
        rows.append(row)?;
    }
    rate_series(&rows)
}

#[pyfunction]
pub fn mts_code<'py>(query: &str, errors: &Dict<'py>, statuses: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = errors.py();
    let code = trim(query);
    let key = if (3..=4).contains(&code.len()) && code.bytes().all(|b| b.is_ascii_digit()) {
        code.parse::<i32>().unwrap_or(-1)
    } else {
        -1
    };
    let mut description = if let Some(row) = errors.get_item(key)? {
        row.call_method1("get", ("desc",))?
    } else {
        py.None().into_bound(py)
    };
    if !description.is_truthy()? {
        description = statuses.call_method1("get", (key,))?;
    }
    if !description.is_truthy()? {
        description = PyString::new(py, "См. справочник МТС").into_any();
    }
    Ok(obj!(py, "code"=>code, "description"=>description,
        "url"=>"https://support.mts.ru/mts_biznes_api/opisanie-kodov-rezultatov-otvetov/kodi-oshibok-mts-biznes-api"))
}

#[pyfunction]
pub fn archive_books(query: &str) -> Params {
    let mut params = vec![
        ("q", format!("({query}) AND mediatype:texts")),
        ("rows", "75".to_string()),
        ("output", "json".to_string()),
    ];
    params.extend(
        [
            "title",
            "identifier",
            "creator",
            "language",
            "format",
            "date",
            "year",
            "access-restricted-item",
            "item_size",
        ]
        .into_iter()
        .map(|name| ("fl[]", name.to_owned())),
    );
    params
}

#[pyfunction]
pub fn archive_torrents(
    query: &str,
    category: &str,
    allowed: BTreeSet<String>,
    limit: usize,
) -> PyResult<Params> {
    let kind = |key: &str| match key {
        "books" => Ok("mediatype:texts"),
        "movies" => Ok("(mediatype:movies AND NOT collection:television)"),
        "series" => Ok("(mediatype:movies AND collection:television)"),
        "audiobooks" => Ok("collection:librivoxaudio"),
        _ => Err(PyKeyError::new_err(key.to_owned())),
    };
    let filter = if category == "all" {
        let filters = allowed
            .iter()
            .map(|s| kind(s))
            .collect::<PyResult<Vec<_>>>()?;
        format!("({})", filters.join(" OR "))
    } else {
        kind(category)?.to_owned()
    };
    Ok(vec![
        (
            "q",
            format!(r#"({query}) AND {filter} AND format:"Archive BitTorrent""#),
        ),
        ("fl[]", "identifier".to_owned()),
        ("fl[]", "title".to_owned()),
        ("rows", limit.to_string()),
        ("output", "json".to_owned()),
    ])
}

#[pyfunction]
pub fn catalogue_categories(configured: Option<&str>) -> BTreeSet<&'static str> {
    ["books", "movies", "series", "audiobooks"]
        .into_iter()
        .filter(|name| configured.is_none_or(|s| s.split(',').any(|v| v == *name)))
        .collect()
}

#[pyfunction]
pub fn catalogue_quota<'py>(user: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if !user.contains("downloads_limit")? {
        return Ok(None);
    }
    let int = user.py().get_type::<PyInt>();
    let limit = int.call1((user.get_item("downloads_limit")?,))?;
    let used = int.call1((user.call_method1("get", ("downloads_today", 0))?,))?;
    let remaining = limit.sub(used)?;
    Ok(Some(if remaining.lt(0)? {
        int.call0()?
    } else {
        remaining
    }))
}

#[pyfunction]
pub fn catalogue_expire(searches: &Value<'_>, now: f64) -> PyResult<()> {
    let mut expired = Vec::new();
    for key in searches.try_iter()? {
        let key = key?;
        if searches.get_item(&key)?.get_item(0)?.le(now)? {
            expired.push(key);
        }
    }
    for key in expired {
        searches.del_item(key)?;
    }
    while searches.len()? >= 256 {
        searches.call_method1("popitem", (false,))?;
    }
    Ok(())
}

#[pyfunction]
pub fn torrent_target(
    items: &Bound<'_, PyList>,
    number: isize,
) -> PyResult<(Option<String>, Option<String>)> {
    let invalid = || PyValueError::new_err(());
    if number < 1 || number as usize > items.len() {
        return Err(invalid());
    }
    let item = items.get_item(number as usize - 1)?;
    if item.call_method1("get", ("private",))?.is_truthy()? {
        return Err(invalid());
    }
    let magnet = item.call_method1("get", ("magnet",))?;
    if magnet.is_truthy()? {
        let value = magnet.extract::<&str>()?;
        return Ok((
            Some(value.split_once('&').map_or(value, |(s, _)| s).to_string()),
            None,
        ));
    }
    for field in ["torrent", "_torrent"] {
        let value = item.call_method1("get", (field,))?;
        if value.is_truthy()? {
            return Ok((None, Some(value.extract()?)));
        }
    }
    Err(invalid())
}

#[pyfunction]
pub fn torrent_content(raw: &[u8]) -> bool {
    raw.starts_with(b"d") && raw.ends_with(b"e") && memchr::memmem::find(raw, b"4:infod").is_some()
}

#[pyfunction]
pub fn archive_book_path(files: &Value<'_>, fmt: &str, key: &str) -> PyResult<String> {
    let suffix = format!(".{fmt}");
    for file in files.try_iter()? {
        let file = file?;
        let name = file.call_method1("get", ("name", ""))?;
        let value = name.extract::<&str>()?;
        if value.to_lowercase().ends_with(&suffix)
            && !file.call_method1("get", ("private",))?.is_truthy()?
            && !value.contains('/')
        {
            let quoted = files
                .py()
                .import("urllib.parse")?
                .call_method1("quote", (value, ""))?;
            return Ok(format!("/download/{key}/{}", quoted.extract::<&str>()?));
        }
    }
    Err(PyValueError::new_err(()))
}

#[pyfunction]
pub fn catalogue_href<'py>(links: &Value<'py>, key: &str) -> PyResult<Value<'py>> {
    let module = links.py().import("urllib.parse")?;
    let parse = module.getattr("urlsplit")?;
    let params = module.getattr("parse_qs")?;
    for href in links.try_iter()? {
        let href = href?;
        let url = parse.call1((&href,))?;
        if url.getattr("path")?.extract::<&str>()?.rsplit('/').next() != Some("get.php") {
            continue;
        }
        let query = params.call1((url.getattr("query")?,))?;
        let md5 = query.call_method1("get", ("md5", [""]))?.get_item(0)?;
        if md5.call_method0("lower")?.eq(key)? {
            return Ok(href);
        }
    }
    Err(PyValueError::new_err(()))
}
