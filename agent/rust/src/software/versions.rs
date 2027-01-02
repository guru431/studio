//! Версии CLI, расширений VS Code и установок из PyPI.
use super::{Value, get, head};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};
use regex::Regex;
use std::cmp::Ordering;
use std::sync::LazyLock;

pub(super) const VERSION: &str = r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}";
const PRERELEASE: &str = r"(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,48})?";
pub(super) static RELEASE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!(r"^{VERSION}$")).unwrap());
pub(super) static INSTALLED: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!(r"^{VERSION}{PRERELEASE}$")).unwrap());

fn find_version(text: &str) -> Option<&str> {
    static PATTERN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(&format!(r"v?({VERSION}{PRERELEASE})")).unwrap());
    // Отбрасываем части более длинных номеров и имён пакетов.
    for captures in PATTERN.captures_iter(text) {
        let span = captures.get(0)?;
        if text[..span.start()]
            .chars()
            .next_back()
            .is_some_and(|c| c.is_alphanumeric() || matches!(c, '_' | '.'))
            || text[span.end()..]
                .chars()
                .next()
                .is_some_and(|c| c.is_alphanumeric() || matches!(c, '_' | '.' | '+' | '-'))
        {
            continue;
        }
        return Some(captures.get(1)?.as_str());
    }
    None
}

#[pyfunction]
fn software_version(value: &Value<'_>) -> PyResult<Option<String>> {
    if !value.is_instance_of::<PyString>() || value.len()? > 128 {
        return Ok(None);
    }
    // Вне номера встречаются одиночные суррогаты Windows. Они являются
    // разделителями, сам номер состоит только из ASCII.
    let text = value.cast::<PyString>()?.to_string_lossy();
    Ok(find_version(&text).map(str::to_owned))
}

#[pyfunction]
fn software_python_version(value: &Value<'_>) -> PyResult<Option<String>> {
    static NORMALIZED: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^([0-9]+\.[0-9]+\.[0-9]+)(a|b|rc)([0-9]+)$").unwrap());
    if !value.is_instance_of::<PyString>() {
        return Ok(None);
    }
    let Ok(value) = value.extract::<String>() else {
        return Ok(None);
    };
    let normalized = NORMALIZED.replace(&value, "$1-$2.$3");
    Ok(INSTALLED
        .is_match(&normalized)
        .then(|| normalized.into_owned()))
}

#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum Part<'a> {
    // Число может превосходить u64 в суффиксе. Сравниваем длину и цифры без ведущих нулей.
    Number(usize, &'a str),
    Text(&'a str),
}

fn parse_part(text: &str) -> Part<'_> {
    if !text.is_empty() && text.bytes().all(|c| c.is_ascii_digit()) {
        let digits = text.trim_start_matches('0');
        Part::Number(digits.len(), digits)
    } else {
        Part::Text(text)
    }
}

fn compare(left: &str, right: &str) -> Option<Ordering> {
    let split = |value: &str| value.find('-').unwrap_or(value.len());
    let (a, a_pre) = left.split_at(split(left));
    let (b, b_pre) = right.split_at(split(right));
    let valid = |core: &str| {
        core.split('.')
            .all(|part| matches!(parse_part(part), Part::Number(..)))
    };
    if !valid(a) || !valid(b) {
        return None;
    }
    let a_pre = a_pre.strip_prefix('-').unwrap_or(a_pre);
    let b_pre = b_pre.strip_prefix('-').unwrap_or(b_pre);
    Some(
        a.split('.')
            .map(parse_part)
            .cmp(b.split('.').map(parse_part))
            .then_with(|| a_pre.is_empty().cmp(&b_pre.is_empty()))
            .then_with(|| {
                a_pre
                    .split('.')
                    .map(parse_part)
                    .cmp(b_pre.split('.').map(parse_part))
            }),
    )
}

#[pyfunction]
fn software_newer(left: Option<&str>, right: Option<&str>) -> PyResult<bool> {
    let (Some(a), Some(b)) = (left, right) else {
        return Ok(false);
    };
    if a.is_empty() || b.is_empty() {
        return Ok(false);
    }
    compare(a, b)
        .map(|ordering| ordering.is_gt())
        .ok_or_else(|| PyValueError::new_err("version"))
}

#[pyfunction]
fn software_extension_version(releases: &Value<'_>, platform: &str) -> PyResult<Option<String>> {
    let mut best: Option<String> = None;
    for release in releases.try_iter()? {
        let release = release?;
        let target = get(&release, "targetPlatform")?;
        if release.contains("targetPlatform")?
            && !target.eq("universal")?
            && !target.eq(platform)?
        {
            continue;
        }
        let Ok(value) = get(&release, "version")?.extract::<String>() else {
            continue;
        };
        if !RELEASE.is_match(&value) {
            continue;
        }
        let mut preview = false;
        if let Ok(props) = get(&release, "properties")?.cast::<PyList>() {
            for item in props {
                if get(&item, "key")?.eq("Microsoft.VisualStudio.Code.PreRelease")?
                    && get(&item, "value")?.eq("true")?
                {
                    preview = true;
                    break;
                }
            }
        }
        if !preview
            && best
                .as_ref()
                .is_none_or(|old| compare(&value, old) == Some(Ordering::Greater))
        {
            best = Some(value);
        }
    }
    Ok(best)
}

#[pyfunction]
fn software_cli_version<'py>(stdout: &Value<'py>, limit: usize) -> PyResult<Value<'py>> {
    let words = stdout
        .call_method1("decode", ("utf-8", "replace"))?
        .call_method0("split")?;
    if words.is_truthy()? {
        head(&words.get_item(0)?, limit)
    } else {
        Ok(PyString::new(stdout.py(), "").into_any())
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("SOFTWARE_VERSION_PATTERN", VERSION)?;
    module.add(
        "INSTALLED_VERSION_PATTERN",
        format!("{VERSION}{PRERELEASE}"),
    )?;
    module.add_function(wrap_pyfunction!(software_version, module)?)?;
    module.add_function(wrap_pyfunction!(software_python_version, module)?)?;
    module.add_function(wrap_pyfunction!(software_newer, module)?)?;
    module.add_function(wrap_pyfunction!(software_extension_version, module)?)?;
    module.add_function(wrap_pyfunction!(software_cli_version, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn version_boundaries() {
        assert_eq!(
            find_version("codex-cli v1.2.3-beta.20"),
            Some("1.2.3-beta.20")
        );
        for value in ["1.2.3.4", "a1.2.3", "1.2.3+build", "1.2.3000000"] {
            assert_eq!(find_version(value), None);
        }
    }

    #[test]
    fn semver_precedence() {
        for (a, b) in [
            ("1.0.0", "1.0.0-rc.2"),
            ("0.2.0-rc.10", "0.2.0-rc.9"),
            ("1.0.0-alpha", "1.0.0-9"),
            ("1.0.0-123456789012345678901", "1.0.0-99999999999999999999"),
            ("1.0.0.12", "1.0.0.9"),
        ] {
            assert_eq!(compare(a, b), Some(Ordering::Greater));
        }
    }
}
