//! Отбор и объединение выдачи каталогов. Доступ, HTTP и кэш учётки остаются в Python.
use crate::text::{space, trim, word};
use pyo3::{
    prelude::*,
    types::{PyBytes, PyDict, PyInt, PyList, PySet},
};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn short(v: &Value<'_>) -> PyResult<String> {
    let s = if let Ok(items) = v.cast::<PyList>() {
        let mut parts = Vec::new();
        for item in items.iter().take(4) {
            parts.push(item.str()?.to_string());
        }
        parts.join(", ")
    } else if v.is_truthy()? {
        v.str()?
            .to_string()
            .split(space)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
    } else {
        String::new()
    };
    Ok(s.chars().take(300).collect())
}

fn get<'py>(v: &Value<'py>, k: &str) -> PyResult<Value<'py>> {
    v.call_method1("get", (k,))
}
fn either<'py>(v: &Value<'py>, first: &str, second: &str) -> PyResult<Value<'py>> {
    let value = get(v, first)?;
    if value.is_truthy()? {
        Ok(value)
    } else {
        get(v, second)
    }
}

#[pyfunction]
pub fn catalogue_books<'py>(
    source: &str,
    fmt: &str,
    base: &str,
    items: &Value<'py>,
    signed_in: bool,
) -> PyResult<List<'py>> {
    static MD5: LazyLock<Regex> = LazyLock::new(|| Regex::new("md5=([a-fA-F0-9]{32})").unwrap());
    static BOOK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^/book/[0-9]+/[a-zA-Z0-9]+$").unwrap());
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^/b/([0-9]+)/([\p{L}\p{N}_]+)(?:/opds)?$").unwrap());
    let py = items.py();
    let out = PyList::empty(py);
    let limit = match source {
        "zlib" => 25,
        "archive" => 75,
        _ => 100,
    };
    for item in items.try_iter()?.take(limit) {
        let item = item?;
        let (fields, path, file) = match source {
            "libgen" => {
                let cells = item.call_method1("xpath", ("./td",))?;
                let cell = |i: usize| cells.get_item(i)?.call_method0("text_content");
                if cells.len()? < 9 || trim(cell(7)?.extract()?).to_lowercase() != fmt {
                    continue;
                }
                let hrefs = cells
                    .get_item(8)?
                    .call_method1("xpath", (".//a/@href",))?
                    .extract::<Vec<String>>()?
                    .join(" ");
                let Some(found) = MD5.captures(&hrefs) else {
                    continue;
                };
                (
                    [cell(0)?, cell(1)?, cell(3)?, cell(4)?, cell(6)?],
                    format!("/ads.php?md5={}", &found[1]),
                    found[1].to_lowercase(),
                )
            }
            "flibusta" => {
                let mut selected = None;
                for link in item.call_method1("findall", ("{*}link",))?.try_iter()? {
                    let link = link?;
                    let attr =
                        |name: &str| link.call_method1("get", (name, ""))?.extract::<String>();
                    let href = attr("href")?;
                    let Some(caps) = LINK.captures(&href) else {
                        continue;
                    };
                    if !attr("rel")?.contains("acquisition") {
                        continue;
                    }
                    let ext = if &caps[2] == "download" {
                        attr("type")?
                            .rsplit('/')
                            .next()
                            .unwrap()
                            .split('+')
                            .next()
                            .unwrap()
                            .to_owned()
                    } else {
                        caps[2].to_owned()
                    };
                    if ext == fmt {
                        selected = Some((format!("/b/{}", &caps[1]), href, get(&link, "length")?));
                        break;
                    }
                }
                let Some((path, file, len)) = selected else {
                    continue;
                };
                let field = |tag: &str| item.call_method1("findtext", (tag,));
                (
                    [
                        field("{*}title")?,
                        field("{*}author/{*}name")?,
                        field("{*}issued")?,
                        field("{*}language")?,
                        len,
                    ],
                    path,
                    file,
                )
            }
            "zlib" => {
                let path = format!("/book/{}/{}", item.get_item("id")?, item.get_item("hash")?);
                if !item
                    .call_method1("get", ("extension", ""))?
                    .call_method0("lower")?
                    .eq(fmt)?
                    || !BOOK.is_match(&path)
                {
                    continue;
                }
                let file = if signed_in {
                    path.clone()
                } else {
                    String::new()
                };
                (
                    [
                        item.get_item("title")?,
                        get(&item, "author")?,
                        get(&item, "year")?,
                        get(&item, "language")?,
                        either(&item, "filesizeString", "filesize")?,
                    ],
                    path,
                    file,
                )
            }
            _ => {
                let key = item.get_item("identifier")?.extract::<String>()?;
                if key.is_empty()
                    || key.starts_with('.')
                    || !key.chars().all(|c| word(c) || matches!(c, '-' | '.'))
                    || get(&item, "access-restricted-item")?
                        .to_string()
                        .eq_ignore_ascii_case("true")
                    || !item
                        .call_method1("get", ("format", ""))?
                        .to_string()
                        .to_lowercase()
                        .contains(fmt)
                {
                    continue;
                }
                (
                    [
                        item.get_item("title")?,
                        get(&item, "creator")?,
                        either(&item, "year", "date")?,
                        get(&item, "language")?,
                        get(&item, "item_size")?,
                    ],
                    format!("/details/{key}"),
                    key,
                )
            }
        };
        let [title, author, year, language, size] = fields;
        out.append(obj!(py,"title"=>short(&title)?,"authors"=>vec![short(&author)?],"year"=>short(&year)?.chars().take(4).collect::<String>(),
            "language"=>short(&language)?,"format"=>fmt,"size"=>short(&size)?,"source"=>source,
            "url"=>format!("{base}{path}"),"available"=>!file.is_empty(),"_file"=>file))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn catalogue_query(text: &str) -> String {
    text.split(|c| c != '-' && !word(c))
        .filter(|s| !s.is_empty())
        .take(20)
        .collect::<Vec<_>>()
        .join(" ")
}

#[pyfunction]
pub fn catalogue_trackers(query: &str, enabled: &str) -> Vec<String> {
    let allowed: HashSet<_> = enabled.split(',').collect();
    let mut found = HashSet::new();
    let asked = if query.is_empty() { enabled } else { query };
    asked
        .split(',')
        .map(trim)
        .filter(|s| {
            !s.is_empty()
                && allowed.contains(s)
                && s.bytes()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
                && found.insert(*s)
        })
        .take(8)
        .map(String::from)
        .collect()
}

fn address(split: &Value<'_>, url: &str, file: bool) -> PyResult<String> {
    let parsed = split.call1((url,))?;
    if parsed.getattr("scheme")?.eq("https")?
        && parsed.getattr("hostname")?.is_truthy()?
        && !parsed.getattr("username")?.is_truthy()?
        && !parsed.getattr("query")?.is_truthy()?
        && !parsed.getattr("fragment")?.is_truthy()?
        && (!file
            || parsed
                .getattr("path")?
                .extract::<&str>()?
                .to_lowercase()
                .ends_with(".torrent"))
    {
        return Ok(url.to_owned());
    }
    Ok(String::new())
}

#[pyfunction]
pub fn catalogue_torrents<'py>(
    name: &str,
    category: &str,
    kinds: &Bound<'py, PySet>,
    results: &Value<'py>,
) -> PyResult<List<'py>> {
    static MAGNET: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^magnet:\?xt=urn:btih:(?:[a-f0-9]{40}|[a-z2-7]{32})$").unwrap()
    });
    let py = results.py();
    let split = py.import("urllib.parse")?.getattr("urlsplit")?;
    let out = PyList::empty(py);
    for item in results.try_iter()?.take(300) {
        let item = item?;
        let mut include = false;
        for code in item
            .call_method1("get", ("Category", PyList::empty(py)))?
            .try_iter()?
        {
            let code = code?;
            if !code.is_exact_instance_of::<PyInt>() {
                continue;
            }
            let kind = match code.extract::<u32>() {
                Ok(3030) => "audiobooks",
                Ok(2000..=2999) => "movies",
                Ok(5000..=5999) => "series",
                Ok(7000..=7999) => "books",
                _ => continue,
            };
            if (category == "all" || category == kind) && kinds.contains(kind)? {
                include = true;
                break;
            }
        }
        if !include {
            continue;
        }
        let text = |field: &str| -> PyResult<String> {
            let value = get(&item, field)?;
            Ok(if value.is_truthy()? {
                value.str()?.to_string()
            } else {
                String::new()
            })
        };
        let number = |field: &str| -> PyResult<Value<'py>> {
            let value = get(&item, field)?;
            if value.is_truthy()? {
                py.get_type::<PyInt>().call1((value,))
            } else {
                py.get_type::<PyInt>().call0()
            }
        };
        let url = address(&split, &text("Details")?, false)?;
        let public = item
            .call_method1("get", ("TrackerType", ""))?
            .call_method0("lower")?
            .eq("public")?;
        let magnet = text("MagnetUri")?;
        let magnet = magnet.split('&').next().unwrap();
        let magnet = if public && MAGNET.is_match(magnet) {
            magnet
        } else {
            ""
        };
        let download = if public {
            address(&split, &text("Link")?, true)?
        } else {
            String::new()
        };
        out.append(obj!(py,"title"=>short(&get(&item,"Title")?)?,"url"=>url,"source"=>name,"private"=>!public,
            "_torrent"=>&download,"public_torrent"=>!download.is_empty(),"size"=>number("Size")?,"seeds"=>number("Seeders")?,
            "date"=>short(&get(&item,"PublishDate")?)?.chars().take(10).collect::<String>(),"magnet"=>magnet))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn catalogue_merge<'py>(
    sources: Vec<String>,
    found: &List<'py>,
    limit: usize,
) -> PyResult<(List<'py>, Vec<String>, Option<Value<'py>>)> {
    let py = found.py();
    let mut missing = Vec::new();
    let mut quota = None;
    let combined = PyDict::new(py);
    for (name, result) in sources.into_iter().zip(found.iter()) {
        if result.is_instance_of::<pyo3::exceptions::PyBaseException>() {
            missing.push(name);
            continue;
        }
        let left = result.get_item(1)?;
        if !left.is_none() {
            quota = Some(left);
        }
        for item in result.get_item(0)?.try_iter()? {
            let item = item?;
            let title = item.get_item("title")?.call_method0("casefold")?;
            let authors = item
                .call_method1("get", ("authors", ""))?
                .str()?
                .call_method0("casefold")?;
            let key = (title, authors, get(&item, "year")?);
            if let Some(old) = combined.get_item(&key)? {
                let available =
                    get(&item, "_file")?.is_truthy()? && !get(&old, "_file")?.is_truthy()?;
                if !available
                    && !item
                        .call_method1("get", ("seeds", 0))?
                        .gt(old.call_method1("get", ("seeds", 0))?)?
                {
                    continue;
                }
            }
            combined.set_item(key, item)?;
        }
    }
    let ordered = PyList::empty(py);
    for (i, (_, item)) in combined.iter().enumerate() {
        ordered.append((item.call_method1("get", ("seeds", 0))?.neg()?, i, item))?;
    }
    ordered.sort()?;
    let rows = PyList::empty(py);
    for item in ordered.iter().take(limit) {
        rows.append(item.get_item(2)?)?;
    }
    Ok((rows, missing, quota))
}

#[pyfunction]
pub fn catalogue_public<'py>(rows: &List<'py>) -> PyResult<Vec<Dict<'py>>> {
    let mut result = Vec::new();
    for row in rows.iter() {
        let view = PyDict::new(rows.py());
        for (k, v) in row.cast::<PyDict>()? {
            if !k.extract::<&str>()?.starts_with('_') {
                view.set_item(k, v)?;
            }
        }
        result.push(view);
    }
    Ok(result)
}

#[pyfunction]
pub fn book_content(fmt: &str, raw: &Bound<'_, PyBytes>) -> bool {
    let data = raw.as_bytes();
    if data.is_empty()
        || data[..data.len().min(500)]
            .to_ascii_lowercase()
            .windows(5)
            .any(|s| s == b"<html")
    {
        return false;
    }
    match fmt {
        "epub" | "docx" => data.starts_with(b"PK"),
        "pdf" => data.starts_with(b"%PDF-"),
        "djvu" => data.starts_with(b"AT&TFORM"),
        "doc" => data.starts_with(b"\xd0\xcf\x11\xe0"),
        "rtf" => data.starts_with(b"{\\rtf"),
        "mobi" | "azw3" => data.get(60..68) == Some(b"BOOKMOBI"),
        "fb2" => data[..data.len().min(2048)]
            .windows(11)
            .any(|s| s == b"FictionBook"),
        _ => true,
    }
}
