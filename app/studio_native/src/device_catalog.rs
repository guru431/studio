//! Привязка, карточки компьютеров и Android, каталоги моделей и фильтр истории.
use crate::schema::at;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(enrollment_fields, m)?)?;
    m.add_function(wrap_pyfunction!(device_details, m)?)?;
    m.add_function(wrap_pyfunction!(refresh_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(device_event_filter, m)?)?;
    Ok(())
}

pub(super) fn hex_id(value: &Value<'_>, size: usize) -> bool {
    value
        .extract::<&str>()
        .is_ok_and(|s| s.len() == size && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')))
}

#[pyfunction]
pub(super) fn enrollment_fields<'py>(
    data: &Value<'py>,
    maximum: usize,
    rotate: bool,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = data.py();
    let invalid = || PyValueError::new_err(("invalid", "неверные данные запроса"));
    let data = data.cast::<PyDict>().map_err(|_| invalid())?;
    let field = |key: &str| data.call_method1("get", (key, ""));
    let login = field("login")?;
    let password = field("password")?;
    let name = field("name")?;
    if ![&login, &password, &name]
        .iter()
        .all(|v| v.is_instance_of::<PyString>())
    {
        return Err(invalid());
    }
    let login = login.call_method0("strip")?.call_method0("lower")?;
    let name = name.call_method0("strip")?;
    let code = field("code")?;
    if !code.is_instance_of::<PyString>() || code.len()? > 32 {
        return Err(PyValueError::new_err(("invalid", "неверный код входа")));
    }
    let bad_name =
        || PyValueError::new_err(("name", "имя компьютера — от 1 до 64 знаков без управляющих"));
    if !(1..=maximum).contains(&name.len()?) {
        return Err(bad_name());
    }
    // Версия таблиц Unicode должна совпадать с Python, включая ещё неназначенные символы.
    let category = py.import("unicodedata")?.getattr("category")?;
    for c in name.try_iter()? {
        if category.call1((c?,))?.extract::<&str>()?.starts_with('C') {
            return Err(bad_name());
        }
    }
    let next = data.call_method1("get", ("rotate_to",))?;
    if rotate && !hex_id(&next, 64) {
        return Err(PyValueError::new_err((
            "invalid",
            "неверный отпечаток ключа",
        )));
    }
    PyTuple::new(py, [login, password, name, code, next])
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn device_details<'py>(
    card: &Dict<'py>,
    hello: &Dict<'py>,
    owned: bool,
    android: bool,
    studio: &Value<'py>,
    allowed: bool,
    warning: &Value<'py>,
    verified: &Value<'py>,
    apk: &Value<'py>,
) -> PyResult<Dict<'py>> {
    if allowed
        && studio.is_truthy()?
        && at(hello, &["studio"]).is_some_and(|s| s.is(PyBool::new(card.py(), true)))
    {
        card.set_item("studio", studio)?;
    }
    if android {
        card.set_item("latest_version", at(apk, &["version"]))?;
        card.set_item("studio_runtime", "android")?;
        for key in ["desktop_touch", "android_system", "android_projects"] {
            card.set_item(key, hello.call_method1("get", (key, false))?)?;
        }
    } else if owned && studio.is_truthy()? && hello.contains("studio_install")? {
        card.set_item("studio_install", hello.get_item("studio_install")?)?;
        if warning.is_truthy()? {
            card.set_item("studio_warning", warning)?;
        } else if verified.is_truthy()? {
            card.set_item("studio_verified", verified)?;
        }
    }
    if !owned {
        card.set_item("shared", true)?;
        card.set_item("projects_root", "")?;
        for key in [
            "has_pin",
            "agent_update",
            "agent_update_cancel",
            "computer_info",
            "software_versions",
            "self_check",
            "agent_log",
            "desktop",
            "terminal",
            "subscription_usage",
            "usage_reset",
            "claude_usage_reset",
            "opencode_usage",
            "deepseek_usage",
            "worktrees",
            "project_create",
            "chat_manage",
        ] {
            card.set_item(key, false)?;
        }
        if card.contains("antigravity_usage")? {
            card.del_item("antigravity_usage")?;
        }
        // Каталог принадлежит активному каналу и остаётся полным для владельца.
        if let Some(deepseek) = at(card, &["deepseek"]).and_then(|v| v.cast_into::<PyDict>().ok()) {
            let public = deepseek.copy()?;
            if public.contains("settings")? {
                public.del_item("settings")?;
            }
            card.set_item("deepseek", public)?;
        }
    }
    Ok(card.clone())
}

#[pyfunction]
pub(super) fn refresh_catalog(
    hello: &Dict<'_>,
    engine: &str,
    data: &Dict<'_>,
    parse: &Value<'_>,
) -> PyResult<()> {
    let mut next = None;
    if !(engine == "antigravity" && data.get_item(engine)?.is_some_and(|v| v.is_none())) {
        let frame = hello.copy()?;
        frame.set_item("t", "hello")?;
        frame.set_item("v", 1)?;
        if engine == "claude" {
            let found = data
                .get_item(engine)?
                .and_then(|v| v.cast_into::<PyDict>().ok());
            let parsed = if let Some(found) = found {
                for key in ["models", "efforts"] {
                    frame.set_item(key, found.get_item(key)?)?;
                }
                parse.call1((frame,))?
            } else {
                parse.call1((data.py().None(),))?
            };
            let models = parsed.get_item("models")?;
            let efforts = parsed.get_item("efforts")?;
            if models.is_truthy()? && parsed.contains("claude_installed")? {
                hello.set_item("claude_installed", true)?;
            }
            hello.set_item("models", models)?;
            hello.set_item("efforts", efforts)?;
            return Ok(());
        }
        frame.set_item(engine, data.get_item(engine)?)?;
        next = parse.call1((frame,))?.cast::<PyDict>()?.get_item(engine)?;
    }
    if let Some(value) = next.filter(|v| !v.is_none()) {
        hello.set_item(engine, value)?;
    } else if hello.contains(engine)? {
        hello.del_item(engine)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn device_event_filter<'py>(
    before: &Value<'py>,
    kinds: &Value<'py>,
    maximum: usize,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    let py = kinds.py();
    let mut clause = String::new();
    let mut args = Vec::new();
    if !before.is_none() {
        clause.push_str(" AND id < ?");
        args.push(before.clone());
    }
    if !kinds.is_none() {
        let bad = || PyValueError::new_err("kinds");
        clause.push_str(" AND kind IN (");
        for (i, key) in kinds
            .extract::<&str>()
            .map_err(|_| bad())?
            .split(',')
            .enumerate()
        {
            if i >= maximum
                || !(1..=32).contains(&key.len())
                || !key.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
            {
                return Err(bad());
            }
            clause.push_str(if i == 0 { "?" } else { ",?" });
            args.push(PyString::new(py, key).into_any());
        }
        clause.push(')');
    }
    Ok((clause, PyTuple::new(py, args)?))
}
