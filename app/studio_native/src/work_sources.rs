//! Извлечение новостей из уже загруженных материалов. Разбор XML остаётся у defusedxml.
use crate::sqlite::Obj;
use crate::text::{space, trim};
use crate::web_requests::web_page_target;
use crate::work_items::{Dict, field, folded};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

fn terms(text: &str) -> HashSet<&str> {
    static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{N}_-]{4,}").unwrap());
    WORD.find_iter(text).map(|m| m.as_str()).collect()
}

fn prefix(s: &str, count: usize) -> &str {
    s.char_indices().nth(count).map_or(s, |(i, _)| &s[..i])
}

fn sentences(text: &str) -> Vec<&str> {
    let mut result = Vec::new();
    let mut punctuation = false;
    let mut start = 0;
    for (i, c) in text.char_indices() {
        if c == '\n' || punctuation && space(c) {
            let sentence = trim(&text[start..i]);
            if !sentence.is_empty() {
                result.push(sentence);
                if result.len() == 250 {
                    return result;
                }
            }
            start = i + c.len_utf8();
        }
        punctuation = matches!(c, '.' | '!' | '?');
    }
    let rest = trim(&text[start..]);
    if !rest.is_empty() {
        result.push(rest);
    }
    result
}

fn summary(py: Python<'_>, text: &str, focus: &HashSet<&str>) -> PyResult<String> {
    let sentences = sentences(prefix(text, 30000));
    if sentences.len() <= 2 {
        return Ok(prefix(&sentences.join(" "), 650).to_owned());
    }
    let folded = sentences
        .iter()
        .map(|s| folded(py, s))
        .collect::<PyResult<Vec<_>>>()?;
    let groups: Vec<_> = folded.iter().map(|s| terms(s)).collect();
    let mut counts = HashMap::<&str, usize>::new();
    for word in groups.iter().flatten() {
        *counts.entry(word).or_default() += 1;
    }
    let mut scores: Vec<_> = groups
        .iter()
        .enumerate()
        .map(|(i, words)| {
            let frequency: usize = words.iter().map(|word| counts[word]).sum();
            let weight = frequency as f64 / (words.len().max(1) as f64).sqrt();
            (i, words.intersection(focus).count(), weight)
        })
        .collect();
    scores.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| b.2.total_cmp(&a.2)));
    let (a, b) = (scores[0].0, scores[1].0);
    let joined = format!("{} {}", sentences[a.min(b)], sentences[a.max(b)]);
    Ok(prefix(&joined, 650).to_owned())
}

#[pyfunction]
fn work_summary(py: Python<'_>, text: &str, topic: &str) -> PyResult<String> {
    summary(py, text, &terms(&folded(py, topic)?))
}

fn tag(node: &Obj<'_>) -> PyResult<String> {
    let name = node.getattr("tag")?;
    let value: &str = name.extract()?;
    Ok(value.rsplit('}').next().unwrap_or_default().to_owned())
}

fn clean(node: &Obj<'_>, link: bool, unescape: &Obj<'_>) -> PyResult<String> {
    static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<[^>]{0,500}>").unwrap());
    let mut text = if link {
        node.call_method1("get", ("href",))?
            .extract::<Option<String>>()?
            .unwrap_or_default()
    } else {
        String::new()
    };
    if text.is_empty() {
        for fragment in node.call_method0("itertext")?.try_iter()? {
            text.push_str(fragment?.extract()?);
        }
    }
    let plain = TAG.replace_all(&text, " ");
    let decoded = unescape.call1((plain.as_ref(),))?;
    Ok(decoded
        .extract::<&str>()?
        .split(space)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" "))
}

#[pyfunction]
fn work_feed<'py>(root: &Obj<'py>, url: &str, topic: &str) -> PyResult<Vec<Dict<'py>>> {
    let py = root.py();
    let join = py.import("urllib.parse")?.getattr("urljoin")?;
    let unescape = py.import("html")?.getattr("unescape")?;
    let topic = folded(py, topic)?;
    let focus = terms(&topic);
    let mut stories = Vec::new();
    for entry in root.call_method0("iter")?.try_iter()? {
        let entry = entry?;
        if !matches!(tag(&entry)?.as_str(), "item" | "entry") {
            continue;
        }
        let mut values = HashMap::new();
        for node in entry.try_iter()? {
            let node = node?;
            let key = tag(&node)?;
            match key.as_str() {
                "link"
                    if !node
                        .call_method1("get", ("rel", "alternate"))?
                        .eq("alternate")? =>
                {
                    continue;
                }
                "title" | "link" | "description" | "summary" | "content" | "encoded"
                | "pubDate" | "published" | "updated" => {}
                _ => continue,
            }
            let value = clean(&node, key == "link", &unescape)?;
            values.insert(key, value);
        }
        let first = |keys: &[&str]| {
            keys.iter()
                .filter_map(|k| values.get(*k))
                .find(|v| !v.is_empty())
                .map_or("", String::as_str)
        };
        let link: String = join.call1((url, first(&["link"])))?.extract()?;
        let link = match web_page_target(py, &link) {
            Ok(_) => link.as_str(),
            Err(err) if err.is_instance_of::<PyValueError>(py) => url,
            Err(err) => return Err(err),
        };
        let text = first(&["description", "summary", "content", "encoded"]);
        let title = first(&["title"]);
        if title.is_empty() && text.is_empty() {
            continue;
        }
        let date = first(&["pubDate", "published", "updated"]);
        stories.push(obj!(py, "url"=>prefix(link, 2048), "title"=>if title.is_empty() { url } else { prefix(title,250) },
            "summary"=>summary(py, text, &focus)?, "published"=>prefix(date,80)));
        if stories.len() == 40 {
            break;
        }
    }
    if stories.is_empty() && !matches!(tag(root)?.as_str(), "rss" | "feed" | "RDF") {
        return Err(PyValueError::new_err("feed"));
    }
    Ok(stories)
}

#[pyfunction]
pub(super) fn work_topic<'py>(result: &Obj<'py>, topic: &str) -> PyResult<Option<Vec<Dict<'py>>>> {
    let py = result.py();
    let results = result.call_method1("get", ("results",))?;
    if !results.is_truthy()? {
        return Ok(None);
    }
    let text = field(result, "text")?;
    let topic = folded(py, topic)?;
    let focus = terms(&topic);
    let mut stories = Vec::new();
    for (block, story) in text.split("\n\n").zip(results.try_iter()?) {
        let story = story?.cast_into::<PyDict>()?.copy()?;
        let url = field(story.as_any(), "url")?;
        if url.is_empty() {
            return Err(PyValueError::new_err("empty separator"));
        }
        let body = block.split_once(&url).map_or("", |(_, s)| s);
        story.set_item("summary", summary(py, body, &focus)?)?;
        stories.push(story);
    }
    Ok(Some(stories))
}

/// Ленты разбирает defusedxml с запретом DTD. Обычная статья даёт одну
/// карточку, заголовок и выдержка ограничиваются в символах.
#[pyfunction]
fn work_publication<'py>(
    raw: &Obj<'py>,
    kind: &Obj<'py>,
    encoding: &Obj<'py>,
    url: &str,
    topic: &str,
) -> PyResult<Vec<Dict<'py>>> {
    let py = raw.py();
    let news = py.import("work_news")?;
    let page = news.getattr("web_page")?;
    if page.getattr("FEEDS")?.contains(kind)? {
        let root = news.call_method("fromstring", (raw,), Some(&obj!(py, "forbid_dtd"=>true)))?;
        return work_feed(&root, url, topic);
    }
    let article = page.call_method1("_extract", (raw, kind, encoding))?;
    let headline = article.get_item(0)?;
    let title: &str = headline.extract()?;
    let title = if title.is_empty() {
        url
    } else {
        prefix(title, 250)
    };
    let body = article.get_item(1)?;
    let text: &str = body.extract()?;
    if trim(text).is_empty() {
        return Err(PyValueError::new_err("empty"));
    }
    Ok(vec![
        obj!(py, "url"=>url, "title"=>title, "summary"=>work_summary(py,text,topic)?, "published"=>""),
    ])
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(work_publication, m)?)?;
    m.add_function(wrap_pyfunction!(work_summary, m)?)?;
    m.add_function(wrap_pyfunction!(work_feed, m)?)?;
    m.add_function(wrap_pyfunction!(work_topic, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_preserves_unicode_and_punctuation_without_spaces() {
        assert_eq!(
            sentences(" Первая!\u{2002}Ещё?Нет.\n\nX\r\nY"),
            ["Первая!", "Ещё?Нет.", "X", "Y"]
        );
        assert_eq!(sentences(&"Я.\n".repeat(300)).len(), 250);
        assert_eq!(prefix("Я🙂х", 2), "Я🙂");
    }
}
