//! Выбор актуальной установки и представление инвентаря для Studio.
//! Имена менеджеров, префиксы и пути нужны только на компьютере владельца.
use super::{Row, Value, get};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use sha2::{Digest, Sha256};

#[pyfunction]
fn software_installation(item: &Row<'_>) -> PyResult<String> {
    let py = item.py();
    let mut anchor = get(item, "_anchor")?;
    if !anchor.is_truthy()? {
        anchor = get(item, "_prefix")?;
    }
    if !anchor.is_truthy()? {
        anchor = get(item, "_path")?;
    }
    let path = py
        .import("os")?
        .getattr("path")?
        .call_method1("normcase", (anchor.str()?,))?;
    let fields = [
        get(item, "id")?,
        get(item, "source")?,
        get(item, "_package")?,
        path,
    ];
    let mut digest = Sha256::new();
    for (index, field) in fields.into_iter().enumerate() {
        if index > 0 {
            digest.update(b":");
        }
        let encoded = field
            .str()?
            .call_method1("encode", ("utf-8", "surrogatepass"))?;
        digest.update(encoded.cast::<PyBytes>()?.as_bytes());
    }
    Ok(format!("{:x}", digest.finalize())[..24].to_owned())
}

fn public<'py>(item: &Row<'py>, local: bool) -> PyResult<Row<'py>> {
    let data = PyDict::new(item.py());
    for (key, value) in item {
        if !key.call_method1("startswith", ("_",))?.is_truthy()? {
            data.set_item(key, value)?;
        }
    }
    if local {
        let path = get(item, "_path")?;
        if path.is_truthy()? {
            data.set_item("path", path.str()?)?;
        }
    }
    Ok(data)
}

#[pyfunction]
fn software_snapshot<'py>(state: &Value<'py>, local: bool) -> PyResult<Row<'py>> {
    let py = state.py();
    let items = PyList::empty(py);
    for (_, item) in state.getattr("items")?.cast::<PyDict>()? {
        let visible = public(item.cast::<PyDict>()?, local)?;
        if let Ok(variants) = get(&item, "_installations")?.cast::<PyDict>()
            && !variants.is_empty()
        {
            let installations = PyList::empty(py);
            for (key, variant) in variants {
                let data = public(variant.cast::<PyDict>()?, local)?;
                data.set_item("installation", key)?;
                installations.append(data)?;
            }
            visible.set_item("installations", installations)?;
        }
        items.append(visible)?;
    }
    let update = row!(py,"tool" => state.getattr("tool")?, "state" => state.getattr("state")?);
    let id = state.getattr("installation")?;
    if id.is_truthy()? {
        update.set_item("installation", id)?;
    }
    let details = state.getattr("details")?;
    if details.is_truthy()? {
        update.set_item("details", details.call_method0("copy")?)?;
    }
    let results = state.getattr("results")?;
    if !results.is_none() {
        update.set_item("results", results.call_method0("copy")?)?;
    }
    Ok(row!(py,"items" => items,"update" => update))
}

#[pyfunction]
fn software_candidates<'py>(
    items: &Row<'py>,
    tools: &Row<'py>,
    tool: &str,
    installation: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = items.py();
    let candidates = PyList::empty(py);
    let names = if tool == "all" {
        tools.keys()
    } else {
        PyList::new(py, [tool])?
    };
    for name in names {
        let Some(item) = items.get_item(&name)? else {
            continue;
        };
        let variants = get(&item, "_installations")?;
        let select = |key: &Value<'py>, candidate: &Value<'py>| -> PyResult<()> {
            if get(candidate, "can_update")?.is_truthy()? {
                let package = candidate
                    .call_method1("get", ("_package", tools.call_method1("get", (&name,))?))?;
                candidates.append((
                    &name,
                    candidate.get_item("latest")?,
                    candidate.get_item("source")?,
                    package,
                    key,
                ))?;
            }
            Ok(())
        };
        if tool == "all" && variants.is_truthy()? {
            for (key, variant) in variants.cast::<PyDict>()? {
                select(&key, &variant)?;
            }
        } else if installation.is_truthy()? {
            if let Ok(variants) = variants.cast::<PyDict>()
                && let Some(candidate) = variants.get_item(installation)?
            {
                select(installation, &candidate)?;
            }
        } else {
            let key = if variants.is_truthy()? {
                PyString::new(py, &software_installation(item.cast::<PyDict>()?)?).into_any()
            } else {
                py.None().into_bound(py)
            };
            select(&key, &item)?;
        }
    }
    Ok(candidates)
}

#[pyfunction]
fn software_needs_release(item: &Row<'_>) -> PyResult<bool> {
    let source = get(item, "source")?;
    let reason = get(item, "reason")?;
    let managed = source.eq("winget")? || source.eq("store")?;
    if !managed
        && !reason.eq("not_installed")?
        && !reason.eq("manual")?
        && !reason.eq("unusable")?
    {
        return Ok(true);
    }
    let can_update = managed
        && get(item, "_manager")?.is_truthy()?
        && get(item, "version")?.is_truthy()?
        && (reason.is_none() || reason.eq("unusable")?);
    item.set_item("latest", item.py().None())?;
    item.set_item("update_available", false)?;
    item.set_item("can_update", can_update)?;
    Ok(false)
}

#[pyfunction]
fn software_preflight(
    item: &Row<'_>,
    source: &Value<'_>,
    package: &Value<'_>,
    fallback: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    let reason = get(item, "reason")?;
    let store_unusable = source.eq("store")? && reason.eq("unusable")?;
    if get(item, "installed")?.is_truthy()?
        && (!reason.is_truthy()? || store_unusable)
        && get(item, "source")?.eq(source)?
        && item
            .call_method1("get", ("_package", fallback))?
            .eq(package)?
        && !get(item, "version")?.is_none()
    {
        return Ok(None);
    }
    Ok(Some(if reason.eq("license")? {
        "license"
    } else if reason.eq("manager")? {
        "manager"
    } else {
        "installation"
    }))
}

// Дубли путей одного пакета представляют одну установку. Для Codex пригодный
// вариант заменяет неработающий alias, расширение OpenCode не подменяет CLI.
#[pyfunction]
fn software_catalog<'py>(
    variants: &Value<'py>,
    missing: Row<'py>,
    extensions: &Value<'py>,
) -> PyResult<Row<'py>> {
    let py = variants.py();
    let rows = PyDict::new(py);
    let mut selected = None;
    for candidate in variants.try_iter()? {
        let candidate = candidate?;
        let (item, preferred, usable): (Row<'py>, bool, bool) = candidate.extract()?;
        let key = software_installation(&item)?;
        let previous = rows.get_item(&key)?;
        let extension = extensions.contains(get(&item, "_package")?)?;
        let replace = match previous {
            None => true,
            Some(previous) => extension || usable && get(&previous, "reason")?.eq("unusable")?,
        };
        if replace {
            if !usable && !get(&item, "reason")?.is_truthy()? {
                item.set_item("reason", "unusable")?;
            }
            rows.set_item(&key, item)?;
        }
        if selected.is_none() && preferred && usable {
            selected = Some(key);
        }
    }
    let variants = PyDict::new(py);
    let mut primary = None;
    for (key, item) in rows {
        let used = key.eq(&selected)?;
        let item = item.cast::<PyDict>()?;
        if used || primary.is_none() && !extensions.contains(get(item, "_package")?)? {
            primary = Some(item.copy()?);
        }
        let variant = item.copy()?;
        variant.set_item("used", used)?;
        variants.set_item(key, variant)?;
    }
    let result = primary.unwrap_or(missing);
    result.set_item("_installations", variants)?;
    Ok(result)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(software_catalog, module)?)?;
    module.add_function(wrap_pyfunction!(software_installation, module)?)?;
    module.add_function(wrap_pyfunction!(software_snapshot, module)?)?;
    module.add_function(wrap_pyfunction!(software_candidates, module)?)?;
    module.add_function(wrap_pyfunction!(software_needs_release, module)?)?;
    module.add_function(wrap_pyfunction!(software_preflight, module)?)
}
