//! Publication is the final step after the local SQLite integrity check and a durable write.
use crate::maintenance::backup_selection;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

fn checksum(mut file: File) -> io::Result<[u8; 32]> {
    let mut sha = Sha256::new();
    let mut buffer = vec![0u8; 256 << 10];
    loop {
        match file.read(&mut buffer) {
            Ok(0) => return Ok(sha.finalize().into()),
            Ok(n) => sha.update(&buffer[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
}

fn sync_snapshot(path: &Path) -> io::Result<File> {
    let file = OpenOptions::new().read(true).write(true).open(path)?;
    file.sync_all()?;
    Ok(file)
}

#[pyfunction]
pub(super) fn publish_snapshot<'py>(
    local: &Obj<'py>,
    target: &Obj<'py>,
    copy: &Obj<'py>,
    replace: &Obj<'py>,
) -> PyResult<()> {
    let py = local.py();
    let parent = target.getattr("parent")?;
    parent.call_method(
        "mkdir",
        (),
        Some(&obj!(py, "mode"=>0o700, "exist_ok"=>true)),
    )?;
    let chmod = |path: &Obj<'py>, mode: i32| -> PyResult<()> {
        match path.call_method1("chmod", (mode,)) {
            Err(e) if !e.is_instance_of::<PyOSError>(py) => Err(e),
            _ => Ok(()),
        }
    };
    chmod(&parent, 0o700)?;
    let staged =
        target.call_method1("with_name", (format!(".{}.part", target.getattr("name")?),))?;
    let publish = || -> PyResult<()> {
        copy.call1((local, &staged))?;
        chmod(&staged, 0o600)?;
        let source = local.extract::<PathBuf>()?;
        let temp = staged.extract::<PathBuf>()?;
        let same = py.detach(move || -> io::Result<bool> {
            let original = File::open(source)?;
            let published = sync_snapshot(&temp)?;
            Ok(checksum(original)? == checksum(published)?)
        })?;
        if !same {
            return Err(PyOSError::new_err(
                "backup differs from the verified local snapshot",
            ));
        }
        replace.call1((&staged, target))?;
        Ok(())
    };
    let result = publish();
    staged.call_method("unlink", (), Some(&obj!(py, "missing_ok"=>true)))?;
    result
}

#[pyfunction]
fn retire_snapshots<'py>(
    folder: &Obj<'py>,
    published: &Obj<'py>,
    migration: &Obj<'py>,
) -> PyResult<()> {
    let py = folder.py();
    let list = |path: &Obj<'py>| {
        py.import("builtins")?
            .getattr("list")?
            .call1((path.call_method0("iterdir")?,))
    };
    let files = list(folder)?;
    let snapshots = match list(&folder.call_method1("joinpath", ("migrations",))?) {
        Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => PyList::empty(py).into_any(),
        v => v?,
    };
    for stale in backup_selection(&files, &snapshots, published, migration)?.try_iter()? {
        stale?.call_method0("unlink")?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn publish_rotation(
    py: Python<'_>,
    original: PathBuf,
    candidate: PathBuf,
    backup: PathBuf,
    target: PathBuf,
) -> PyResult<()> {
    py.detach(move || -> io::Result<()> {
        for database in [&original, &candidate] {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(database, fs::Permissions::from_mode(0o600))?;
            }
            sync_snapshot(database)?;
        }
        // Never replace an existing destination, even if it appeared after validation.
        fs::hard_link(original, backup)?;
        fs::hard_link(candidate, target)
    })?;
    Ok(())
}

#[pyfunction]
pub(super) fn remove_verification(py: Python<'_>, tmp: PathBuf) -> PyResult<()> {
    py.detach(move || -> io::Result<()> {
        for suffix in ["", "-journal", "-wal", "-shm"] {
            let mut path = tmp.as_os_str().to_owned();
            path.push(suffix);
            if let Err(e) = fs::remove_file(path) {
                if e.kind() != io::ErrorKind::NotFound {
                    return Err(e);
                }
            }
        }
        Ok(())
    })?;
    Ok(())
}

#[pyfunction]
pub(super) fn rehearsal_records<'py>(
    db: &Obj<'py>,
    uid: i64,
    login: &str,
    password_hash: &Obj<'py>,
    now: &Obj<'py>,
    file_id: &str,
    file: PathBuf,
) -> PyResult<Bound<'py, PyBytes>> {
    db.run(
        "INSERT INTO users(id, login, name, pw_hash, created, email) VALUES (?, ?, ?, ?, ?, ?)",
        (
            uid,
            login,
            "Rehearsal",
            password_hash,
            now.call0()?,
            format!("{login}@example.com"),
        ),
    )?;
    let payload = b"Studio rehearsal\n";
    db.py().detach(move || fs::write(file, payload))?;
    db.run(
        "INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created) \
        VALUES (?, ?, 'rehearsal.txt', 'text/plain', ?, 0, 'rehearsal.txt', ?)",
        (file_id, uid, payload.len(), now.call0()?),
    )?;
    Ok(PyBytes::new(db.py(), payload))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn rehearsal_launch<'py>(
    environment: &Obj<'py>,
    key: &str,
    copy: &Obj<'py>,
    media_dir: &Obj<'py>,
    origin: &str,
    executable: &str,
    app: &Obj<'py>,
    sock: &Obj<'py>,
) -> PyResult<(Bound<'py, PyDict>, Bound<'py, PyList>)> {
    let py = environment.py();
    let env = PyDict::new(py);
    for pair in environment.call_method0("items")?.try_iter()? {
        let pair = pair?;
        let name = pair.get_item(0)?;
        if !name.call_method1("startswith", ("STUDIO_",))?.is_truthy()? {
            env.set_item(name, pair.get_item(1)?)?;
        }
    }
    env.set_item("STUDIO_DATA_KEY", key)?;
    env.set_item("STUDIO_DB", copy.str()?)?;
    env.set_item("STUDIO_MEDIA_DIR", media_dir.str()?)?;
    env.set_item("STUDIO_ORIGIN", origin)?;
    env.set_item("STUDIO_REHEARSAL_CHILD", "1")?;
    let args = PyList::new(py, [executable, "-m", "uvicorn", "main:app", "--app-dir"])?;
    args.append(app.str()?)?;
    args.append("--uds")?;
    args.append(sock.str()?)?;
    args.append("--no-access-log")?;
    Ok((env, args))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(publish_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(retire_snapshots, m)?)?;
    m.add_function(wrap_pyfunction!(publish_rotation, m)?)?;
    m.add_function(wrap_pyfunction!(remove_verification, m)?)?;
    m.add_function(wrap_pyfunction!(rehearsal_records, m)?)?;
    m.add_function(wrap_pyfunction!(rehearsal_launch, m)?)?;
    Ok(())
}
