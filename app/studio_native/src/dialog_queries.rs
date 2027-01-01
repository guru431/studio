//! Запросы списка и страниц диалога, файлов проекта и личной медиатеки.
//! Фрагменты политик задаёт сервер. Идентификаторы и курсоры остаются параметрами.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

#[pyfunction]
pub(crate) fn dialog_list_query<'py>(
    projects: &Value<'py>,
    uid: &Value<'py>,
    now: f64,
    ttl: f64,
) -> PyResult<(String, Dict<'py>)> {
    let columns = "c.id, c.user_id, c.title, c.connection_id, c.model, c.updated, c.protected_used, \
                   c.mcp_model_sid, c.pinned, c.project_id, c.seen, c.rowid AS sort_id";
    let sql = format!(
        "WITH visible AS MATERIALIZED (SELECT p.id, p.user_id, g.role{} WHERE {}), accessible AS ( \
        SELECT {columns}, {} AS writable FROM visible p JOIN chats c ON c.project_id = p.id WHERE {} \
        UNION ALL SELECT {columns}, 1 FROM chats c WHERE c.user_id = :uid AND c.project_id IS NULL AND c.deleted IS NULL) \
        SELECT c.*, (SELECT MAX(created) FROM messages WHERE chat_id = c.id) AS last_message_at, \
        m.role, m.status, m.via, m.alive_at, EXISTS (SELECT 1 FROM chat_pending p WHERE p.chat_id = c.id \
        AND p.message_id = m.id AND p.resolved IS NULL AND p.created >= :since) AS asking \
        FROM accessible c LEFT JOIN messages m ON m.rowid = (SELECT rowid FROM messages \
        WHERE c.writable AND chat_id = c.id AND unchosen = 0 ORDER BY created DESC, rowid DESC LIMIT 1) \
        ORDER BY c.updated DESC, c.sort_id DESC",
        projects.getattr("PROJECTS")?,
        projects.getattr("VISIBLE")?,
        projects.getattr("DIALOG_WRITABLE")?,
        projects.getattr("DIALOG_VISIBLE")?
    );
    Ok((sql, obj!(uid.py(),"uid"=>uid,"now"=>now,"since"=>now-ttl)))
}

#[pyfunction]
pub(crate) fn dialog_page_query<'py>(
    chat_id: &Value<'py>,
    before: &Value<'py>,
    since: &Value<'py>,
    point: &Value<'py>,
) -> PyResult<Option<(String, List<'py>, Option<Value<'py>>)>> {
    let args = PyList::new(chat_id.py(), [chat_id])?;
    let mut sql = "SELECT rowid, * FROM messages WHERE chat_id = ?".to_owned();
    if !before.is_none() {
        if point.is_none() {
            return Ok(None);
        }
        sql.push_str(" AND (created, rowid) < (?, ?)");
        args.append(point.get_item(0)?)?;
        args.append(point.get_item(1)?)?;
    }
    sql.push_str(" ORDER BY created DESC, rowid DESC");
    Ok(Some((sql, args, (!point.is_none()).then(|| since.clone()))))
}

#[pyfunction]
pub(crate) fn dialog_attachments_query<'py>(
    chat_id: &Value<'py>,
    page: &Value<'py>,
) -> PyResult<Option<Query<'py>>> {
    let args = PyList::new(chat_id.py(), [chat_id])?;
    let (columns, bounds) = if page.is_none() {
        ("a.*", "")
    } else {
        let n = page.len()?;
        if n == 0 {
            return Ok(None);
        }
        for index in [0, n - 1] {
            let row = page.get_item(index)?;
            args.append(row.get_item("created")?)?;
            args.append(row.get_item("rowid")?)?;
        }
        (
            "a.id, a.message_id, a.kind, a.name, a.media_id, a.chars, a.source_transcript_id, \
          a.artifact_name, CASE WHEN a.text IS NOT NULL THEN 1 END AS text",
            " AND (m.created, m.rowid) BETWEEN (?, ?) AND (?, ?)",
        )
    };
    let sql = format!(
        "SELECT {columns}, media.mime AS mime, m.role AS message_role \
        FROM attachments a JOIN messages m ON m.id = a.message_id \
        LEFT JOIN media ON media.id = a.media_id AND media.user_id = a.user_id \
        WHERE m.chat_id = ?{bounds} ORDER BY a.created, a.rowid"
    );
    Ok(Some((sql, args)))
}

#[pyfunction]
pub(crate) fn dialog_scans_query<'py>(
    chat_id: &Value<'py>,
    target: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(chat_id.py(), [chat_id])?;
    let mut sql = "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id \
        WHERE m.chat_id = ? AND a.kind = 'document'"
        .to_owned();
    if !target.is_none() {
        sql.push_str(" AND (m.created, m.rowid) <= (?, ?)");
        args.append(target.get_item("created")?)?;
        args.append(target.get_item("rowid")?)?;
    }
    Ok((sql, args))
}

#[pyfunction]
pub(crate) fn dialog_dependencies_query<'py>(
    uid: &Value<'py>,
    ids: &Value<'py>,
    scans: bool,
) -> PyResult<Query<'py>> {
    let args = PyList::new(uid.py(), [uid])?;
    for id in ids.try_iter()? {
        args.append(id?)?;
    }
    let marks = vec!["?"; args.len() - 1].join(",");
    let sql = if scans {
        format!(
            "SELECT s.attachment_id, s.id, s.state, EXISTS (SELECT 1 FROM scan_pages p WHERE p.scan_id = s.id \
                 AND p.state IN ('failed', 'waiting')) AS unread FROM scans s WHERE s.user_id = ? AND s.deleted IS NULL \
                 AND s.attachment_id IN ({marks}) ORDER BY s.created, s.rowid"
        )
    } else {
        format!(
            "SELECT id FROM transcripts WHERE user_id = ? AND deleted IS NULL AND id IN ({marks})"
        )
    };
    Ok((sql, args))
}

#[pyfunction]
pub(super) fn project_member_queries<'py>(
    pid: &Value<'py>,
    member: &Value<'py>,
    body: &Value<'py>,
    page: usize,
    writable: &str,
) -> PyResult<(String, String, Dict<'py>)> {
    let params = obj!(pid.py(),"pid"=>pid,"uid"=>member,"role"=>body.getattr("role")?,"size"=>page,"offset"=>body.getattr("offset")?);
    let visible = format!(
        "WITH p AS (SELECT id, user_id, :role AS role FROM chat_projects WHERE id = :pid), \
        visible AS (SELECT c.title, {writable} AS writable, c.updated, c.rowid \
        FROM p JOIN chats c ON c.project_id = p.id WHERE c.deleted IS NULL AND c.protected_used = 0)"
    );
    Ok((
        format!("{visible} SELECT count(*) FROM visible"),
        format!(
            "{visible} SELECT title, writable FROM visible ORDER BY updated DESC, rowid DESC LIMIT :size OFFSET :offset"
        ),
        params,
    ))
}

#[pyfunction]
pub(super) fn media_ordering(
    columns: &Value<'_>,
    sort: &Value<'_>,
    direction: &str,
) -> PyResult<(String, String, &'static str)> {
    let key = columns.get_item(sort)?.extract::<String>()?;
    let (order, after) = if direction == "asc" {
        ("ASC", ">")
    } else {
        ("DESC", "<")
    };
    let sql = format!("{key} {order}, m.id {order}");
    Ok((key, sql, after))
}

#[pyfunction]
pub(super) fn studio_files_query<'py>(
    template: &Value<'py>,
    order: (String, String, String),
    uid: &Value<'py>,
    limit: &Value<'py>,
    filters: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
    cursor: &Value<'py>,
) -> PyResult<(Value<'py>, Dict<'py>)> {
    let (key, order, later) = order;
    let (mid, after, section, project) = filters;
    let args = obj!(uid.py(),"uid"=>uid,"limit"=>limit,"section"=>&section);
    let mut clauses = vec![];
    if mid.is_truthy()? {
        clauses.push("m.id = :mid".to_owned());
        args.set_item("mid", mid)?;
    } else if after.is_truthy()? {
        clauses.push(format!("({key}, m.id) {later} (:value, :after)"));
        args.set_item("value", cursor.get_item(0)?)?;
        args.set_item("after", after)?;
    }
    if section.is_truthy()? {
        clauses.push("f.section = :section".to_owned());
    }
    if project.is_truthy()? {
        clauses.push("f.project_id = :project".to_owned());
        args.set_item("project", project)?;
    }
    let filters = if clauses.is_empty() {
        String::new()
    } else {
        format!("WHERE {}", clauses.join(" AND "))
    };
    let kwargs = obj!(uid.py(),"where"=>filters,"order"=>order);
    Ok((template.call_method("format", (), Some(&kwargs))?, args))
}

#[pyfunction]
pub(super) fn project_dialog_files_query<'py>(
    sources: (String, String),
    order: (String, String, String),
    uid: &Value<'py>,
    pid: &Value<'py>,
    cursor: (Value<'py>, Value<'py>),
    limit: &Value<'py>,
    public_only: bool,
) -> PyResult<(String, Dict<'py>)> {
    let (attached, protected) = sources;
    let (key, order, later) = order;
    let (after, mid) = cursor;
    let sql = format!(
        "WITH attached AS NOT MATERIALIZED ({attached}), protected AS NOT MATERIALIZED ({protected}), visible AS ( \
        SELECT media.*, MAX(a.protected_used) AS protected FROM attached a JOIN media \
        ON media.id = a.media_id AND media.user_id = a.user_id WHERE a.project_id = :pid AND a.deleted IS NULL \
        AND ((NOT :public_only AND a.user_id = :uid) OR NOT EXISTS (SELECT 1 FROM protected hidden \
        WHERE hidden.media_id = a.media_id AND hidden.user_id = a.user_id)) \
        AND (:mid != '' OR a.protected_used OR NOT EXISTS (SELECT 1 FROM chat_project_files f \
        WHERE f.project_id = :pid AND f.media_id = a.media_id AND f.user_id = a.user_id AND f.source_section = 'chat')) \
        GROUP BY media.id) SELECT * FROM visible m \
        WHERE (:mid = '' OR m.id = :mid) AND (:after = '' OR ({key}, m.id) {later} \
        (SELECT {key}, m.id FROM visible m WHERE m.id = :after)) ORDER BY {order} LIMIT :limit"
    );
    let args = obj!(uid.py(),"uid"=>uid,"pid"=>pid,"after"=>after,"mid"=>mid,"limit"=>limit,"public_only"=>public_only);
    Ok((sql, args))
}

#[pyfunction]
pub(super) fn project_member_files_query<'py>(
    pid: &Value<'py>,
    now: f64,
    protected: &str,
) -> PyResult<(String, Dict<'py>)> {
    let sql = format!(
        "WITH project_files AS MATERIALIZED (SELECT * FROM chat_project_files WHERE project_id = :pid), \
        protected AS MATERIALIZED (SELECT DISTINCT user_id, media_id FROM ({protected}) \
        WHERE user_id IN (SELECT user_id FROM project_files)) \
        SELECT f.parent_id, f.id, f.name, f.media_id, f.user_id FROM chat_project_files f \
        LEFT JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id \
        LEFT JOIN protected p ON p.user_id = f.user_id AND p.media_id = f.media_id \
        WHERE f.project_id = :pid AND (f.media_id IS NULL OR (m.id IS NOT NULL AND p.media_id IS NULL)) \
        AND (f.expires_at IS NULL OR f.expires_at>:now) ORDER BY f.media_id IS NOT NULL, f.name_key, f.id"
    );
    Ok((sql, obj!(pid.py(),"pid"=>pid,"now"=>now)))
}

#[pyfunction]
pub(crate) fn project_trash_queries<'py>(
    pid: &Value<'py>,
    selected: &Value<'py>,
) -> PyResult<(Query<'py>, Query<'py>)> {
    let args = PyList::new(pid.py(), [pid])?;
    for row in selected.try_iter()? {
        args.append(row?.get_item("id")?)?;
    }
    let marks = vec!["?"; args.len() - 1].join(",");
    let mut tree_args: Vec<Value<'py>> = args.iter().collect();
    tree_args.push(pid.clone());
    let tree = format!(
        "WITH RECURSIVE tree(root, id, depth) AS ( \
        SELECT id, id, 0 FROM chat_project_files WHERE project_id = ? AND id IN ({marks}) \
        UNION ALL SELECT tree.root, f.id, tree.depth + 1 FROM chat_project_files f JOIN tree ON f.parent_id = tree.id \
        WHERE f.project_id = ?) SELECT tree.root, f.*, (SELECT json_group_array(server_id) \
        FROM chat_project_mcp_sources WHERE file_id=f.id) AS sources \
        FROM tree JOIN chat_project_files f ON f.id=tree.id ORDER BY depth"
    );
    let delete = format!("DELETE FROM chat_project_files WHERE project_id = ? AND id IN ({marks})");
    Ok(((tree, PyList::new(pid.py(), tree_args)?), (delete, args)))
}

#[pyfunction]
pub(crate) fn fork_dialog_values<'py>(
    uid: &Value<'py>,
    chat_id: &Value<'py>,
    row: &Value<'py>,
    title: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = row.py();
    let mut values = vec![
        chat_id.clone(),
        uid.clone(),
        if title.is_none() {
            row.get_item("title")?
        } else {
            title.clone()
        },
    ];
    for key in [
        "connection_id",
        "model",
        "mcp_model_sid",
        "role_id",
        "thinking",
        "effort",
        "mcp_ids",
        "mcp_off",
        "mcp_tools_off",
        "protected_used",
    ] {
        values.push(row.get_item(key)?);
    }
    let web = if row.get_item("protected_used")?.is_truthy()? {
        0i32.into_pyobject(py)?.into_any()
    } else {
        row.get_item("web")?
    };
    values.extend([
        web,
        now.clone(),
        now.clone(),
        now.clone(),
        row.get_item("project_id")?,
        row.get_item("sampling")?,
    ]);
    PyTuple::new(py, values)
}

#[pyfunction]
pub(crate) fn fork_bindings<'py>(
    rows: &Value<'py>,
    ids: &Value<'py>,
    owner: &Value<'py>,
    messages: &Value<'py>,
    columns: Vec<String>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        let reference = if messages.is_none() {
            let origin = row.get_item("generation_origin")?;
            if origin.is_truthy()? {
                origin
            } else {
                id.clone()
            }
        } else {
            messages.get_item(row.get_item("message_id")?)?
        };
        let mut values = vec![ids.get_item(id)?, owner.clone(), reference];
        for key in &columns {
            values.push(row.get_item(key)?);
        }
        out.append(PyTuple::new(py, values)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn fork_drafts<'py>(
    rows: &Value<'py>,
    ids: &List<'py>,
    uid: &Value<'py>,
    now: &Value<'py>,
    columns: Vec<String>,
) -> PyResult<(List<'py>, List<'py>)> {
    let py = rows.py();
    let items = PyList::empty(py);
    let bindings = PyList::empty(py);
    for (index, row) in rows.try_iter()?.enumerate() {
        let item = py.get_type::<PyDict>().call1((row?,))?;
        let id = ids.get_item(index)?;
        item.set_item("id", &id)?;
        item.set_item("created", now)?;
        let mut values = vec![id, uid.clone()];
        for key in &columns {
            values.push(item.get_item(key)?);
        }
        items.append(item)?;
        bindings.append(PyTuple::new(py, values)?)?;
    }
    Ok((items, bindings))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_list_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_page_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_attachments_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_scans_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_dependencies_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_member_queries, m)?)?;
    m.add_function(wrap_pyfunction!(media_ordering, m)?)?;
    m.add_function(wrap_pyfunction!(studio_files_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_dialog_files_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_member_files_query, m)?)?;
    m.add_function(wrap_pyfunction!(project_trash_queries, m)?)?;
    m.add_function(wrap_pyfunction!(fork_dialog_values, m)?)?;
    m.add_function(wrap_pyfunction!(fork_bindings, m)?)?;
    m.add_function(wrap_pyfunction!(fork_drafts, m)?)?;
    Ok(())
}
