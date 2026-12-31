//! Запросы для файлов диалога, веток и статистики, приём файла в ZIP.
use crate::archive::{ArchiveNames, archive_name};
use crate::reply_export::{chat_archive_crc, chat_archive_size};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use sha2::{Digest, Sha256};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(crate) fn dialog_stats_queries<'py>(
    uid: &Value<'py>,
    by: &str,
    now: &Value<'py>,
    start: &Value<'py>,
    projects: &str,
    visible: &str,
) -> PyResult<Value<'py>> {
    let names = if by == "project" {
        Some((
            format!("SELECT p.id, p.name{projects} WHERE {visible} AND p.inbox=0"),
            obj!(uid.py(),"uid"=>uid,"now"=>now),
        ))
    } else {
        None
    };
    let runs = (
        "WITH runs AS (SELECT m.created, m.model, m.usage, m.gen_ms, c.project_id, ROW_NUMBER() OVER (PARTITION BY \
        coalesce(m.generation_origin, m.id) ORDER BY m.id IS NOT coalesce(m.generation_origin, m.id), m.created, \
        m.rowid) AS copy FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = ? AND c.deleted IS NULL \
        AND m.role = 'assistant' AND m.status <> 'streaming' AND m.created >= ?) SELECT * FROM runs WHERE \
        copy=1",
        (uid, start),
    );
    Ok((names, runs).into_pyobject(uid.py())?.into_any())
}

#[pyfunction]
pub(crate) fn dialog_budget_query<'py>(
    uid: &Value<'py>,
    midnight: &Value<'py>,
    end: &Value<'py>,
) -> PyResult<Value<'py>> {
    let budget = (
        "SELECT chat_token_budget, (SELECT SUM(tokens) FROM chat_daily_usage WHERE user_id = ? AND created >= ? AND \
        created < ?) FROM users WHERE id = ?",
        (uid, midnight, end, uid),
    );
    Ok(budget.into_pyobject(uid.py())?.into_any())
}

#[pyfunction]
pub(crate) fn dialog_file_queries<'py>(chat: &Value<'py>) -> PyResult<Value<'py>> {
    let attachments = (
        "SELECT a.name, a.media_id, md.size, md.mime FROM attachments a JOIN messages m ON m.id = a.message_id JOIN \
        media md ON md.id = a.media_id AND md.user_id = a.user_id WHERE m.chat_id = ? AND m.unchosen = 0 ORDER BY \
        m.created, m.rowid, a.created, a.rowid",
        (chat,),
    );
    let local = (
        "SELECT name, size, mime, media_id FROM chat_media WHERE chat_id = ? AND deleted IS NULL ORDER BY created, \
        rowid",
        (chat,),
    );
    let messages = (
        "SELECT id, tools FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0 AND tools IS NOT \
        NULL ORDER BY created, rowid",
        (chat,),
    );
    Ok((attachments, local, messages)
        .into_pyobject(chat.py())?
        .into_any())
}

#[pyfunction]
pub(crate) fn dialog_version_queries<'py>(
    chat: &Value<'py>,
    uid: &Value<'py>,
    limit: usize,
) -> PyResult<Value<'py>> {
    let recent = (
        "SELECT a.name, a.artifact_name, md.id AS mid, md.mime, m.id AS message_id, m.created, m.rowid AS order_id \
        FROM attachments a JOIN messages m ON m.id = a.message_id JOIN media md ON md.id = a.media_id AND md.user_id = \
        a.user_id WHERE m.chat_id = ? AND m.role = 'assistant' AND m.unchosen = 0 AND a.user_id = ? ORDER BY m.created \
        DESC, m.rowid DESC, a.rowid DESC LIMIT ?",
        (chat, uid, limit + 1),
    );
    let messages = (
        "SELECT id, tools, created, rowid FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0 AND \
        instr(tools, '\"local_media\"') > 0 ORDER BY created DESC, rowid DESC LIMIT ?",
        (chat, limit + 1),
    );
    Ok((recent, messages).into_pyobject(chat.py())?.into_any())
}

#[pyfunction]
pub(crate) fn dialog_archive_queries<'py>(
    chat: &Value<'py>,
    uid: &Value<'py>,
) -> PyResult<Value<'py>> {
    let media = (
        "SELECT a.media_id FROM attachments a JOIN messages m ON m.id=a.message_id WHERE m.chat_id=? AND a.user_id=? \
        UNION SELECT media_id FROM chat_media WHERE chat_id=? AND user_id=? AND deleted IS NULL",
        (chat, uid, chat, uid),
    );
    let attachments = (
        "SELECT a.name, m.rel_path, m.size, a.created FROM attachments a JOIN messages g ON g.id = a.message_id LEFT \
        JOIN media m ON m.id = a.media_id AND m.user_id = a.user_id WHERE g.chat_id = ? AND a.user_id = ? ORDER BY \
        a.created, a.rowid",
        (chat, uid),
    );
    let local = (
        "SELECT c.name, m.rel_path, m.size, c.created FROM chat_media c LEFT JOIN media m ON m.id = c.media_id AND \
        m.user_id = c.user_id WHERE c.chat_id = ? AND c.user_id = ? AND c.deleted IS NULL ORDER BY c.created, \
        c.rowid",
        (chat, uid),
    );
    let messages = (
        "SELECT tools FROM messages WHERE chat_id = ? AND unchosen = 0 ORDER BY created, rowid",
        (chat,),
    );
    Ok((media, attachments, local, messages)
        .into_pyobject(chat.py())?
        .into_any())
}

#[pyfunction]
pub(super) fn dialog_archive_ready(local: &Value<'_>) -> PyResult<bool> {
    for row in local.try_iter()? {
        if row?.get_item(1)?.is_truthy()? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
fn dialog_archive_missing<'py>(names: &Value<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let mut list = String::new();
    for name in names.try_iter()? {
        list.push_str(name?.extract()?);
        list.push('\n');
    }
    if list.is_empty() {
        list.push('\n');
    }
    Ok(PyBytes::new(names.py(), list.as_bytes()))
}

#[pyclass(module = "studio_native._core")]
pub(super) struct ArchiveTransfer {
    room: u64,
    #[pyo3(get)]
    pub(super) crc: u32,
    #[pyo3(get)]
    pub(super) size: u64,
}

#[pymethods]
impl ArchiveTransfer {
    #[new]
    pub(super) fn new(room: u64) -> Self {
        Self {
            room,
            crc: 0,
            size: 0,
        }
    }

    pub(super) fn append(&mut self, chunk: &[u8], live: &Value<'_>) -> PyResult<bool> {
        self.size = self.size.saturating_add(chunk.len() as u64);
        if self.size > self.room || !live.call0()?.is_truthy()? {
            return Ok(false);
        }
        let prior = self.crc;
        self.crc = live.py().detach(|| {
            let mut crc = crc32fast::Hasher::new_with_initial(prior);
            crc.update(chunk);
            crc.finalize()
        });
        Ok(true)
    }
}

#[pyfunction]
pub(super) fn dialog_word_setup(
    document: &Value<'_>,
    title: &Value<'_>,
    mm: &Value<'_>,
    pt: &Value<'_>,
) -> PyResult<()> {
    document
        .getattr("core_properties")?
        .setattr("title", title)?;
    let section = document.getattr("sections")?.get_item(0)?;
    section.setattr("page_width", mm.call1((210,))?)?;
    section.setattr("page_height", mm.call1((297,))?)?;
    let margin = mm.call1((20,))?;
    for key in ["left_margin", "right_margin", "top_margin", "bottom_margin"] {
        section.setattr(key, &margin)?;
    }
    let normal = document.getattr("styles")?.get_item("Normal")?;
    let font = normal.getattr("font")?;
    font.setattr("name", "Calibri")?;
    font.setattr("size", pt.call1((11,))?)?;
    normal
        .getattr("paragraph_format")?
        .setattr("space_after", pt.call1((6,))?)
}

#[pyfunction]
pub(super) fn dialog_printable(tokens: &Value<'_>, document: &Value<'_>) -> PyResult<bool> {
    if tokens.len()? != 1 {
        return Ok(false);
    }
    let token = tokens.get_item(0)?;
    Ok(token.getattr("type")?.eq("html_block")? && token.getattr("content")?.eq(document)?)
}

#[pyfunction]
pub(crate) fn dialog_copy_queries<'py>(
    columns: Vec<String>,
    source: &Value<'py>,
    point: &Value<'py>,
) -> PyResult<(Option<Value<'py>>, String)> {
    if columns.iter().any(|c| {
        c.is_empty()
            || c.as_bytes()[0].is_ascii_digit()
            || c.bytes().any(|b| !b.is_ascii_alphanumeric() && b != b'_')
    }) {
        return Err(PyValueError::new_err("columns"));
    }
    let py = source.py();
    let marks = vec!["?"; columns.len()].join(", ");
    let fields = columns.join(", ");
    if !point.is_none() {
        let sql = format!(
            "SELECT id, generation_origin, {fields} FROM messages WHERE chat_id = ? AND unchosen = 0 \
            AND (created, rowid) < (?, ?) ORDER BY created, rowid"
        );
        let query = (sql, (source, point.get_item(0)?, point.get_item(1)?))
            .into_pyobject(py)?
            .into_any();
        Ok((
            Some(query),
            format!(
                "INSERT INTO messages(id, chat_id, generation_origin, {fields}) VALUES (?, ?, ?, {marks})"
            ),
        ))
    } else if !source.is_none() {
        let ids = source.cast::<PyDict>()?.keys().to_tuple();
        let keys = vec!["?"; ids.len()].join(", ");
        let sql = format!(
            "SELECT id, message_id, {fields} FROM attachments WHERE message_id IN ({keys}) ORDER BY created, rowid"
        );
        let query = (sql, ids).into_pyobject(py)?.into_any();
        Ok((
            Some(query),
            format!(
                "INSERT INTO attachments(id, user_id, message_id, {fields}) VALUES (?, ?, ?, {marks})"
            ),
        ))
    } else {
        Ok((
            None,
            format!("INSERT INTO attachments(id, user_id, {fields}) VALUES (?, ?, {marks})"),
        ))
    }
}

#[pyfunction]
pub(crate) fn dialog_copy_ids<'py>(rows: &Value<'py>, uuid: &Value<'py>) -> PyResult<Dict<'py>> {
    let ids = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        ids.set_item(row?.get_item("id")?, uuid.call0()?.getattr("hex")?)?;
    }
    Ok(ids)
}

#[pyfunction]
pub(super) fn project_block_finish(
    item: &Value<'_>,
    digest: &Value<'_>,
    end: u64,
    size: u64,
    root: &str,
) -> PyResult<bool> {
    let hashes = item.get_item("hashes")?.cast_into::<PyList>()?;
    if !digest.is_none() {
        hashes.append(digest)?;
        item.set_item("offset", end + 1)?;
    }
    if item.get_item("offset")?.eq(size)? {
        let mut sum = Sha256::new();
        for hash in hashes {
            sum.update(hash.cast::<PyBytes>()?.as_bytes());
        }
        if crate::digests::hex(sum.finalize().into()) != root {
            return Ok(false);
        }
        item.set_item("busy", true)?;
    }
    Ok(true)
}

type Source<'py> = (Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(super) fn project_file_write<'py>(
    item: &Value<'py>,
    uid: &Value<'py>,
    pid: &Value<'py>,
    parent: &Value<'py>,
    name: &Value<'py>,
    now: &Value<'py>,
    fields: Source<'py>,
) -> PyResult<Value<'py>> {
    let (mid, section, mtime) = fields;
    let args = (
        item,
        pid,
        uid,
        parent,
        name,
        name.call_method0("casefold")?,
        now,
        &mid,
        section,
        if mid.is_none() { now } else { &mtime },
    );
    Ok(("INSERT INTO chat_project_files(id, project_id, user_id, parent_id, name, name_key, created, \
        media_id, source_section, mtime) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",args).into_pyobject(uid.py())?.into_any())
}

// Данные остаются у асинхронного читателя. Проверки сессии обязательны и перед
// чтением, и после него, когда клиент уже мог отозвать доступ.
type MissingReport<'py> = Option<(Value<'py>, Bound<'py, PyBytes>)>;
type ArchiveFile<'py> = (String, Value<'py>, Value<'py>, bool);

#[pyclass(module = "studio_native._core")]
pub(super) struct ChatArchive {
    cursor: usize,
    names: ArchiveNames,
    missing: Vec<String>,
    writer: Py<PyAny>,
    live: Py<PyAny>,
    #[pyo3(get)]
    room: u64,
    left: u64,
    #[pyo3(get)]
    pub(super) written: usize,
}

impl ChatArchive {
    pub(super) fn active(&self, py: Python<'_>) -> PyResult<bool> {
        self.live.bind(py).call0()?.is_truthy()
    }

    fn metadata<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        now: f64,
        content: &[u8],
    ) -> PyResult<Value<'py>> {
        let crc = chat_archive_crc(py, content, 0);
        self.writer
            .bind(py)
            .call_method1("entry", (name, now, crc, content.len()))
    }
}

#[pymethods]
impl ChatArchive {
    #[new]
    pub(super) fn new<'py>(
        writer: Py<PyAny>,
        live: Py<PyAny>,
        text: &Value<'py>,
        local: &Bound<'py, PyList>,
        maximum: u64,
    ) -> PyResult<Self> {
        let used = chat_archive_size(text, local)?.extract::<u64>()?;
        Ok(Self {
            cursor: 0,
            names: ArchiveNames::default(),
            missing: Vec::new(),
            writer,
            live,
            room: maximum.saturating_sub(used),
            left: 0,
            written: 0,
        })
    }

    pub(super) fn start<'py>(
        &self,
        py: Python<'py>,
        text: &[u8],
        created: f64,
    ) -> PyResult<Option<Value<'py>>> {
        if !self.active(py)? {
            return Ok(None);
        }
        self.metadata(py, "chat.md", created, text).map(Some)
    }

    fn local_name(&mut self, name: &Value<'_>, rel: &Value<'_>) -> Option<String> {
        let plain = archive_name(name, "file");
        if rel.is_none() {
            self.missing.push(plain);
            return None;
        }
        Some(plain)
    }

    fn result_name(
        &self,
        name: &Value<'_>,
        mime: &Value<'_>,
        extensions: &Value<'_>,
    ) -> PyResult<String> {
        let suffix = extensions.call_method1("get", (mime, ".bin"))?;
        Ok(archive_name(name, &format!("result{suffix}")))
    }

    /// Сначала локальные файлы, затем результаты MCP. Открывать следующий
    /// источник можно только после проверки сессии и защиты диалога.
    pub(super) fn next_file<'py>(
        &mut self,
        local: &Bound<'py, PyList>,
        results: &Bound<'py, PyList>,
        now: &Value<'py>,
        extensions: &Value<'py>,
    ) -> PyResult<Option<ArchiveFile<'py>>> {
        while self.cursor < local.len() {
            let row = local.get_item(self.cursor)?;
            self.cursor += 1;
            let path = row.get_item(1)?;
            let Some(name) = self.local_name(&row.get_item(0)?, &path) else {
                continue;
            };
            if !self.active(local.py())? {
                return Ok(None);
            }
            return Ok(Some((name, row.get_item(3)?, path, false)));
        }
        let index = self.cursor - local.len();
        if index >= results.len() || !self.active(local.py())? {
            return Ok(None);
        }
        let row = results.get_item(index)?;
        self.cursor += 1;
        let mime = row.get_item(4)?;
        let name = self.result_name(&row.get_item(0)?, &mime, extensions)?;
        let args = (
            row.get_item(1)?,
            row.get_item(2)?,
            row.get_item(3)?,
            mime,
            self.room,
        );
        Ok(Some((
            name,
            now.clone(),
            args.into_pyobject(local.py())?.into_any(),
            true,
        )))
    }

    pub(super) fn skip(&mut self, name: String) {
        self.missing.push(name);
    }

    pub(super) fn entry<'py>(
        &mut self,
        py: Python<'py>,
        name: &str,
        created: f64,
        crc: u32,
        size: u64,
        remote: bool,
    ) -> PyResult<Option<Value<'py>>> {
        if !self.active(py)? {
            return Ok(None);
        }
        if remote {
            self.room = self
                .room
                .checked_sub(size)
                .ok_or_else(|| PyOSError::new_err("archive result exceeds limit"))?;
        }
        let path = format!("files/{}", self.names.chat(name));
        self.left = size;
        self.written += 1;
        self.writer
            .bind(py)
            .call_method1("entry", (path, created, crc, size))
            .map(Some)
    }

    pub(super) fn next_size(&self, py: Python<'_>, chunk: u64) -> PyResult<u64> {
        if self.left == 0 || !self.active(py)? {
            return Ok(0);
        }
        Ok(chunk.min(self.left))
    }

    pub(super) fn accept(&mut self, block: &Value<'_>) -> PyResult<bool> {
        if !self.active(block.py())? {
            return Ok(false);
        }
        let size = block.len()? as u64;
        if size == 0 {
            return Err(PyOSError::new_err("file got shorter"));
        }
        self.left = self
            .left
            .checked_sub(size)
            .ok_or_else(|| PyOSError::new_err("file exceeds declared size"))?;
        Ok(true)
    }

    #[getter]
    pub(super) fn absent(&self) -> usize {
        self.missing.len()
    }

    pub(super) fn report<'py>(&self, py: Python<'py>, now: f64) -> PyResult<MissingReport<'py>> {
        if self.missing.is_empty() {
            return Ok(None);
        }
        let names = PyList::new(py, &self.missing)?;
        let text = dialog_archive_missing(&names)?;
        Ok(Some((
            self.metadata(py, "missing.txt", now, text.as_bytes())?,
            text,
        )))
    }

    pub(super) fn end<'py>(&self, py: Python<'py>) -> PyResult<Option<Value<'py>>> {
        if !self.active(py)? {
            return Ok(None);
        }
        self.writer.bind(py).call_method0("end").map(Some)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ChatArchive>()?;
    m.add_class::<ArchiveTransfer>()?;
    m.add_function(wrap_pyfunction!(dialog_stats_queries, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_budget_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_file_queries, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_version_queries, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_queries, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_ready, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_missing, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_word_setup, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_printable, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_copy_queries, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_copy_ids, m)?)?;
    m.add_function(wrap_pyfunction!(project_block_finish, m)?)?;
    m.add_function(wrap_pyfunction!(project_file_write, m)?)?;
    Ok(())
}
