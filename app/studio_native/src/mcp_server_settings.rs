//! Настройки MCP. Группы доступа, разрешённые адреса и ключи остаются в службах Studio.
use crate::mcp_registry::{mcp_add_server, mcp_change_server, mcp_saved_fields};
use crate::mcp_session::{mcp_ids_valid, mcp_name_valid};
use crate::source_exchange::mcp_server_card;
use crate::sqlite::Obj;
use crate::tool_policy::mcp_save_policy;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mcp_selected_servers<'py>(
    uid: &Obj<'py>,
    ids: &Obj<'py>,
    limit: usize,
    lookup: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    if !mcp_ids_valid(ids, limit)? {
        return Err(PyErr::from_value(refused.call1((
            "Выберите не больше 16 подключений MCP",
            "invalid",
            422,
        ))?));
    }
    let rows = PyList::empty(uid.py());
    for sid in ids.try_iter()? {
        rows.append(lookup.call1((uid, sid?))?)?;
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn mcp_server_list<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    rows: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let items = PyList::empty(db.py());
    for row in rows.try_iter()? {
        items.append(mcp_server_card(db, &row?, uid)?)?;
    }
    Ok(obj!(db.py(),"items"=>items))
}

#[pyfunction]
pub(super) fn mcp_server_detail<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    secret: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let card = mcp_server_card(db, row, uid)?;
    let headers = PyDict::new(py);
    if let Some(fields) = secret
        .call1((row,))?
        .cast::<PyDict>()?
        .get_item("headers")?
    {
        for key in fields.try_iter()? {
            headers.set_item(key?, py.None())?;
        }
    }
    card.set_item("headers", headers)?;
    Ok(card)
}

#[pyfunction]
pub(super) fn mcp_save_server<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    body: &Obj<'py>,
    settings: (usize, Obj<'py>, Obj<'py>, Obj<'py>),
    secrets: Four<'py>,
    actions: Four<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (maximum, forbidden, allowed, url_type) = settings;
    let (row, protect, forget, refused) = actions;
    let own = obj!(py, "own"=>true);
    let lookup = |id: &Obj<'py>| row.call((uid, id), Some(&own));
    let old = if sid.is_none() {
        py.None().into_bound(py)
    } else {
        lookup(sid)?
    };
    let invalid = |e: PyErr| -> PyResult<PyErr> {
        if e.is_instance_of::<PyValueError>(py) {
            return Ok(PyErr::from_value(refused.call1((
                e.value(py).str()?,
                "invalid",
                422,
            ))?));
        }
        Ok(e)
    };
    let policy = mcp_save_policy(uid.is_none(), body, &old).or_else(|e| Err(invalid(e)?))?;
    let url = body.getattr("url")?;
    if !mcp_name_valid(&body.getattr("name")?)
        || !allowed.call1((&url,))?.is_truthy()?
        || url_type.call1((url,))?.getattr("fragment")?.is_truthy()?
    {
        return Err(PyErr::from_value(refused.call1((
            "Укажите имя и адрес MCP из списка разрешённых адресов администратора",
            "invalid",
            422,
        ))?));
    }
    let fields = mcp_saved_fields(body, &old, &forbidden, secrets).or_else(|e| Err(invalid(e)?))?;
    let values = fields.add(policy)?.cast_into::<PyTuple>()?;
    let id = if sid.is_none() {
        let Some(id) = mcp_add_server(db, uid, &values, maximum)? else {
            return Err(PyErr::from_value(
                refused.call1(("Не больше 16 подключений MCP",))?,
            ));
        };
        id
    } else {
        mcp_change_server(
            db,
            uid,
            sid,
            &old,
            &values,
            body.getattr("protected")?.is_truthy()?,
            &protect,
        )?;
        forget.call1((sid,))?;
        sid.clone()
    };
    mcp_server_card(db, &lookup(&id)?, uid)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_selected_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_list, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_detail, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_save_server, m)?)?;
    Ok(())
}
