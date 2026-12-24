//! Подготовка истории для модели. Сервер уже выбрал строки диалога и действующую выжимку.
use crate::context::{edit_content, merge_content};
use crate::schema::{at, items};
use crate::tool_view::tool_history;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::collections::HashSet;
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Skill = (String, String);
type Head = (String, String, usize, Option<Skill>);
type Summary<'py> = (List<'py>, String, Option<String>);
type Refusal<'py> = (Bound<'py, PySet>, Bound<'py, PySet>, String);
type Edits<'py> = (Option<(String, List<'py>)>, Option<Dict<'py>>);

fn steps<'py>(row: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let py = row.py();
    let raw = row.get_item("tools")?;
    if !raw.is_truthy()? {
        return Ok(None);
    }
    let text = raw.extract::<&str>()?;
    let data = crate::mcp::rpc_json(py, text.as_bytes(), 512)
        .or_else(|_| py.import("json")?.call_method1("loads", (raw,)))?;
    Ok(Some(data))
}

#[pyfunction]
pub fn refused_turns(
    rows: &List<'_>,
    model: Option<&str>,
    unsent: Vec<String>,
    context: &str,
    oversized: Option<&Bound<'_, PySet>>,
) -> PyResult<HashSet<String>> {
    let mut refused = HashSet::new();
    let mut asked: Vec<String> = vec![];
    for row in rows.iter() {
        if row.get_item("role")?.eq("user")? {
            asked.push(row.get_item("id")?.extract()?);
            continue;
        }
        if row.get_item("status")?.eq("error")?
            && (model.is_none() || row.get_item("model")?.eq(model)?)
        {
            let error = row.get_item("error")?;
            let words = error.extract::<Option<&str>>()?.unwrap_or("");
            let content = row.get_item("content")?;
            if (!content.is_truthy()? || content.eq(words)?)
                && !unsent.iter().any(|s| words.starts_with(s))
            {
                if let (Some(ids), Some(last)) = (oversized, asked.last()) {
                    if words.starts_with(context)
                        && !steps(&row)?.is_some_and(|s| s.is_truthy().unwrap_or_default())
                    {
                        ids.add(last)?;
                    }
                }
                refused.extend(asked.drain(..));
            }
        }
        asked.clear();
    }
    Ok(refused)
}

fn completed(row: &Value<'_>) -> PyResult<bool> {
    Ok(matches!(
        row.get_item("status")?.extract::<&str>()?,
        "done" | "stopped"
    ))
}

#[pyfunction]
pub fn sent_documents<'py>(
    rows: &List<'py>,
    attachments: &Dict<'py>,
    upto: &str,
    refused: &Bound<'py, PySet>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.iter() {
        let id = row.get_item("id")?;
        if completed(&row)? && row.get_item("role")?.eq("user")? && !refused.contains(&id)? {
            for a in items(attachments.get_item(&id)?) {
                if a.get_item("kind")?.eq("document")? && a.get_item("text")?.is_truthy()? {
                    out.append(a)?;
                }
            }
        }
        if id.eq(upto)? {
            break;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn excerpt_candidates<'py>(
    docs: &List<'py>,
    edge: i64,
    ratio: f64,
) -> PyResult<Vec<Value<'py>>> {
    let sizes = PyDict::new(docs.py());
    for doc in docs.iter() {
        let n = (doc.get_item("text")?.len()? as f64 / ratio).ceil() as i64;
        sizes.set_item(doc.get_item("id")?, n)?;
    }
    let mut large = vec![];
    for (id, size) in sizes.iter() {
        let n = size.extract::<i64>()?;
        if n > edge {
            large.push((n, id));
        }
    }
    large.sort_by_key(|(size, _)| std::cmp::Reverse(*size));
    Ok(large.into_iter().map(|(_, id)| id).collect())
}

#[pyfunction]
pub fn user_content<'py>(
    text: &str,
    attachments: &List<'py>,
    excerpts: Option<&Dict<'py>>,
    document: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = attachments.py();
    let mut body = String::new();
    let mut pics = vec![];
    for a in attachments.iter() {
        match a.get_item("kind")?.extract::<&str>()? {
            "document" => {
                let cut = match excerpts.filter(|v| !v.is_empty()) {
                    Some(all) => all.get_item(a.get_item("id")?)?,
                    None => None,
                };
                body.push_str(document.call1((&a, cut))?.extract()?);
            }
            "image" => pics.push(a.get_item("media_id")?),
            _ => (),
        }
    }
    body.push_str(text);
    if pics.is_empty() {
        return Ok(PyString::new(py, &body).into_any());
    }
    let parts = PyList::empty(py);
    parts.append(obj!(py,"type"=>"text","text"=>body))?;
    for id in pics {
        parts.append(obj!(py,"type"=>"image_url","media_id"=>id))?;
    }
    Ok(parts.into_any())
}

fn last_user<'py>(rows: &List<'py>) -> PyResult<Option<Value<'py>>> {
    if rows.is_empty() {
        return Ok(None);
    }
    let last = rows.get_item(rows.len() - 1)?;
    Ok(last.get_item("role")?.eq("user")?.then_some(last))
}

fn prefix(row: &Value<'_>, text: &str) -> PyResult<()> {
    row.set_item(
        "content",
        edit_content(row.py(), &row.get_item("content")?, text, true)?,
    )
}

#[pyfunction]
pub fn compose_history<'py>(
    rows: &List<'py>,
    attachments: &Dict<'py>,
    upto: &str,
    refusal: Refusal<'py>,
    head: Option<(String, usize)>,
    edits: Edits<'py>,
    formatters: (Value<'py>, Value<'py>),
) -> PyResult<(List<'py>, Vec<Vec<String>>)> {
    let py = rows.py();
    let (refused, oversized, warning) = refusal;
    let (replacement, excerpts) = edits;
    let (document, history) = formatters;
    let out = PyList::empty(py);
    let empty = PyList::empty(py);
    let mut ids: Vec<Vec<String>> = vec![];
    let skip = head.as_ref().map_or(0, |(_, n)| n + 1);
    for row in rows.iter().skip(skip) {
        let id = row.get_item("id")?.extract::<String>()?;
        if completed(&row)? {
            let last = last_user(&out)?;
            if row.get_item("role")?.eq("user")? {
                let content = if let Some((text, atts)) =
                    replacement.as_ref().filter(|_| id == upto)
                {
                    user_content(text, atts, excerpts.as_ref(), &document)?
                } else if refused.contains(&id)? {
                    let mut text = String::new();
                    for a in items(attachments.get_item(&id)?) {
                        let name = a.get_item("name")?;
                        writeln!(text, "{}", warning.replacen("{}", &name.to_string(), 1)).unwrap();
                    }
                    if oversized.contains(&id)? {
                        text.push_str(
                            "[Предыдущий запрос превысил окно контекста и не был обработан.]",
                        );
                    } else {
                        text.push_str(row.get_item("content")?.extract()?);
                    }
                    PyString::new(py, &text).into_any()
                } else {
                    let atts = attachments
                        .get_item(&id)?
                        .map(|a| a.cast_into::<PyList>())
                        .transpose()?;
                    user_content(
                        row.get_item("content")?.extract()?,
                        atts.as_ref().unwrap_or(&empty),
                        excerpts.as_ref(),
                        &document,
                    )?
                };
                if let Some(last) = last {
                    last.set_item(
                        "content",
                        merge_content(py, &last.get_item("content")?, &content)?,
                    )?;
                    ids.last_mut().unwrap().push(id.clone());
                } else {
                    out.append(obj!(py,"role"=>"user","content"=>content))?;
                    ids.push(vec![id.clone()]);
                }
            } else {
                let content = row.get_item("content")?;
                if let Some(last) = last {
                    let kept = PyList::empty(py);
                    for s in items(steps(&row)?) {
                        if !s.contains("note")?
                            && !s.contains("part")?
                            && !at(&s, &["auto"]).is_some_and(|v| v.is_truthy().unwrap_or_default())
                        {
                            kept.append(s)?;
                        }
                    }
                    if !kept.is_empty() {
                        prefix(&last, &tool_history(&kept, &history)?)?;
                        if !content.is_truthy()? {
                            ids.last_mut().unwrap().push(id.clone());
                        }
                    }
                }
                if content.is_truthy()? {
                    out.append(obj!(py,"role"=>"assistant","content"=>content))?;
                    ids.push(vec![id.clone()]);
                }
            }
        }
        if id == upto {
            break;
        }
    }
    if let Some((header, n)) = head {
        if !out.is_empty() && out.get_item(0)?.get_item("role")?.eq("user")? {
            prefix(&out.get_item(0)?, &header)?;
        } else {
            out.insert(0, obj!(py,"role"=>"user","content"=>header))?;
            ids.insert(0, vec![rows.get_item(n)?.get_item("id")?.extract()?]);
        }
    }
    Ok((out, ids))
}

fn strip(turns: &List<'_>, i: usize, text: &str) -> PyResult<bool> {
    let turn = turns.get_item(i)?.cast_into::<PyDict>()?;
    let original = turn.as_any().get_item("content")?;
    let stripped = edit_content(turn.py(), &original, text, false)?;
    if original.eq(&stripped)? {
        return Ok(false);
    }
    let changed = turn.copy()?;
    changed.set_item("content", stripped)?;
    turns.set_item(i, changed)?;
    Ok(true)
}

#[pyfunction]
pub fn summary_turns<'py>(
    messages: &List<'py>,
    ids: &List<'py>,
    applied: Option<Head>,
    skill: Option<Skill>,
) -> PyResult<Summary<'py>> {
    let turns = messages.get_slice(0, messages.len());
    let mut seed = String::new();
    let mut held = None;
    if let Some((head, summary, _, old)) = applied {
        if !turns.is_empty() && strip(&turns, 0, &head)? {
            seed = summary;
            held = old;
        }
    }
    let mut keep = None;
    if let Some((id, text)) = skill {
        if let Some((_, previous)) = held.as_ref().filter(|(k, _)| *k == id) {
            return Ok((turns, seed, Some(previous.clone())));
        }
        for i in 0..turns.len() {
            if ids.get_item(i)?.contains(&id)? && strip(&turns, i, &text)? {
                keep = Some(text);
                break;
            }
        }
    }
    if let Some((_, old)) = held {
        turns.insert(0, obj!(messages.py(),"role"=>"user","content"=>old))?;
    }
    Ok((turns, seed, keep))
}
