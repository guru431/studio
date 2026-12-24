//! Представление Open WebUI. В Shape попадают только фиксированные названия полей.
use crate::text::trim;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

pyo3::create_exception!(owui, Shape, PyException);
type Obj<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
const RESULT_MAX: usize = 2000;
const ARGS_MAX: usize = 2000;
const TYPE_MAX: usize = 64;
const OPTION_LABEL_MAX: usize = 200;
const OPTION_DESCRIPTION_MAX: usize = 2000;
const OPTION_INDEX_MAX: usize = 16;
const PAUSED: (&str, &str) = ("pending", "requires_approval");

macro_rules! obj {
    ($py:expr, $($k:literal => $v:expr),+ $(,)?) => {{
        let d=PyDict::new($py);
        $(d.set_item($k,$v)?;)+
        d
    }};
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("Shape", m.py().get_type::<Shape>())?;
    m.add("RESULT_MAX", RESULT_MAX)?;
    m.add("ARGS_MAX", ARGS_MAX)?;
    m.add("TYPE_MAX", TYPE_MAX)?;
    m.add("OPTION_LABEL_MAX", OPTION_LABEL_MAX)?;
    m.add("OPTION_DESCRIPTION_MAX", OPTION_DESCRIPTION_MAX)?;
    m.add("OPTION_INDEX_MAX", OPTION_INDEX_MAX)?;
    m.add("PAUSED", PAUSED)?;
    m.add_function(wrap_pyfunction!(chat_item, m)?)?;
    m.add_function(wrap_pyfunction!(folder_item, m)?)?;
    m.add_function(wrap_pyfunction!(model_item, m)?)?;
    m.add_function(wrap_pyfunction!(prompt_suggestions, m)?)?;
    m.add_function(wrap_pyfunction!(branch, m)?)?;
    m.add_function(wrap_pyfunction!(call_questions, m)?)?;
    m.add_function(wrap_pyfunction!(chat_files, m)?)?;
    m.add_function(wrap_pyfunction!(normalize, m)?)?;
    Ok(())
}

fn cut(mut s: String, limit: usize) -> String {
    if let Some((i, _)) = s.char_indices().nth(limit - 1) {
        if s[i..].chars().nth(1).is_some() {
            s.truncate(i);
            s.push('…');
        }
    }
    s
}

fn dict<'py>(v: &Value<'py>, what: &'static str) -> PyResult<Obj<'py>> {
    v.cast::<PyDict>()
        .cloned()
        .map_err(|_| Shape::new_err(what))
}

fn string(v: Value<'_>) -> Option<String> {
    v.extract().ok()
}

fn objects<'py>(v: Option<Value<'py>>) -> impl Iterator<Item = Obj<'py>> {
    v.and_then(|v| v.cast_into::<PyList>().ok())
        .into_iter()
        .flat_map(|list| {
            list.into_iter()
                .filter_map(|s| s.cast_into::<PyDict>().ok())
        })
}

trait Fields<'py> {
    fn field(&self, key: &str) -> Option<Value<'py>>;
    fn child(&self, key: &str) -> Option<Obj<'py>> {
        self.field(key)?.cast_into().ok()
    }
    fn list(&self, key: &str) -> Option<Bound<'py, PyList>> {
        self.field(key)?.cast_into().ok()
    }
    fn string(&self, key: &str) -> Option<String> {
        self.field(key).and_then(string)
    }
    fn nonempty(&self, key: &str) -> Option<String> {
        self.string(key).filter(|s| !s.is_empty())
    }
    fn text(&self, key: &str) -> String {
        self.string(key).unwrap_or_default()
    }
    fn number(&self, key: &str) -> Option<Value<'py>> {
        self.field(key).filter(|v| {
            !v.is_instance_of::<PyBool>()
                && (v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>())
        })
    }
    fn flag(&self, key: &str) -> Option<bool> {
        self.field(key)?.cast::<PyBool>().ok().map(|b| b.is_true())
    }
    fn call_id(&self) -> Option<String> {
        self.nonempty("call_id").or_else(|| self.string("id"))
    }
    fn paused(&self) -> bool {
        let s = self.text("status");
        s == PAUSED.0 || s == PAUSED.1
    }
}
impl<'py> Fields<'py> for Obj<'py> {
    // Parsed JSON objects have only string keys.
    fn field(&self, key: &str) -> Option<Value<'py>> {
        self.get_item(key).ok().flatten()
    }
}

fn integer(v: Value<'_>) -> PyResult<Value<'_>> {
    v.py().get_type::<PyInt>().call1((v,))
}
fn updated<'py>(d: &Obj<'py>) -> PyResult<Value<'py>> {
    match d.number("updated_at") {
        Some(v) => integer(v),
        None => Ok(0_i32.into_pyobject(d.py())?.into_any()),
    }
}

#[pyfunction]
fn chat_item<'py>(py: Python<'py>, raw: &Value<'py>) -> PyResult<Obj<'py>> {
    let d = dict(raw, "chat")?;
    let id = d.nonempty("id").ok_or_else(|| Shape::new_err("chat id"))?;
    Ok(
        obj!(py,"id"=>id,"title"=>d.text("title"),"updated"=>updated(&d)?,"folder_id"=>d.string("folder_id"),
        "active"=>d.flag("active")==Some(true),"pending"=>d.flag("pending_approval")==Some(true)),
    )
}

#[pyfunction]
fn folder_item<'py>(py: Python<'py>, raw: &Value<'py>) -> PyResult<Obj<'py>> {
    let d = dict(raw, "folder")?;
    let id = d
        .nonempty("id")
        .ok_or_else(|| Shape::new_err("folder id"))?;
    Ok(obj!(py,"id"=>id,"name"=>d.text("name"),"parent_id"=>d.string("parent_id")))
}

#[pyfunction(signature=(raw,lang,translations=None))]
fn prompt_suggestions<'py>(
    py: Python<'py>,
    raw: &Value<'py>,
    lang: &str,
    translations: Option<Value<'py>>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    let mut list = raw.cast::<PyList>().ok().cloned();
    if let Some(locales) = translations.and_then(|v| v.cast_into::<PyDict>().ok()) {
        for locale in [lang, lang.split('-').next().unwrap_or(lang)] {
            if let Some(v) = locales.field(locale) {
                let found = if let Ok(d) = v.cast::<PyDict>() {
                    d.list("suggestion_prompts")
                } else {
                    v.cast_into::<PyList>().ok()
                };
                if found.is_some() {
                    list = found;
                    break;
                }
            }
        }
    }
    let Some(list) = list else { return Ok(None) };
    let mut items = vec![];
    for item in objects(Some(list.into_any())) {
        let Some(s) = item.string("content").filter(|s| !trim(s).is_empty()) else {
            continue;
        };
        let title = item.list("title");
        let part = |i| {
            title
                .as_ref()
                .and_then(|v| v.get_item(i).ok())
                .and_then(string)
                .filter(|s| !s.is_empty())
        };
        items.push(obj!(py,"title"=>part(0).as_deref().unwrap_or(&s),"description"=>part(1).unwrap_or_default(),"text"=>s));
    }
    Ok(Some(items))
}

#[pyfunction(signature=(raw,suggestions_lang=None))]
fn model_item<'py>(
    py: Python<'py>,
    raw: &Value<'py>,
    suggestions_lang: Option<&str>,
) -> PyResult<Option<Obj<'py>>> {
    let d = dict(raw, "model")?;
    let id = d.nonempty("id").ok_or_else(|| Shape::new_err("model id"))?;
    let meta = d.child("info").and_then(|v| v.child("meta"));
    if id.starts_with("agent:") || meta.as_ref().and_then(|m| m.flag("hidden")) == Some(true) {
        return Ok(None);
    }
    let caps = meta.as_ref().and_then(|m| m.child("capabilities"));
    let enabled = |key| caps.as_ref().and_then(|c| c.flag(key)) != Some(false);
    let result = obj!(py,"id"=>&id,"name"=>d.nonempty("name").unwrap_or(id),"vision"=>enabled("vision"),"file_upload"=>enabled("file_upload"));
    if let Some(lang) = suggestions_lang.filter(|s| !s.is_empty()) {
        let meta = meta
            .or_else(|| d.child("meta"))
            .unwrap_or_else(|| PyDict::new(py));
        let raw = meta
            .field("suggestion_prompts")
            .unwrap_or_else(|| py.None().into_bound(py));
        result.set_item(
            "suggestions",
            prompt_suggestions(py, &raw, lang, meta.field("i18n"))?,
        )?;
    }
    Ok(Some(result))
}

fn text(v: Option<Value<'_>>, sep: &str) -> String {
    if let Some(s) = v.as_ref().and_then(|v| v.extract::<&str>().ok()) {
        return s.to_owned();
    }
    objects(v)
        .filter_map(|p| p.string("text"))
        .collect::<Vec<_>>()
        .join(sep)
}

fn error(v: Option<Value<'_>>) -> PyResult<Option<String>> {
    let Some(v) = v else { return Ok(None) };
    if !v.is_truthy()? {
        return Ok(None);
    }
    let s = if let Ok(d) = v.cast::<PyDict>() {
        d.nonempty("content").unwrap_or_else(|| d.text("message"))
    } else {
        string(v).unwrap_or_default()
    };
    Ok(Some(cut(s, RESULT_MAX)))
}

fn seconds<'py>(d: &Obj<'py>) -> PyResult<Option<Value<'py>>> {
    if let Some(v) = d.number("duration") {
        return Ok(Some(integer(v)?));
    }
    if let (Some(a), Some(b)) = (d.number("started_at"), d.number("ended_at")) {
        let diff = b.sub(a)?;
        return Ok(Some(if diff.gt(0)? {
            integer(diff)?
        } else {
            0i32.into_pyobject(d.py())?.into_any()
        }));
    }
    Ok(None)
}

fn file_id(url: &str) -> Option<String> {
    static FILE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?:^|/)api/v1/files/([A-Za-z0-9_.:-]{1,128})/content(?:\?.*)?\n?$").unwrap()
    });
    FILE.captures(url).map(|c| c[1].to_owned())
}

#[derive(Default)]
struct Files<'py> {
    seen: HashSet<String>,
    items: Vec<Obj<'py>>,
}

impl<'py> Files<'py> {
    fn add(&mut self, py: Python<'py>, id: String, name: String, image: bool) -> PyResult<()> {
        if self.seen.insert(id.clone()) {
            self.items
                .push(obj!(py,"id"=>id,"name"=>name,"kind"=>if image{"image"}else{"file"}));
        }
        Ok(())
    }

    fn extend(&mut self, py: Python<'py>, items: Option<Value<'py>>) -> PyResult<()> {
        for d in objects(items) {
            let inner = d.child("file");
            let meta = inner.as_ref().and_then(|i| i.child("meta"));
            let id = d
                .nonempty("id")
                .or_else(|| inner.as_ref()?.nonempty("id"))
                .or_else(|| file_id(&d.nonempty("url").unwrap_or_else(|| d.text("image_url"))));
            let Some(id) = id else { continue };
            let name = d
                .nonempty("name")
                .or_else(|| meta.as_ref()?.nonempty("name"))
                .or_else(|| inner.as_ref()?.string("filename"))
                .unwrap_or_default();
            let mime = meta
                .as_ref()
                .and_then(|m| m.nonempty("content_type"))
                .unwrap_or_else(|| d.text("content_type"));
            self.add(
                py,
                id,
                name,
                matches!(d.text("type").as_str(), "image" | "input_image")
                    || mime.starts_with("image/"),
            )?;
        }
        Ok(())
    }
}

fn questions<'py>(
    py: Python<'py>,
    args: Option<Value<'py>>,
    display: bool,
) -> PyResult<Option<Obj<'py>>> {
    let Some(mut args) = args else {
        return Ok(None);
    };
    if args.is_instance_of::<PyString>() {
        args = match py.import("json")?.call_method1("loads", (args,)) {
            Ok(data) => data,
            Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
            Err(e) => return Err(e),
        };
    }
    let Ok(args) = args.cast::<PyDict>() else {
        return Ok(None);
    };
    let Some(rows) = args.list("questions").filter(|l| !l.is_empty()) else {
        return Ok(None);
    };
    let allow = args.flag("allow_other") != Some(false);
    let mut found = vec![];
    for row in rows.iter() {
        let Ok(d) = row.cast::<PyDict>() else {
            return Ok(None);
        };
        let (Some(id), Some(q), Some(options)) =
            (d.string("id"), d.string("question"), d.list("options"))
        else {
            return Ok(None);
        };
        let mut choices = vec![];
        let limit = if display {
            OPTION_INDEX_MAX + 1
        } else {
            usize::MAX
        };
        for option in objects(Some(options.into_any())).take(limit) {
            let get = |key, max| {
                if display {
                    cut(option.text(key), max)
                } else {
                    option.text(key)
                }
            };
            choices.push(obj!(py,"label"=>get("label",OPTION_LABEL_MAX),"description"=>get("description",OPTION_DESCRIPTION_MAX)));
        }
        let other = if d.contains("allow_other")? {
            d.flag("allow_other") != Some(false)
        } else {
            allow
        };
        found.push(obj!(py,"id"=>id,"header"=>d.text("header"),"question"=>q,"options"=>choices,"allow_other"=>other));
    }
    Ok(Some(obj!(py,"questions"=>found,"allow_other"=>allow)))
}

fn pending<'py>(py: Python<'py>, d: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let id = d.call_id().unwrap_or_default();
    let name = d.text("name");
    let args = d.field("arguments");
    if name == "ask_user" {
        let Some(found) = questions(py, args, true)? else {
            return Ok(None);
        };
        let card = obj!(py,"call_id"=>id,"kind"=>"question");
        card.update(found.as_mapping())?;
        return Ok(Some(card));
    }
    let args = match args.filter(|a| !a.is_none()) {
        Some(a) if a.is_instance_of::<PyString>() => a.extract()?,
        Some(a) => py
            .import("json")?
            .call_method("dumps", (a,), Some(&obj!(py,"ensure_ascii"=>false)))?
            .extract()?,
        None => String::new(),
    };
    Ok(Some(
        obj!(py,"call_id"=>id,"kind"=>"approval","name"=>name,"arguments"=>cut(args,ARGS_MAX)),
    ))
}

fn message<'py>(py: Python<'py>, key: &str, raw: &Obj<'py>) -> PyResult<Obj<'py>> {
    let mut texts = vec![];
    let mut thoughts = vec![];
    let mut total: Option<Value<'py>> = None;
    let mut calls = vec![];
    let mut results = HashMap::new();
    let mut files = Files::default();
    let mut other = vec![];
    let mut labels = HashSet::new();
    let mut add_label = |s: String| {
        let s = if s.is_empty() {
            "unknown".to_owned()
        } else {
            cut(s, TYPE_MAX)
        };
        if labels.insert(s.clone()) {
            other.push(s);
        }
    };
    for d in objects(raw.field("output")) {
        match d.text("type").as_str() {
            "message" => {
                let s = text(d.field("content"), "");
                if !s.is_empty() {
                    texts.push(s);
                }
            }
            "reasoning" => {
                let mut s = text(d.field("content"), "");
                if s.is_empty() {
                    s = text(d.field("summary"), "\n");
                }
                if !s.is_empty() {
                    thoughts.push(s);
                }
                if let Some(n) = seconds(&d)? {
                    total = Some(if let Some(prev) = total {
                        prev.add(n)?
                    } else {
                        n
                    });
                }
            }
            "function_call" => {
                if d.flag("hidden") != Some(true) {
                    calls.push(d);
                }
            }
            "function_call_output" => {
                if let Some(id) = d.nonempty("call_id") {
                    results.insert(id, d.clone());
                }
                files.extend(py, d.field("files"))?;
                for part in objects(d.field("output")) {
                    if part.text("type") == "input_image" {
                        if let Some(id) = file_id(&part.text("image_url")) {
                            files.add(py, id, String::new(), true)?;
                        }
                    }
                }
            }
            label => add_label(label.to_owned()),
        }
    }
    files.extend(py, raw.field("files"))?;
    let content = if texts.is_empty() {
        raw.text("content")
    } else {
        texts.join("\n\n")
    };
    let reasoning = if thoughts.is_empty() {
        None
    } else {
        Some(obj!(py,"text"=>thoughts.join("\n\n"),"seconds"=>total))
    };
    let done = raw.flag("done") != Some(false);
    let waiting = if done {
        None
    } else {
        calls
            .iter()
            .find(|c| c.paused() && !c.call_id().is_some_and(|id| results.contains_key(&id)))
    };
    let mut card = None;
    if let Some(call) = waiting {
        card = pending(py, call)?;
        if card.is_none() {
            add_label(call.text("name"));
        }
    }
    let mut tools = vec![];
    for call in &calls {
        if card.is_some() && waiting.is_some_and(|c| c.is(call)) {
            continue;
        }
        let id = call.call_id().unwrap_or_default();
        let result = results.get(&id);
        let mut status = call.nonempty("status").unwrap_or_else(|| {
            if result.is_some() {
                "completed".to_owned()
            } else {
                "in_progress".to_owned()
            }
        });
        if result.is_some_and(|r| r.text("status") == "failed") {
            status = "failed".to_owned();
        }
        let output = result.map(|r| cut(text(r.field("output"), "\n"), RESULT_MAX));
        tools.push(
            obj!(py,"call_id"=>id,"name"=>call.text("name"),"status"=>status,"result"=>output),
        );
    }
    Ok(
        obj!(py,"id"=>raw.nonempty("id").as_deref().unwrap_or(key),"role"=>raw.text("role"),"model"=>raw.string("model"),
        "timestamp"=>raw.number("timestamp").map(integer).transpose()?,"text"=>content,"reasoning"=>reasoning,
        "tools"=>tools,"files"=>files.items,"other"=>other,"done"=>done,"error"=>error(raw.field("error"))?,"pending"=>card),
    )
}

struct History<'py> {
    chat: Obj<'py>,
    history: Obj<'py>,
    messages: Obj<'py>,
}
impl<'py> History<'py> {
    fn new(raw: &Obj<'py>) -> PyResult<Self> {
        let chat = raw
            .child("chat")
            .ok_or_else(|| Shape::new_err("chat body"))?;
        let history = chat
            .child("history")
            .ok_or_else(|| Shape::new_err("history"))?;
        let messages = history
            .child("messages")
            .ok_or_else(|| Shape::new_err("messages"))?;
        Ok(Self {
            chat,
            history,
            messages,
        })
    }
    fn walk(&self, mut current: Option<String>) -> impl Iterator<Item = (String, Obj<'py>)> + '_ {
        let mut seen = HashSet::new();
        std::iter::from_fn(move || {
            let key = current.take()?;
            if !seen.insert(key.clone()) {
                return None;
            }
            let raw = self.messages.child(&key)?;
            current = raw.string("parentId");
            Some((key, raw))
        })
        .take(self.messages.len())
    }
}

#[pyfunction]
fn branch<'py>(py: Python<'py>, raw_chat: &Value<'py>) -> PyResult<Obj<'py>> {
    let raw = dict(raw_chat, "chat")?;
    let id = raw
        .nonempty("id")
        .ok_or_else(|| Shape::new_err("chat id"))?;
    let h = History::new(&raw)?;
    let current = h
        .history
        .nonempty("currentId")
        .or_else(|| raw.string("current_message_id"));
    if !h.messages.is_empty() && current.as_deref().unwrap_or("").is_empty() {
        return Err(Shape::new_err("current message"));
    }
    let mut messages = vec![];
    for (key, m) in h.walk(current) {
        messages.push(message(py, &key, &m)?);
    }
    messages.reverse();
    let models = h
        .chat
        .list("models")
        .map(|l| l.iter().filter_map(string).collect::<Vec<_>>())
        .unwrap_or_default();
    Ok(
        obj!(py,"id"=>id,"title"=>raw.nonempty("title").unwrap_or_else(||h.chat.text("title")),"updated"=>updated(&raw)?,
        "pinned"=>raw.flag("pinned")==Some(true),"models"=>models,"folder_id"=>raw.string("folder_id"),"messages"=>messages),
    )
}

#[pyfunction]
fn call_questions<'py>(
    py: Python<'py>,
    raw_chat: &Value<'py>,
    message_id: &str,
    call_id: &str,
) -> PyResult<Bound<'py, PyList>> {
    let h = History::new(&dict(raw_chat, "chat")?)?;
    let output = h.messages.child(message_id).and_then(|d| d.field("output"));
    for call in objects(output) {
        if call.text("type") != "function_call" || call.text("name") != "ask_user" {
            continue;
        }
        let id = match call.field("call_id") {
            Some(v) if v.is_truthy()? => string(v),
            _ => call.string("id"),
        };
        if id.as_deref() == Some(call_id) {
            if let Some(items) =
                questions(py, call.field("arguments"), false)?.and_then(|d| d.list("questions"))
            {
                return Ok(items);
            }
            break;
        }
    }
    Ok(PyList::empty(py))
}

#[pyfunction]
fn chat_files<'py>(raw_chat: &Value<'py>, parent: Option<String>) -> PyResult<Vec<Obj<'py>>> {
    let h = History::new(&dict(raw_chat, "chat")?)?;
    let mut used = HashSet::new();
    for (_, m) in h.walk(parent) {
        used.extend(objects(m.field("files")).filter_map(|f| f.string("id")));
    }
    Ok(objects(h.chat.field("files"))
        .filter(|f| f.string("id").is_some_and(|id| used.remove(&id)))
        .collect())
}

fn paused(output: Option<Value<'_>>) -> bool {
    let mut answered = HashSet::new();
    let mut waiting = vec![];
    for d in objects(output) {
        match d.text("type").as_str() {
            "function_call_output" => {
                let value = d.field("call_id");
                if value
                    .as_ref()
                    .is_none_or(|v| v.is_none() || v.is_instance_of::<PyString>())
                {
                    answered.insert(value.and_then(string));
                }
            }
            "function_call" if d.paused() => waiting.push(d.call_id()),
            _ => {}
        }
    }
    waiting.iter().any(|id| !answered.contains(id))
}

#[pyfunction]
fn normalize<'py>(py: Python<'py>, payload: &Value<'py>) -> PyResult<Vec<Obj<'py>>> {
    let Ok(payload) = payload.cast::<PyDict>() else {
        return Ok(vec![]);
    };
    let Some(event) = payload.child("data") else {
        return Ok(vec![]);
    };
    let kind = event.text("type");
    let chat = payload.string("chat_id");
    let msg = payload.string("message_id");
    let data = event.child("data");
    if kind == "chat:list" {
        return Ok(vec![
            obj!(py,"type"=>"list","chat_id"=>data.as_ref().and_then(|d|d.nonempty("chat_id")).or(chat),
            "folder_id"=>data.and_then(|d|d.string("folder_id"))),
        ]);
    }
    let Some(chat) = chat.filter(|id| !id.is_empty()) else {
        return Ok(vec![]);
    };
    if kind == "chat:title" {
        let title = event.string("data").or_else(|| data?.string("title"));
        return Ok(if let Some(title) = title {
            vec![obj!(py,"type"=>"title","chat_id"=>chat,"title"=>title)]
        } else {
            vec![]
        });
    }
    let Some(d) = data else { return Ok(vec![]) };
    let mut events = vec![];
    let pending =
        || -> PyResult<_> { Ok(obj!(py,"type"=>"pending","chat_id"=>&chat,"message_id"=>&msg)) };
    match kind.as_str() {
        "response:completion" | "chat:completion" if d.text("type").starts_with("response.") => {
            let ty = d.text("type");
            match ty.as_str() {
                "response.output_text.delta" | "response.reasoning_text.delta" => {
                    if let Some(delta) = d.string("delta") {
                        let role = if ty == "response.output_text.delta" {
                            "text"
                        } else {
                            "reasoning"
                        };
                        events.push(obj!(py,"type"=>"delta","chat_id"=>chat,"message_id"=>msg,"kind"=>role,"text"=>delta));
                    }
                }
                "response.output_item.added" | "response.output_item.done" => {
                    if let Some(item) = d.child("item").filter(|i| {
                        i.text("type") == "function_call" && i.flag("hidden") != Some(true)
                    }) {
                        let tool = obj!(py,"call_id"=>item.call_id().unwrap_or_default(),"name"=>item.text("name"),"status"=>item.text("status"));
                        events.push(
                            obj!(py,"type"=>"item","chat_id"=>chat,"message_id"=>msg,"tool"=>tool),
                        );
                    }
                }
                _ => {}
            }
        }
        "chat:active" => {
            events.push(
                obj!(py,"type"=>"active","chat_id"=>&chat,"active"=>d.flag("active")==Some(true)),
            );
            if d.flag("pending_approval") == Some(true) {
                events.push(pending()?);
            }
        }
        "chat:message:error" => {
            events.push(obj!(py,"type"=>"done","chat_id"=>chat,"message_id"=>msg,"error"=>error(d.field("error"))?.unwrap_or_default()));
        }
        "chat:completion" => {
            let problem = error(d.field("error"))?;
            if problem.is_some() || d.flag("done") == Some(true) {
                events.push(
                    obj!(py,"type"=>"done","chat_id"=>chat,"message_id"=>msg,"error"=>problem),
                );
            } else if paused(d.field("output")) {
                events.push(pending()?);
            }
        }
        _ => {}
    }
    Ok(events)
}
