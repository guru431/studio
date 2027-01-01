//! Изоляция проверки резервной копии и ротации зашифрованных полей.
use crate::agent_json::{json_decode, json_encode};
use crate::backup_checks::{backup_space, issue};
use crate::backup_report::backup_report;
use crate::backup_store::{backup_check_files, backup_prepare, backup_rotate_fields, check_fields};
use crate::maintenance::backup_complete;
use crate::service_records::{service_init_setting, service_put_setting, service_setting};
use crate::snapshot_files::remove_verification;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyOSError, PyTypeError, PyUnicodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Files<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn bytes<'py>(value: &Obj<'py>, encoding: &str) -> PyResult<Obj<'py>> {
    if value.is_instance_of::<PyString>() {
        value.call_method1("encode", (encoding,))
    } else {
        Ok(value.clone())
    }
}

#[pyfunction]
pub(super) fn verify_database<'py>(
    db: &Obj<'py>,
    cfg: &Obj<'py>,
    report: &Dict<'py>,
    schema: (i64, Obj<'py>),
    fields: &Obj<'py>,
    crypto: Pair<'py>,
    media: Option<(Obj<'py>, f64)>,
) -> PyResult<()> {
    let (version, migrate) = schema;
    if !backup_prepare(db, report, version, &migrate)? {
        return Ok(());
    }
    let py = db.py();
    let (fernet, invalid) = crypto;
    let key = fernet.call1((cfg.getattr("data_key")?,))?;
    check_fields(db, report, fields, |blob| {
        let result = bytes(&blob, "utf-8").and_then(|b| key.call_method1("decrypt", (b,)));
        match result {
            Ok(data) => Ok(std::str::from_utf8(data.extract()?).is_ok()),
            Err(e)
                if e.is_instance(py, &invalid)
                    || e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyUnicodeError>(py) =>
            {
                Ok(false)
            }
            Err(e) => Err(e),
        }
    })?;
    if let Some((now, budget)) = media {
        backup_check_files(db, report, &cfg.getattr("media_dir")?, &now, budget)?;
    }
    Ok(())
}

#[pyclass]
struct RotationCipher {
    before: Py<PyAny>,
    after: Py<PyAny>,
}

#[pymethods]
impl RotationCipher {
    #[new]
    fn new(before: Py<PyAny>, after: Py<PyAny>) -> Self {
        Self { before, after }
    }

    fn __call__<'py>(&self, blob: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = blob.py();
        let data = self
            .before
            .bind(py)
            .call_method1("decrypt", (bytes(blob, "ascii")?,))?;
        data.call_method1("decode", ("utf-8",))?;
        let changed = self.after.bind(py).call_method1("encrypt", (data,))?;
        if blob.is_instance_of::<PyString>() {
            changed.call_method1("decode", ("ascii",))
        } else {
            Ok(changed)
        }
    }
}

#[pyfunction]
pub(super) fn rotate_database<'py>(
    db: &Obj<'py>,
    version: i64,
    updates: &Obj<'py>,
    sources: &Obj<'py>,
    seed: Pair<'py>,
    after: &Obj<'py>,
    cleaner: &Obj<'py>,
) -> PyResult<()> {
    let (seed_key, old_key) = seed;
    backup_rotate_fields(
        db,
        version,
        sources.getattr("STAMP_ALIAS_PREFIX")?.extract()?,
        updates,
        &sources.getattr("cipher_stamp")?,
    )?;
    service_init_setting(
        db,
        &seed_key,
        &after.call_method1("encrypt", (bytes(&old_key, "ascii")?,))?,
    )?;
    let row = service_setting(db, &cleaner.getattr("SETTINGS_KEY")?)?;
    if !row.is_none() {
        let blob = bytes(&row.get_item(0)?, "ascii")?;
        let settings = json_decode(&after.call_method1("decrypt", (&blob,))?)?;
        if !settings.is_instance_of::<PyDict>() {
            return Err(PyValueError::new_err("invalid Cleaner settings"));
        }
        let options = obj!(db.py(),"forced"=>settings.call_method1("get",("forced",false))?,"web"=>settings.call_method1("get",("web",false))?);
        let policy = cleaner.call_method1("_policy_value", (blob, options))?;
        service_put_setting(db, &cleaner.getattr("POLICY_KEY")?, &policy)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn check_snapshot<'py>(
    cfg: &Obj<'py>,
    path: &Obj<'py>,
    names: Vec<String>,
    reserve: u64,
    clock: &Obj<'py>,
    files: Files<'py>,
    check: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = cfg.py();
    let start = clock.call0()?;
    let elapsed = || clock.call0()?.sub(&start);
    let out = backup_report(py, names, true)?;
    let (folder, newest, usage, token) = files;
    let explicit = path.is_truthy()?;
    let source = (|| -> PyResult<_> {
        let file = if explicit {
            py.import("pathlib")?.call_method1("Path", (path,))?
        } else {
            newest.call1((folder.call1((cfg,))?,))?
        };
        if file.is_none() || !file.call_method0("is_file")?.is_truthy()? {
            return Ok(None);
        }
        let info = file.call_method0("stat")?;
        Ok(Some((file, info)))
    })();
    let (file, info) = match source {
        Ok(Some(pair)) => pair,
        Err(e) if !e.is_instance_of::<PyOSError>(py) => return Err(e),
        _ => {
            issue(
                &out,
                if explicit {
                    "копии базы нет"
                } else {
                    "копий базы нет (или шара недоступна)"
                },
            )?;
            return Ok(out);
        }
    };
    let size = info.getattr("st_size")?.extract::<u64>()?;
    out.set_item("backup", file.getattr("name")?)?;
    out.set_item("at", info.getattr("st_mtime")?)?;
    out.set_item("size", size)?;
    let directory = cfg.getattr("tmp_dir")?;
    directory.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"parents"=>true,"exist_ok"=>true)),
    )?;
    let free = usage.call1((&directory,))?.getattr("free")?.extract()?;
    if !backup_space(&out, size, free, reserve)? {
        out.set_item("took", elapsed()?.call_method1("__round__", (1,))?)?;
        return Ok(out);
    }
    let tmp = directory.call_method1("joinpath", (format!("verify-{}.db", token.call1((8,))?),))?;
    let sqlite = py.import("sqlite3")?;
    let run = (|| -> PyResult<()> {
        py.import("shutil")?
            .call_method1("copyfile", (file, &tmp))?;
        let conn = sqlite.call_method(
            "connect",
            (&tmp,),
            Some(&obj!(py,"isolation_level"=>py.None())),
        )?;
        let checked = check.call1((&conn, cfg, &out));
        conn.call_method0("close")?;
        checked?;
        Ok(())
    })();
    remove_verification(py, tmp.extract()?)?;
    if let Err(e) = run {
        if !e.is_instance_of::<PyOSError>(py) && !e.is_instance(py, &sqlite.getattr("Error")?) {
            return Err(e);
        }
        issue(
            &out,
            &format!("копию не удалось прочитать ({})", e.get_type(py).name()?),
        )?;
    }
    backup_complete(&out, &elapsed()?)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn snapshot_record<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    result: &Obj<'py>,
) -> PyResult<()> {
    service_put_setting(
        db,
        key,
        &json_encode(result, true, true, false, None, None)?,
    )
}

#[pyfunction]
fn snapshot_result<'py>(db: &Obj<'py>, key: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let row = service_setting(db, key)?;
    if row.is_none() {
        return Ok(None);
    }
    json_decode(&row.get_item(0)?).map(Some)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<RotationCipher>()?;
    m.add_function(wrap_pyfunction!(verify_database, m)?)?;
    m.add_function(wrap_pyfunction!(rotate_database, m)?)?;
    m.add_function(wrap_pyfunction!(check_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_record, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_result, m)?)?;
    Ok(())
}
