//! Инвентарь предложений Claude. В открытом списке остаются категория, срок
//! и количество. Выбранное предложение привязывается к текущему входу у адаптера.
use super::{
    get,
    quotas::{FABLE, quota_timestamp},
};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList};
use std::collections::BTreeSet;

type Value<'py> = Bound<'py, PyAny>;
type Choice<'py> = (Bound<'py, PyDict>, String, Value<'py>);
type Offers<'py> = (Option<Bound<'py, PyList>>, Option<Choice<'py>>);

fn category(windows: &BTreeSet<String>, weekly: bool) -> &'static str {
    if windows.iter().any(|key| {
        !matches!(key.as_str(), "five_hour" | "seven_day") && !FABLE.contains(&key.as_str())
    }) {
        return "other";
    }
    let session = windows.contains("five_hour");
    let week = windows.contains("seven_day");
    if weekly {
        if !week && FABLE.iter().any(|key| windows.contains(*key)) {
            return "fable";
        }
    } else if week {
        return if session { "full" } else { "weekly" };
    } else if session && windows.len() == 1 {
        return "session";
    }
    "other"
}

#[pyfunction]
fn claude_offers<'py>(raw: &Value<'py>, now: &Value<'py>) -> PyResult<Offers<'py>> {
    let py = raw.py();
    let program = get(raw, "cedar_ember")?;
    let grants = get(&program, "grants")?;
    let Ok(grants) = grants.cast::<PyList>() else {
        return Ok((None, None));
    };
    if !get(&program, "eligible")?.is(PyBool::new(py, true)) {
        return Ok((None, None));
    }
    let cooldown = get(&program, "cooldown_until")?;
    let ready = cooldown.is_none()
        || match quota_timestamp(cooldown)? {
            Some(until) => until.le(now)?,
            None => false,
        };
    let mut selected = None;
    let mut rows = Vec::new();
    for grant in grants.iter().take(50) {
        if !get(&grant, "paused")?.is(PyBool::new(py, false)) {
            continue;
        }
        let Ok(id) = get(&grant, "id")?.extract::<String>() else {
            continue;
        };
        if !(1..=40).contains(&id.len())
            || !id
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'_' | b'-'))
        {
            continue;
        }
        let count = get(&grant, "resets_left")?;
        if !count.is_exact_instance_of::<PyInt>() || count.lt(1)? || count.gt(100)? {
            continue;
        }
        let starts = get(&grant, "starts_at")?;
        let ends = get(&grant, "ends_at")?;
        let start = quota_timestamp(starts.clone())?;
        let expiry = quota_timestamp(ends.clone())?;
        if !starts.is_none() && !matches!(&start,Some(n) if n.le(now)?) {
            continue;
        }
        if !ends.is_none() && !matches!(&expiry,Some(n) if n.gt(now)? && n.le(253402300799_u64)?) {
            continue;
        }
        let windows = get(&grant, "clears")?
            .cast::<PyList>()
            .ok()
            .and_then(|list| {
                list.iter()
                    .map(|value| value.extract::<String>())
                    .collect::<PyResult<BTreeSet<String>>>()
                    .ok()
            })
            .unwrap_or_default();
        let kind = category(
            &windows,
            get(&grant, "gives_back_weekly")?.is(PyBool::new(py, true)),
        );
        let row = row!(py,"kind" => kind, "count" => &count, "expires_at" => &expiry);
        if selected.is_none()
            && ready
            && kind != "other"
            && get(&program, "next_grant_id")?.eq(&id)?
            && get(&grant, "usable_now")?.is(PyBool::new(py, true))
        {
            // Сохраняем точный формат строки прежнего моста, включая порядок окон.
            let target = py.import("json")?.call_method1(
                "dumps",
                ((&id, count, start, &expiry, kind, Vec::from_iter(windows)),),
            )?;
            selected = Some((row.clone(), id, target));
        }
        let key = expiry
            .map(|value| value.extract::<f64>())
            .transpose()?
            .unwrap_or(f64::INFINITY);
        rows.push((key, row));
    }
    rows.sort_by(|a, b| a.0.total_cmp(&b.0));
    let items = PyList::new(py, rows.into_iter().map(|(_, row)| row))?;
    Ok((Some(items), selected))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(claude_offers, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unknown_windows_are_not_redeemable() {
        let known = BTreeSet::from(["five_hour".to_owned(), "seven_day".to_owned()]);
        assert_eq!(category(&known, false), "full");
        let mut unknown = known;
        unknown.insert("future_window".to_owned());
        assert_eq!(category(&unknown, false), "other");
    }
}
