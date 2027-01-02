//! Условие engines.node из локального пакета DSH и выбор пригодной установки.
use super::Value;
use pyo3::prelude::*;
use regex::Regex;
use std::sync::LazyLock;

type Version = (u128, u128, u128);

fn triple(text: &str) -> Option<(Version, usize)> {
    let text = text.strip_prefix('v').unwrap_or(text);
    let mut fields = [0_u128; 3];
    let mut length = 0;
    for field in text.split('.') {
        if field.is_empty() || !field.bytes().all(|c| c.is_ascii_digit()) {
            return None;
        }
        *fields.get_mut(length)? = u128::from(field.parse::<u64>().ok()?);
        length += 1;
    }
    Some(((fields[0], fields[1], fields[2]), length))
}

fn comparator(current: Version, token: &str) -> Option<bool> {
    let (op, base) = [">=", "<=", ">", "<", "=", "^", "~"]
        .into_iter()
        .find_map(|op| token.strip_prefix(op).map(|value| (op, value.trim_start())))
        .unwrap_or(("=", token));
    let (version, precision) = triple(base)?;
    let (major, minor, patch) = version;
    let next_major = (major + 1, 0, 0);
    let next_minor = (major, minor + 1, 0);
    if precision < 3 {
        let upper = if precision == 1 {
            next_major
        } else {
            next_minor
        };
        match op {
            "=" => return Some((version..upper).contains(&current)),
            ">" => return Some(current >= upper),
            "<=" => return Some(current < upper),
            _ => (),
        }
    }
    Some(match op {
        ">=" => current >= version,
        ">" => current > version,
        "<=" => current <= version,
        "<" => current < version,
        "=" => current == version,
        _ => {
            let upper = if precision == 1 || op == "^" && major > 0 {
                next_major
            } else if op == "~" || minor > 0 || precision == 2 {
                next_minor
            } else {
                (0, 0, patch + 1)
            };
            (version..upper).contains(&current)
        }
    })
}

#[pyfunction]
fn software_node_ok(version: &str, engines: &str) -> bool {
    static TOKENS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?:>=|<=|>|<|=|\^|~)?\s*v?[\w.*-]+").unwrap());
    let version = version.trim();
    if version.contains('\n') {
        return false;
    }
    let version = version
        .split_once(['-', '+'])
        .map_or(version, |(core, _)| core);
    let Some((current, _)) = triple(version) else {
        return false;
    };
    for group in engines.split("||") {
        let mut matched = true;
        for token in TOKENS.find_iter(group.trim()) {
            // Незнакомый диапазон не блокирует установленный DSH.
            match comparator(current, token.as_str().trim_start()) {
                None => return true,
                Some(value) => matched &= value,
            }
        }
        if matched {
            return true;
        }
    }
    false
}

#[pyfunction]
fn software_deepseek_pick<'py>(
    installs: &Value<'py>,
    source: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let mut best = None;
    let mut priority = 3;
    for install in installs.try_iter()? {
        let install = install?;
        if !install.getattr("reason")?.is_none()
            || !source.is_none() && !install.getattr("profile")?.eq(source)?
        {
            continue;
        }
        let order = match install.getattr("kind")?.extract::<String>()?.as_str() {
            "desktop" => 0,
            "npm" => 1,
            "python" => 2,
            _ => continue,
        };
        if order < priority {
            priority = order;
            best = Some(install);
        }
    }
    Ok(best)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(software_node_ok, module)?)?;
    module.add_function(wrap_pyfunction!(software_deepseek_pick, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn zero_major_ranges() {
        assert!(software_node_ok("v0.2.9", "^0.2.0"));
        assert!(!software_node_ok("v0.3.0", "^0.2.0"));
        assert!(!software_node_ok("v0.0.4", "^0.0.3"));
        assert!(software_node_ok("v0.0.4", "^0.0"));
        assert!(software_node_ok("v1.2.3", "~1.2 || ^2"));
    }
}
