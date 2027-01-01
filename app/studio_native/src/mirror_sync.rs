//! Пакеты одной передачи зеркала. Сокеты и разрешения остаются у вызывающей стороны.
use crate::{
    agent_json::{json_decode, mirror_digest},
    mirror_catalog::mirror_get_copy,
    mirror_plan::{mirror_bytes, mirror_chunk_bytes},
    mirror_store::mirror_commit_pair,
    mirror_transfer::{mirror_same_address, mirror_started, mirror_states},
    mirrors::MirrorBatches,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;

// Один набор изменений для чтения, применения и следующего состояния обеих сторон.
#[pyclass]
pub(super) struct MirrorTransfer {
    updates: Py<PyDict>,
    remove: Py<PyList>,
    total: u128,
    submit: bool,
    batches: MirrorBatches,
}

#[pymethods]
impl MirrorTransfer {
    #[new]
    pub(super) fn new<'py>(
        comparison: &Obj<'py>,
        selected: &Obj<'py>,
        select: &Obj<'py>,
        chunk: u64,
    ) -> PyResult<Self> {
        let plan = comparison.getattr("result")?;
        if plan.get_item("plan")?.ne(selected.getattr("plan")?)? {
            return Err(PyValueError::new_err("plan"));
        }
        let (updates, remove) = select
            .call1((
                plan,
                selected,
                comparison.getattr("updates")?,
                comparison.getattr("remove")?,
            ))?
            .extract::<(Dict<'py>, List<'py>)>()?;
        let batches = MirrorBatches::new(&updates, chunk)?;
        let total = mirror_bytes(&updates)?;
        let submit =
            !updates.is_empty() || !remove.is_empty() || comparison.getattr("current")?.is_none();
        Ok(Self {
            updates: updates.unbind(),
            remove: remove.unbind(),
            total,
            submit,
            batches,
        })
    }

    fn begin(&self, progress: &Dict<'_>) -> PyResult<bool> {
        progress.set_item("bytes", 0)?;
        progress.set_item("total", self.total)?;
        Ok(self.submit)
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<List<'py>>> {
        self.batches.__next__(py)
    }

    #[staticmethod]
    pub(super) fn chunks<'py>(reads: &List<'py>, data: &Dict<'py>) -> PyResult<(Obj<'py>, usize)> {
        let chunks = data.call_method1("get", ("chunks",))?;
        let size = mirror_chunk_bytes(reads, &chunks)?;
        Ok((chunks, size))
    }

    pub(super) fn application<'py>(
        &self,
        comparison: &Obj<'py>,
        latest: &Obj<'py>,
        parse: &Obj<'py>,
        portable: &Obj<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let py = comparison.py();
        let fresh = portable.call1((
            parse.call1((latest,))?,
            comparison.getattr("platform")?,
            comparison.getattr("source_platform")?,
        ))?;
        if fresh.ne(comparison.getattr("entries")?)? {
            return Ok(None);
        }
        let expected = mirror_digest(&comparison.getattr("current")?)?;
        let options = obj!(py, "expected"=>expected,"updates"=>self.updates.bind(py),"remove"=>self.remove.bind(py));
        for key in ["to", "exclude"] {
            options.call_method1("update", (comparison.getattr(key)?,))?;
        }
        if !comparison.getattr("revisions")?.is_none() {
            options.set_item("revisions", true)?;
        }
        Ok(Some(options))
    }

    fn states<'py>(
        &self,
        comparison: &Obj<'py>,
        reported: &Obj<'py>,
    ) -> PyResult<(Dict<'py>, Dict<'py>, Dict<'py>)> {
        let py = comparison.py();
        mirror_states(
            comparison,
            self.updates.bind(py),
            self.remove.bind(py),
            reported,
        )
    }
}

#[pyfunction]
pub(super) fn mirror_pair_requests<'py>(
    mine: &Obj<'py>,
    other: &Obj<'py>,
    location: &Obj<'py>,
    links: &Dict<'py>,
    automatic: bool,
    groups: &Obj<'py>,
    helpers: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Tuple<'py>> {
    let py = mine.py();
    let (exclude_for, reasons, revision_flag) = helpers;
    let aid = mine.get_item("agent")?;
    let source = mine.get_item("id")?;
    let destination = other.get_item("agent")?;
    let cid = other.get_item("id")?;
    let to = obj!(py,"root"=>other.get_item("root")?,"name"=>location.get_item("name")?);
    let exclude = exclude_for.call1((mine.get_item("grp")?, (&aid, &destination)))?;
    let pair = groups.call_method1("pair", (&source, &cid))?;
    let peer = links.call_method1("get", (&destination,))?;
    let collect = peer.is_truthy()?
        && peer
            .getattr("hello")?
            .call_method1("get", (revision_flag,))?
            .is(PyBool::new(py, true));
    let known = if collect {
        groups.call_method1("file_revisions", (cid,))?
    } else {
        PyDict::new(py).into_any()
    };
    // При автоматической отправке прошлая версия не отличает отстающую копию от намеренного отката.
    let held = if automatic {
        None
    } else {
        Some(groups.call_method1("held_blobs", (source,))?)
    };
    let scan = obj!(py,"project"=>mine.get_item("project")?);
    let target = to.copy()?;
    for (fields, agent) in [(&scan, aid), (&target, destination)] {
        fields.call_method1("update", (&exclude,))?;
        fields.call_method1("update", (reasons.call1((agent,))?,))?;
    }
    if collect {
        target.set_item("revisions", true)?;
    }
    (to, exclude, pair, (collect, known, held), scan, target).into_pyobject(py)
}

#[pyfunction]
pub(super) fn mirror_record_sync<'py>(
    db: &Obj<'py>,
    ids: (i64, i64),
    prepared: (Option<Tuple<'py>>, Tuple<'py>),
    settings: (Obj<'py>, bool, Obj<'py>),
    addresses: &Obj<'py>,
    check: &Obj<'py>,
    groups: &Obj<'py>,
) -> PyResult<Option<bool>> {
    let (x, y) = ids;
    let (synced, first, revisions) = settings;
    for row in addresses.try_iter()? {
        check.call1((row?,))?;
    }
    let (snapshot, blobs) = match prepared {
        (Some(snap), blobs) => (snap, blobs),
        (None, states) => {
            // После повторных конфликтов последняя попытка идёт целиком внутри текущей транзакции.
            let snap = groups
                .call_method1("snapshot", ids)?
                .cast_into::<PyTuple>()?;
            let blobs = groups
                .call_method1("compute", (&snap, states.get_item(0)?, states.get_item(1)?))?
                .cast_into::<PyTuple>()?;
            (snap, blobs)
        }
    };
    let saved = mirror_commit_pair(db, x, y, &snapshot, blobs.extract()?, &synced, first)?;
    if saved == Some(true) {
        groups.call_method1("save_file_revisions", (y, revisions))?;
    }
    Ok(saved)
}

#[pyfunction]
pub(super) fn mirror_begin_manual<'py>(
    mine: &Obj<'py>,
    other: &Obj<'py>,
    transfers: &Dict<'py>,
    results: &Dict<'py>,
    limits: (usize, usize),
) -> PyResult<Option<Dict<'py>>> {
    if transfers.contains(other.get_item("agent")?)? || transfers.len() >= limits.0 {
        return Ok(None);
    }
    mirror_started(
        results,
        mine.get_item("id")?.extract()?,
        other.get_item("id")?.extract()?,
        limits.1,
        &PyDict::new(mine.py()),
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn mirror_resolution<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    update: &Dict<'py>,
    place: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let id = row.get_item("id")?.extract::<i64>()?;
    let current = mirror_get_copy(db, id, false)?;
    if current.is_none() {
        return Ok(None);
    }
    if !mirror_same_address(row, &current)? {
        return Err(PyValueError::new_err("changed"));
    }
    place.call((id,), Some(update)).map(Some)
}

#[pyfunction]
pub(super) fn mirror_discovery_query<'py>(
    row: &Obj<'py>,
    metadata: bool,
    where_: &Obj<'py>,
) -> PyResult<(&'static str, Dict<'py>)> {
    let py = row.py();
    let root = row.get_item("root")?;
    if root.is_none() {
        return Ok((
            "mirror_identity",
            obj!(py,"project"=>row.get_item("project")?),
        ));
    }
    let fields = obj!(py,"root"=>root,"name"=>where_.call1((row,))?.get_item("name")?);
    if metadata {
        fields.set_item("metadata_only", true)?;
    }
    Ok(("mirror_destination", fields))
}

#[pyfunction]
pub(super) fn mirror_address<'py>(
    row: &Obj<'py>,
    decrypt: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if row.get_item("root")?.is_none() {
        return Ok(None);
    }
    let data = json_decode(&decrypt.call1((row.get_item("location")?,))?)?;
    Ok(Some(
        obj!(row.py(),"name"=>data.call_method1("get",("name",))?,"folder"=>data.call_method1("get",("folder",))?),
    ))
}

#[pyfunction]
pub(super) fn mirror_display_address<'py>(
    row: &Obj<'py>,
    location: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let status = match location.call1((row,)) {
        Ok(value) if !value.is_none() => return Ok(value),
        Ok(_) => "unknown",
        Err(error) if error.is_instance(row.py(), invalid) => "reenter",
        Err(error) => return Err(error),
    };
    let py = row.py();
    let out = obj!(py,"name"=>py.None(),"folder"=>py.None());
    out.set_item(status, true)?;
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn mirror_preview_destinations<'py>(
    items: &List<'py>,
    read: &Obj<'py>,
) -> PyResult<List<'py>> {
    let visited = PySet::empty(items.py())?;
    let result = PyList::empty(items.py());
    for row in items {
        let dest = row.get_item("destination")?;
        if !visited.contains(&dest)? {
            visited.add(&dest)?;
            result.append(read.call1((dest,))?)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn mirror_destination_valid<'py>(
    target: &Dict<'py>,
    project: &Obj<'py>,
    expected: &Obj<'py>,
    metadata: bool,
) -> PyResult<Obj<'py>> {
    let folder = target.call_method1("get", ("folder",))?;
    if target.call_method1("get", ("pid",))?.ne(project)? || folder.ne(expected)? {
        return Err(PyValueError::new_err("changed"));
    }
    let exists = if metadata {
        target
            .call_method1("get", ("exists",))?
            .is(PyBool::new(target.py(), true))
    } else {
        !target.call_method1("get", ("entries",))?.is_none()
    };
    if !exists {
        return Err(PyValueError::new_err("missing"));
    }
    Ok(folder)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<MirrorTransfer>()?;
    m.add_function(wrap_pyfunction!(mirror_pair_requests, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_record_sync, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_begin_manual, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_resolution, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_discovery_query, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_address, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_display_address, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_preview_destinations, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_destination_valid, m)?)?;
    Ok(())
}
