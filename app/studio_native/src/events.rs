//! Валидация событий, досылок и состояние карточек моста.
use crate::schema::{at, is, string};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

pub(super) fn project_id(s: &str) -> bool {
    s.len() == 16 && s.bytes().all(hex)
}
fn hex(b: u8) -> bool {
    b.is_ascii_digit() || matches!(b, b'a'..=b'f')
}

#[pyfunction]
pub fn chat_id(chat: &Value<'_>) -> bool {
    chat.extract::<&str>().is_ok_and(|s| {
        s.len() == 36
            && s.bytes().enumerate().all(|(i, b)| {
                if matches!(i, 8 | 13 | 18 | 23) {
                    b == b'-'
                } else {
                    hex(b)
                }
            })
    })
}

#[pyfunction]
pub fn project_path(path: &Value<'_>, limit: usize) -> bool {
    path.extract::<&str>().is_ok_and(|s| valid_path(s, limit))
}

pub(super) fn valid_path(s: &str, limit: usize) -> bool {
    s.is_empty()
        || (s.chars().count() <= limit
            && !s.contains('\\')
            && !s.chars().any(char::is_control)
            && s.split('/').all(|p| !matches!(p, "" | "." | "..")))
}

pub(super) fn scope(item: &Value<'_>) -> bool {
    at(item, &["project"])
        .and_then(string)
        .is_some_and(|s| project_id(&s))
        && at(item, &["chat"]).is_some_and(|c| chat_id(&c))
}

fn listed(word: Option<Value<'_>>, words: &Value<'_>) -> bool {
    word.is_some_and(|s| s.is_instance_of::<PyString>() && words.contains(s).unwrap_or(false))
}

#[pyfunction]
pub fn bridge_event(frame: &Value<'_>, kinds: &Value<'_>) -> bool {
    scope(frame) && listed(at(frame, &["e", "k"]), kinds)
}

#[pyfunction]
pub fn completion_batch(
    items: &Value<'_>,
    limit: usize,
    done: &Value<'_>,
    ask: &Value<'_>,
) -> bool {
    let Ok(items) = items.cast::<PyList>() else {
        return false;
    };
    items.len() <= limit
        && items.iter().all(|item| {
            if !scope(&item) {
                return false;
            }
            let status = at(&item, &["status"]);
            let question = listed(status.clone(), ask);
            (question || listed(status, done))
                && at(&item, &["ago"])
                    .is_some_and(|n| n.is_exact_instance_of::<PyInt>() && n.ge(0).unwrap_or(false))
                && at(&item, &["known"]).is_none_or(|k| {
                    k.is_exact_instance_of::<PyBool>()
                        && (question || !k.is_truthy().unwrap_or(true))
                })
                && ["request_id", "turn"].iter().all(|key| {
                    at(&item, &[key]).is_none_or(|s| {
                        s.extract::<&str>().is_ok_and(|id| {
                            (1..=64).contains(&id.len())
                                && id
                                    .bytes()
                                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
                        })
                    })
                })
        })
}

#[pyfunction]
pub fn event_place(name: &str, android: bool, project_name: &Value<'_>) -> String {
    if android {
        return "Android".into();
    }
    if let Ok(s) = project_name.extract::<&str>() {
        if !matches!(s, "" | "." | "..")
            && s.chars().count() <= 255
            && !s.contains(['/', '\\'])
            && !s.chars().any(|c| c.is_ascii_control())
        {
            return format!("{name} · {s}");
        }
    }
    name.into()
}

#[pyfunction]
pub fn event_card<'py>(
    cards: &Dict<'py>,
    aid: i64,
    frame: &Value<'py>,
    body: &Value<'py>,
    now: f64,
    ask: &Value<'py>,
    limit: usize,
) -> PyResult<()> {
    let py = frame.py();
    let e = frame.get_item("e")?;
    let key = (aid, frame.get_item("project")?, frame.get_item("chat")?);
    if is(&e, &["k"], "ask") && listed(at(&e, &["kind"]), ask) {
        if cards.contains(&key)? {
            cards.del_item(&key)?;
        }
        cards.set_item(
            &key,
            obj!(py, "project" => &key.1, "request_id" => at(&e, &["request_id"]),
            "body" => body, "at" => now, "seen" => 0_f64, "sent" => PyDict::new(py)),
        )?;
        while cards.len() > limit {
            let Some((first, _)) = cards.iter().next() else {
                break;
            };
            cards.del_item(first)?;
        }
    } else if let Some(card) = cards.get_item(&key)? {
        let clear = match e.get_item("k")?.extract::<&str>()? {
            "done" => true,
            "snapshot" => {
                at(&e, &["asks"]).is_some_and(|v| v.cast::<PyList>().is_ok_and(|l| l.is_empty()))
            }
            "asked" => {
                let id = card.get_item("request_id")?;
                id.is_none() || id.eq(at(&e, &["request_id"]))?
            }
            _ => false,
        };
        if clear {
            cards.del_item(key)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn check_cards(cards: &Dict<'_>, aid: i64, checks: bool, now: f64) -> PyResult<()> {
    for (key, card) in cards.iter() {
        if key.get_item(0)?.eq(aid)? {
            if checks {
                card.set_item("check", now)?;
            } else if card.contains("check")? {
                card.del_item("check")?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn event_words<'py>(
    e: &Value<'py>,
    ask: &Dict<'py>,
    done: &Dict<'py>,
) -> PyResult<Option<Value<'py>>> {
    let (words, key) = match e.get_item("k")?.extract::<&str>()? {
        "ask" => (ask, "kind"),
        "done" => (done, "status"),
        "queue"
            if ["paused", "waiting"].iter().all(|name| {
                at(e, &[name]).is_some_and(|v| {
                    v.is_exact_instance_of::<PyBool>() && v.is_truthy().unwrap_or(false)
                })
            }) =>
        {
            return Ok(Some(
                obj!(e.py(), "ru" => "очередь ждёт вас", "en" => "the queue is waiting for you")
                    .into_any(),
            ));
        }
        _ => return Ok(None),
    };
    match at(e, &[key]).filter(|v| v.is_instance_of::<PyString>()) {
        Some(value) => words.get_item(value),
        None => Ok(None),
    }
}
