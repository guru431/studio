//! Приоритет настольных пакетов, расширений, npm и отдельных установок.
use super::*;
use pyo3::types::PyTuple;
use regex::Regex;
use std::sync::LazyLock;

static EXTENSION: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^openai\.chatgpt-(\d+(?:\.\d+)*)").unwrap());
const MSIX: &str = "Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local";
const VENDORS: [&str; 2] = [
    "@openai/codex*/vendor",
    "@openai/codex/node_modules/@openai/codex-*/vendor",
];

#[pyfunction]
fn codex_desktop(path: &Obj<'_>) -> PyResult<bool> {
    let name = path
        .str()?
        .call_method0("lower")?
        .call_method1("replace", ("\\", "/"))?;
    Ok(!name.contains("/programs/openai/codex/bin/")?
        && (name.contains("/openai.codex_")?
            || name.contains("/openai/codex/bin/")?
            || name.contains("/codex.app/contents/resources/")?))
}

#[pyfunction]
fn codex_extension_version<'py>(path: &Obj<'py>) -> PyResult<Bound<'py, PyTuple>> {
    let py = path.py();
    let folder = path
        .getattr("parents")?
        .get_item(2)?
        .getattr("name")?
        .cast_into::<PyString>()?;
    let name = folder.to_string_lossy();
    let Some(found) = EXTENSION.captures(&name) else {
        return Ok(PyTuple::empty(py));
    };
    let int = py.import("builtins")?.getattr("int")?;
    let version = found[1]
        .split('.')
        .map(|s| int.call1((s,)))
        .collect::<PyResult<Vec<_>>>()?;
    PyTuple::new(py, version)
}

fn targets(platform: &str, windows: bool, macos: bool, machine: &str) -> Vec<(String, String)> {
    if windows {
        let mut targets = vec![];
        if matches!(machine.to_ascii_lowercase().as_str(), "arm64" | "aarch64") {
            targets.push(("windows-arm64".into(), "aarch64-pc-windows-msvc".into()));
        }
        targets.push(("windows-x86_64".into(), "x86_64-pc-windows-msvc".into()));
        return targets;
    }
    let (os, arch) = platform.split_once('-').unwrap_or((platform, ""));
    let arch = match arch {
        "arm64" => "aarch64",
        "x64" => "x86_64",
        other => other,
    };
    let suffix = if macos {
        "apple-darwin"
    } else {
        "unknown-linux-musl"
    };
    vec![(format!("{os}-{arch}"), format!("{arch}-{suffix}"))]
}

struct Paths<'py> {
    cli: Bound<'py, PyModule>,
    path: Obj<'py>,
    home: Obj<'py>,
    os: Bound<'py, PyModule>,
    env: Obj<'py>,
}

impl<'py> Paths<'py> {
    fn new(py: Python<'py>) -> PyResult<Self> {
        let path = py.import("pathlib")?.getattr("Path")?;
        let os = py.import("os")?;
        Ok(Self {
            cli: crate::values::agent_module(py, "cli_paths")?,
            home: path.call_method0("home")?,
            path,
            env: os.getattr("environ")?,
            os,
        })
    }
    fn env_path(&self, name: &str) -> PyResult<Obj<'py>> {
        self.path
            .call1((self.env.call_method1("get", (name, ""))?,))
    }
    fn matches(
        &self,
        root: &Obj<'py>,
        patterns: impl IntoIterator<Item = String>,
    ) -> PyResult<List<'py>> {
        let py = root.py();
        let mut args = vec![root.clone()];
        args.extend(
            patterns
                .into_iter()
                .map(|s| PyString::new(py, &s).into_any()),
        );
        Ok(self
            .cli
            .call_method1("matches", PyTuple::new(py, args)?)?
            .cast_into::<PyList>()?)
    }
    fn executable(&self, path: &Obj<'py>) -> PyResult<bool> {
        self.os
            .call_method1("access", (path, self.os.getattr("X_OK")?))?
            .is_truthy()
    }
    fn files(&self, candidates: &List<'py>) -> PyResult<List<'py>> {
        Ok(self
            .cli
            .call_method1("files", (candidates,))?
            .cast_into::<PyList>()?)
    }
}

#[pyfunction]
fn codex_binaries<'py>(
    py: Python<'py>,
    windows: bool,
    macos: bool,
    platform: &str,
    machine: &str,
    store: &List<'py>,
) -> PyResult<List<'py>> {
    let paths = Paths::new(py)?;
    let name = if windows { "codex.exe" } else { "codex" };
    let local = paths.env_path("LOCALAPPDATA")?;
    let on_path = paths
        .cli
        .call_method1("on_path", (name,))?
        .cast_into::<PyList>()?;
    let candidates = PyList::empty(py);
    for path in on_path.iter() {
        if codex_desktop(&path)? {
            candidates.append(path)?;
        }
    }
    let legacy = if windows {
        candidates.call_method1("extend", (store,))?;
        let patterns = [".", MSIX].into_iter().flat_map(|root| {
            ["", "[0-9a-f]*/"].map(|layout| format!("{root}/OpenAI/Codex/bin/{layout}{name}"))
        });
        let desktop = paths.matches(&local, patterns)?;
        candidates.call_method1("extend", (desktop,))?;
        Some(local.div(format!("{MSIX}/OpenAI/Codex/bin/{name}"))?)
    } else {
        if macos {
            for root in [
                paths.home.div("Applications")?,
                paths.path.call1(("/Applications",))?,
            ] {
                for binary in ["codex", "codex-cli"] {
                    candidates
                        .append(root.div(format!("Codex.app/Contents/Resources/{binary}"))?)?;
                }
            }
        }
        None
    };
    let targets = targets(platform, windows, macos, machine);
    let version = wrap_pyfunction!(codex_extension_version, py)?;
    for (platform, _) in &targets {
        let patterns = [".vscode", ".vscode-insiders"]
            .map(|root| format!("{root}/extensions/openai.chatgpt-*/bin/{platform}/{name}"));
        let extensions = paths.matches(&paths.home, patterns)?;
        extensions.call_method("sort", (), Some(&row!(py,"key"=>&version,"reverse"=>true)))?;
        candidates.call_method1("extend", (extensions,))?;
    }
    for root in paths
        .cli
        .call_method1("npm_roots", ("codex",))?
        .try_iter()?
    {
        let root = root?;
        for (_, target) in &targets {
            let packages = paths.matches(
                &root,
                VENDORS.map(|prefix| format!("{prefix}/{target}/bin/{name}")),
            )?;
            candidates.call_method1("extend", (packages,))?;
        }
        let packages = paths.matches(
            &root,
            VENDORS.map(|prefix| format!("{prefix}/*/codex/{name}")),
        )?;
        candidates.call_method1("extend", (packages,))?;
    }
    candidates.call_method1("extend", (on_path,))?;
    let home = first(
        [paths.env.call_method1("get", ("CODEX_HOME",))?],
        paths.home.div(".codex")?,
    )?;
    let current = paths
        .path
        .call1((home,))?
        .div("packages/standalone/current")?;
    candidates.append(paths.env_path("CODEX_INSTALL_DIR")?.div(name)?)?;
    candidates.append(current.div("bin")?.div(name)?)?;
    candidates.append(current.div(name)?)?;
    if windows {
        candidates.append(local.div("Programs/OpenAI/Codex/bin/codex.exe")?)?;
        candidates.append(local.div("Microsoft/WinGet/Links/codex.exe")?)?;
        candidates.append(
            paths
                .env_path("ProgramFiles")?
                .div("WinGet/Links/codex.exe")?,
        )?;
    }
    let files = paths.files(&candidates)?;
    // Устаревший бинарник из локального кэша MSIX остаётся последним.
    if let Some(legacy) = legacy {
        for (index, path) in files.iter().enumerate() {
            if path.eq(&legacy)? {
                files.del_item(index)?;
                files.append(path)?;
                break;
            }
        }
    }
    Ok(files)
}

#[pyfunction]
fn opencode_binaries(py: Python<'_>, windows: bool, macos: bool) -> PyResult<List<'_>> {
    let paths = Paths::new(py)?;
    let name = if windows { "opencode.exe" } else { "opencode" };
    let candidates = PyList::empty(py);
    if macos {
        for root in [
            paths.home.div("Applications")?,
            paths.path.call1(("/Applications",))?,
        ] {
            candidates.append(root.div("OpenCode.app/Contents/Resources/opencode-cli")?)?;
        }
    } else if windows {
        for folder in ["LOCALAPPDATA", "ProgramFiles"] {
            let desktop = paths.matches(
                &paths.env_path(folder)?,
                [
                    "Programs/OpenCode*/resources/opencode-cli.exe",
                    "OpenCode*/resources/opencode-cli.exe",
                    "OpenCode*/opencode-cli.exe",
                ]
                .map(String::from),
            )?;
            candidates.call_method1("extend", (desktop,))?;
        }
        let desktop = paths.matches(
            &paths.env_path("APPDATA")?,
            ["ai.opencode.desktop/cli/*/opencode-cli.exe".into()],
        )?;
        candidates.call_method1("extend", (desktop,))?;
    } else {
        let user = paths.matches(
            &paths.home.div(".local/share")?,
            ["ai.opencode.desktop/cli/*/opencode-cli".into()],
        )?;
        let system = paths.matches(
            &paths.path.call1(("/usr/lib",))?,
            [
                "opencode*/resources/opencode-cli".into(),
                "opencode*/opencode-cli".into(),
            ],
        )?;
        candidates.call_method1("extend", (user,))?;
        candidates.call_method1("extend", (system,))?;
    }
    for root in paths
        .cli
        .call_method1("npm_roots", ("opencode",))?
        .try_iter()?
    {
        let patterns = [
            "@opencode/cli",
            "@opencode-ai/cli",
            "opencode-*",
            "opencode-ai/node_modules/opencode-*",
            "@opencode/cli/node_modules/@opencode/*",
        ]
        .map(|prefix| format!("{prefix}/bin/{name}"));
        let matches = paths.matches(&root?, patterns)?;
        candidates.call_method1("extend", (matches,))?;
    }
    candidates.call_method1("extend", (paths.cli.call_method1("on_path", (name,))?,))?;
    candidates.append(paths.home.div(".opencode/bin")?.div(name)?)?;
    if windows {
        return paths.files(&candidates);
    }
    let executables = PyList::empty(py);
    for path in candidates.iter() {
        if paths.executable(&path)? {
            executables.append(path)?;
        }
    }
    paths.files(&executables)
}

#[pyfunction]
fn pi_binaries<'py>(py: Python<'py>, windows: bool, packages: &Obj<'py>) -> PyResult<List<'py>> {
    let paths = Paths::new(py)?;
    let default_home = paths.home.div(".pi/agent")?;
    let home = first(
        [paths.env.call_method1("get", ("PI_CODING_AGENT_DIR",))?],
        default_home.clone(),
    )?;
    let bins = [
        paths.path.call1((home,))?.div("bin")?,
        default_home.div("bin")?,
    ];
    let candidates = PyList::empty(py);
    let result = PyList::empty(py);
    if !windows {
        candidates.call_method1("extend", (paths.cli.call_method1("on_path", ("pi",))?,))?;
        for folder in bins {
            candidates.append(folder.div("pi")?)?;
        }
        for path in paths.files(&candidates)?.iter() {
            if paths.executable(&path)? {
                result.append(vec![path])?;
            }
        }
        return Ok(result);
    }
    for path in paths.cli.call_method1("on_path", ("pi.exe",))?.try_iter()? {
        result.append(vec![path?])?;
    }
    let node = paths.cli.call_method1("on_path", ("node.exe",))?;
    if !node.is_truthy()? {
        return Ok(result);
    }
    let node = node.get_item(0)?;
    for path in paths.cli.call_method1("on_path", ("pi.cmd",))?.try_iter()? {
        candidates.append(path?.call_method1("with_name", ("pi-launcher.js",))?)?;
    }
    for folder in bins {
        candidates.append(folder.div("pi-launcher.js")?)?;
    }
    for root in paths.cli.call_method1("npm_roots", ("pi",))?.try_iter()? {
        let root = root?;
        for package in packages.try_iter()? {
            candidates.append(root.div(package?)?.div("dist/cli.js")?)?;
        }
    }
    for script in paths.files(&candidates)?.iter() {
        result.append(vec![node.clone(), script])?;
    }
    Ok(result)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        codex_desktop,
        codex_extension_version,
        codex_binaries,
        opencode_binaries,
        pi_binaries
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn native_windows_architecture_precedes_emulation() {
        let ids = targets("win32-arm64", true, false, "ARM64");
        assert_eq!(ids[0].0, "windows-arm64");
        assert_eq!(ids[1].1, "x86_64-pc-windows-msvc");
        assert_eq!(
            targets("linux-x64", false, false, "")[0].1,
            "x86_64-unknown-linux-musl"
        );
        assert_eq!(
            targets("darwin-arm64", false, true, "")[0].1,
            "aarch64-apple-darwin"
        );
    }
}
