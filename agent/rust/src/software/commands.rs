//! Команда формируется только из локального инвентаря и проверенного номера
//! выпуска. Интерпретатор команд не используется, по сети пути не принимаются.
use super::{Row, Value, get, versions};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Command<'py> = (Bound<'py, PyList>, Row<'py>);

fn manager() -> PyErr {
    PyValueError::new_err("manager")
}

#[pyfunction]
fn software_extension<'py>(tool: &Value<'py>, package: &Value<'py>) -> PyResult<Value<'py>> {
    let conf = crate::values::agent_module(tool.py(), "software")?;
    if tool.eq("opencode")? && conf.getattr("OPENCODE_EXTENSIONS")?.contains(package)? {
        return Ok(package.clone());
    }
    conf.getattr("EXTENSIONS")?
        .cast::<PyDict>()?
        .get_item(tool)?
        .ok_or_else(|| PyValueError::new_err("extension"))
}

#[pyfunction]
fn software_command<'py>(item: &Row<'py>, target: &Value<'py>) -> PyResult<Command<'py>> {
    let py = item.py();
    let conf = crate::values::agent_module(py, "software")?;
    let tool = item
        .get_item("id")?
        .ok_or_else(manager)?
        .extract::<String>()?;
    let source = item
        .get_item("source")?
        .ok_or_else(manager)?
        .extract::<String>()?;
    let argv = PyList::empty(py);
    let env = PyDict::new(py);
    let extend = |args: &[&str]| -> PyResult<()> {
        for arg in args {
            argv.append(*arg)?;
        }
        Ok(())
    };
    if matches!(source.as_str(), "winget" | "store")
        && let Some(product) = conf.getattr("WINGET")?.cast::<PyDict>()?.get_item(&tool)?
    {
        let exe = conf.call_method0("_winget")?;
        if exe.is_truthy()? && get(item, "_manager")?.eq(&exe)? {
            argv.append(exe.str()?)?;
            extend(&["upgrade", "--id"])?;
            argv.append(product.get_item(0)?)?;
            extend(&["--exact", "--source"])?;
            argv.append(product.get_item(1)?)?;
            let scope = get(item, "_scope")?;
            if conf.getattr("EDITORS")?.contains(&tool)?
                && (scope.eq("user")? || scope.eq("machine")?)
            {
                argv.append("--scope")?;
                argv.append(scope)?;
            }
            extend(&["--disable-interactivity", "--silent"])?;
            return Ok((argv, env));
        }
    }

    let pattern = if tool == "deepseek" {
        &versions::INSTALLED
    } else {
        &versions::RELEASE
    };
    let version = target
        .extract::<String>()
        .ok()
        .filter(|value| pattern.is_match(value));
    if !conf.getattr("PROGRAMS")?.contains(&tool)? || version.is_none() {
        return Err(PyValueError::new_err("target"));
    }
    let package = get(item, "_package")?;
    match source.as_str() {
        "homebrew" => {
            let brew = get(item, "_brew")?;
            let path = conf.getattr("Path")?;
            let packages = conf
                .getattr("HOMEBREW")?
                .cast::<PyDict>()?
                .get_item(&tool)?
                .ok_or_else(manager)?;
            if !packages.contains(&package)?
                || !(brew.eq(path.call1(("/opt/homebrew/bin/brew",))?)?
                    || brew.eq(path.call1(("/usr/local/bin/brew",))?)?)
            {
                return Err(manager());
            }
            env.set_item("HOMEBREW_NO_INSTALL_CLEANUP", "1")?;
            argv.append(brew.str()?)?;
            extend(&["upgrade", "--cask"])?;
            argv.append(package)?;
        }
        "native"
            if matches!(tool.as_str(), "claude" | "codex" | "pi")
                && get(item, "reason")?.is_none() =>
        {
            if !get(item, "_self_update")?.is_truthy()? {
                return Err(manager());
            }
            if tool == "pi" {
                for part in get(item, "_launch")?.try_iter()? {
                    argv.append(part?.str()?)?;
                }
                extend(&["update", "--self", "--no-approve"])?;
            } else {
                argv.append(item.get_item("_path")?.ok_or_else(manager)?.str()?)?;
                argv.append("update")?;
            }
        }
        "native" if tool == "opencode" => {
            argv.append(item.get_item("_path")?.ok_or_else(manager)?.str()?)?;
            argv.append("upgrade")?;
            argv.append(target)?;
        }
        "vscode" | "vscode_insiders" => {
            let editor = if source == "vscode" {
                conf.call_method0("_vscode")?
            } else {
                conf.call_method1("_vscode", (true,))?
            };
            if !editor.is_truthy()? {
                return Err(manager());
            }
            env.set_item("ELECTRON_RUN_AS_NODE", "1")?;
            argv.call_method1("extend", (editor,))?;
            let anchor = get(item, "_anchor")?;
            if anchor.is_truthy()? {
                argv.append("--extensions-dir")?;
                argv.append(anchor.str()?)?;
            }
            argv.append("--install-extension")?;
            let extension = software_extension(PyString::new(py, &tool).as_any(), &package)?;
            argv.append(extension.add("@")?.add(target)?)?;
            argv.append("--force")?;
        }
        "npm" => {
            let prefix = get(item, "_prefix")?;
            if prefix.is_none() {
                return Err(manager());
            }
            let launcher = conf.call_method0("_npm")?;
            if !launcher.is_truthy()? {
                return Err(manager());
            }
            let package = if item.contains("_package")? {
                package
            } else {
                conf.getattr("TOOLS")?.get_item(&tool)?
            };
            if !conf
                .getattr("PACKAGES")?
                .get_item(&tool)?
                .contains(&package)?
            {
                return Err(PyValueError::new_err("package"));
            }
            argv.call_method1("extend", (launcher,))?;
            extend(&["install", "--global", "--prefix"])?;
            argv.append(prefix.str()?)?;
            argv.append(package.add("@")?.add(target)?)?;
            argv.append(PyString::new(py, "--registry=").add(conf.getattr("NPM")?)?)?;
            extend(&["--no-audit", "--no-fund"])?;
            if tool == "pi" {
                argv.append("--ignore-scripts")?;
            }
        }
        "python"
            if tool == "deepseek" && conf.getattr("PYTHON_PACKAGES")?.contains(&package)? =>
        {
            let python = get(item, "_manager")?;
            if !python.is_truthy()? || !python.call_method0("is_file")?.is_truthy()? {
                return Err(manager());
            }
            let folder = python.getattr("parent")?.getattr("parent")?;
            if !folder
                .call_method1("joinpath", ("pyvenv.cfg",))?
                .call_method0("is_file")?
                .is_truthy()?
            {
                return Err(manager());
            }
            argv.append(python.str()?)?;
            extend(&[
                "-m",
                "pip",
                "--isolated",
                "install",
                "--upgrade",
                "--index-url",
            ])?;
            let host = conf.getattr("limits")?.getattr("HOSTS")?.get_item("pypi")?;
            argv.append(format!("https://{host}/simple"))?;
            argv.append(package.add("==")?.add(target)?)?;
        }
        _ => return Err(manager()),
    }
    Ok((argv, env))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(software_extension, module)?)?;
    module.add_function(wrap_pyfunction!(software_command, module)?)
}
