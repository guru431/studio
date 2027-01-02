//! Лимиты и разрешённые поля статистики аккаунтов. Параметры входа и сетевые
//! запросы остаются у адаптеров. Для каждой службы читаем только явные поля.
use super::{finite, get, history_number, iso, slice};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString, PyTuple};
use regex::Regex;
use std::sync::LazyLock;

const WINDOWS: [(&str, &str, Option<u32>); 3] = [
    ("five_hour", "5 часов", Some(300)),
    ("seven_day", "Неделя", Some(10080)),
    ("monthly", "Месяц", None),
];
pub(super) const FABLE: [&str; 2] = ["seven_day_fable", "seven_day_overage_included"];

type Value<'py> = Bound<'py, PyAny>;
type Row<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn quota_timestamp(value: Value<'_>) -> PyResult<Option<Value<'_>>> {
    if finite(&value).is_some() {
        return Ok(Some(value));
    }
    if let Some(time) = iso(&value) {
        return Ok(Some(time.into_pyobject(value.py())?.into_any()));
    }
    Ok(None)
}

#[pyfunction(signature=(wid,label,minutes=None,used=None,reset=None,reason=None))]
fn quota_window<'py>(
    wid: Value<'py>,
    label: Value<'py>,
    minutes: Option<Value<'py>>,
    used: Option<Value<'py>>,
    reset: Option<Value<'py>>,
    reason: Option<Value<'py>>,
) -> PyResult<Row<'py>> {
    let py = wid.py();
    let mut percent = used.and_then(history_number);
    if let Some(n) = &percent
        && n.ge(100)?
    {
        percent = Some(100_i32.into_pyobject(py)?.into_any());
    }
    let remaining = if let Some(n) = &percent {
        let rest = 100_i32.into_pyobject(py)?.sub(n)?;
        Some(rest.call_method1("__round__", (2,))?)
    } else {
        None
    };
    let row = row!(py, "id" => wid, "label" => label, "available" => percent.is_some(), "used_percent" => percent,
        "remaining_percent" => remaining, "window_minutes" => minutes, "resets_at" => reset.map(quota_timestamp).transpose()?.flatten());
    if let Some(reason) = reason
        && reason.is_truthy()?
    {
        row.set_item("reason", reason)?;
    }
    Ok(row)
}

fn period<'py>(
    py: Python<'py>,
    wid: &str,
    label: &str,
    minutes: Option<u32>,
    used: Value<'py>,
    reset: Value<'py>,
) -> PyResult<Row<'py>> {
    quota_window(
        PyString::new(py, wid).into_any(),
        PyString::new(py, label).into_any(),
        Some(minutes.into_pyobject(py)?.into_any()),
        Some(used),
        Some(reset),
        None,
    )
}

fn complete<'py>(data: Row<'py>, windows: Row<'py>) -> PyResult<Row<'py>> {
    let py = data.py();
    let out = PyList::empty(py);
    let mut available = false;
    for (_, window) in &windows {
        available |= get(&window, "available")?.is_truthy()?;
    }
    // Отсутствие известного окна не означает, что весь лимит ещё свободен.
    for fallback in get(&data, "windows")?.try_iter()? {
        let fallback = fallback?;
        let key = get(&fallback, "id")?;
        if let Some(window) = windows.get_item(&key)? {
            out.append(window)?;
            windows.del_item(key)?;
        } else {
            fallback.set_item("reason", "Провайдер не сообщает этот лимит")?;
            out.append(fallback)?;
        }
    }
    for (_, window) in windows {
        out.append(window)?;
    }
    data.set_item("windows", out)?;
    data.set_item("available", available)?;
    if available && data.contains("message")? {
        data.del_item("message")?;
    }
    Ok(data)
}

fn summary<'py>(raw: &Value<'py>, fields: &[(&str, &str)]) -> PyResult<Row<'py>> {
    let result = PyDict::new(raw.py());
    for (name, target) in fields {
        if let Some(number) = history_number(get(raw, name)?) {
            result.set_item(*target, number)?;
        }
    }
    Ok(result)
}

fn daily<'py>(rows: Value<'py>, claude: bool) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let daily = PyList::empty(py);
    if let Ok(rows) = rows.cast::<PyList>() {
        for row in rows.iter().skip(rows.len().saturating_sub(366)) {
            let date = get(&row, if claude { "date" } else { "startDate" })?;
            if !date.is_instance_of::<PyString>() || date.len()? != 10 {
                continue;
            }
            let tokens = if claude {
                let models = get(&row, "tokensByModel")?;
                let Ok(models) = models.cast::<PyDict>() else {
                    continue;
                };
                let mut sum = 0_i32.into_pyobject(py)?.into_any();
                for (_, value) in models {
                    if let Some(n) = history_number(value) {
                        sum = sum.add(n)?;
                    }
                }
                sum
            } else if let Some(tokens) = history_number(get(&row, "tokens")?) {
                tokens
            } else {
                continue;
            };
            daily.append(row!(py, "date" => date, "tokens" => tokens))?;
        }
    }
    Ok(daily)
}

#[pyfunction]
fn claude_daily<'py>(raw: &Value<'py>) -> PyResult<Option<Row<'py>>> {
    let stats = summary(
        raw,
        &[
            ("totalSessions", "total_sessions"),
            ("totalMessages", "total_messages"),
        ],
    )?;
    let rows = daily(get(raw, "dailyModelTokens")?, true)?;
    if stats.is_empty() && rows.is_empty() {
        return Ok(None);
    }
    Ok(Some(
        row!(raw.py(), "available" => true, "source" => "Локальная история Claude Code (не вся подписка)",
        "summary" => stats, "daily" => rows),
    ))
}

fn codex_stats(data: &Row<'_>, limits: &Value<'_>, usage: &Value<'_>) -> PyResult<()> {
    let py = data.py();
    let stats = summary(
        &get(usage, "summary")?,
        &[
            ("lifetimeTokens", "lifetime_tokens"),
            ("peakDailyTokens", "peak_daily_tokens"),
            ("longestRunningTurnSec", "longest_running_turn_sec"),
            ("currentStreakDays", "current_streak_days"),
            ("longestStreakDays", "longest_streak_days"),
        ],
    )?;
    let credits = get(limits, "rateLimitResetCredits")?;
    let count = get(&credits, "availableCount")?;
    if count.is_exact_instance_of::<PyInt>() && count.ge(0)? {
        stats.set_item("available_resets", count)?;
    }
    let details = get(&credits, "credits")?;
    let mut resets = Vec::new();
    if let Ok(entries) = details.cast::<PyList>() {
        for item in entries.iter().take(100) {
            if !get(&item, "status")?.eq("available")?
                || !get(&item, "resetType")?.eq("codexRateLimits")?
            {
                continue;
            }
            let expires = history_number(get(&item, "expiresAt")?)
                .filter(|n| finite(n).is_some_and(|x| x <= 253402300799.0));
            let key = expires.as_ref().and_then(finite).unwrap_or(f64::INFINITY);
            resets.push((key, row!(py, "expires_at" => expires)));
        }
        resets.sort_by(|a, b| a.0.total_cmp(&b.0));
    }
    let rows = daily(get(usage, "dailyUsageBuckets")?, false)?;
    if !stats.is_empty() || !rows.is_empty() || !resets.is_empty() {
        data.set_item(
            "statistics",
            row!(py, "available" => true, "source" => "Аккаунт Codex", "summary" => stats, "daily" => rows),
        )?;
    } else {
        get(data, "statistics")?.set_item(
            "reason",
            "Эта версия Codex или тип аккаунта не сообщает статистику подписки",
        )?;
    }
    if details.is_instance_of::<PyList>() {
        let values = PyList::new(py, resets.into_iter().map(|(_, row)| row))?;
        get(data, "statistics")?.set_item("reset_credits", values)?;
    }
    Ok(())
}

#[pyfunction]
fn codex_quota<'py>(data: Row<'py>, raw: &Value<'py>) -> PyResult<Row<'py>> {
    let py = data.py();
    data.set_item("source", "Codex app-server")?;
    let account = get(&get(raw, "account")?, "account")?;
    let mut plan = get(&account, "planType")?;
    let limits = get(raw, "limits")?;
    let buckets = get(&limits, "rateLimitsByLimitId")?;
    let buckets = match buckets.cast_into::<PyDict>() {
        Ok(buckets) if !buckets.is_empty() => buckets,
        _ => row!(py, "codex" => get(&limits, "rateLimits")?),
    };
    let windows = PyDict::new(py);
    for (bid, bucket) in buckets.iter().take(20) {
        if !bucket.is_instance_of::<PyDict>() {
            continue;
        }
        if !plan.is_instance_of::<PyString>() {
            plan = get(&bucket, "planType")?;
        }
        for key in ["primary", "secondary"] {
            let item = get(&bucket, key)?;
            if !item.is_instance_of::<PyDict>() {
                continue;
            }
            let minutes = history_number(get(&item, "windowDurationMins")?);
            let name = get(&bucket, "limitName")?;
            let display = if name.is_truthy()? {
                name.str()?
            } else {
                bid.str()?
            };
            let display = slice(&display, 0, 80)?;
            let fallback = slice(bid.str()?.as_any(), 0, 64)?.add(format!("_{key}"))?;
            let standard = match minutes.as_ref().and_then(finite) {
                Some(300.0) => Some(WINDOWS[0]),
                Some(10080.0) => Some(WINDOWS[1]),
                Some(n) if (40320.0..=44640.0).contains(&n) => Some(WINDOWS[2]),
                _ => None,
            };
            let (mut id, mut label) = if let Some((id, label, _)) = standard {
                (
                    PyString::new(py, id).into_any(),
                    PyString::new(py, label).into_any(),
                )
            } else {
                let duration = match &minutes {
                    Some(n) if n.is_truthy()? => n.str()?,
                    _ => PyString::new(py, "?"),
                };
                (
                    fallback.clone(),
                    display.add(" · ")?.add(duration)?.add(" мин")?,
                )
            };
            if windows.contains(&id)? {
                id = fallback;
                label = display.add(" · ")?.add(label)?;
            }
            let window = quota_window(
                id.clone(),
                label,
                minutes,
                Some(get(&item, "usedPercent")?),
                Some(get(&item, "resetsAt")?),
                None,
            )?;
            windows.set_item(id, window)?;
        }
    }
    if plan.is_instance_of::<PyString>() {
        data.set_item("plan", slice(&plan, 0, 64)?)?;
    }
    codex_stats(&data, &limits, &get(raw, "usage")?)?;
    complete(data, windows)
}

fn fable<'py>(raw: &Value<'py>) -> PyResult<Option<Row<'py>>> {
    static MODEL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)^(?:claude )?fable\b").unwrap());
    let window = |item: &Value<'py>, used: Value<'py>| {
        period(
            raw.py(),
            FABLE[0],
            "Неделя · Fable",
            Some(10080),
            used,
            get(item, "resets_at")?,
        )
    };
    if let Ok(buckets) = get(raw, "limits")?.cast::<PyList>() {
        for item in buckets.iter().take(50) {
            if !get(&item, "kind")?.eq("weekly_scoped")? {
                continue;
            }
            let model = get(&get(&item, "scope")?, "model")?;
            let name = get(&model, "display_name")?;
            if let Ok(text) = name.extract::<String>()
                && MODEL.is_match(&text)
                && let Some(n) = history_number(get(&item, "percent")?)
            {
                return Ok(Some(window(&item, n)?));
            }
        }
    }
    for key in FABLE {
        let item = get(raw, key)?;
        if let Some(n) = history_number(get(&item, "utilization")?) {
            return Ok(Some(window(&item, n)?));
        }
    }
    Ok(None)
}

// Обязательные периоды одинаковы у Claude и Go, провайдеры по-разному называют поля.
#[pyfunction]
fn provider_quota<'py>(data: Row<'py>, raw: &Row<'py>) -> PyResult<Row<'py>> {
    let py = data.py();
    let windows = PyDict::new(py);
    let claude = get(&data, "engine")?.eq("claude")?;
    let (percent, reset) = if claude {
        ("utilization", "resets_at")
    } else {
        ("percent", "resetsAt")
    };
    for ((id, label, minutes), alias) in WINDOWS.into_iter().zip(["rolling", "weekly", "monthly"]) {
        let item = get(raw, if claude { id } else { alias })?;
        if item.is_instance_of::<PyDict>() {
            windows.set_item(
                id,
                period(
                    py,
                    id,
                    label,
                    minutes,
                    get(&item, percent)?,
                    get(&item, reset)?,
                )?,
            )?;
        }
    }
    if claude {
        if let Some(value) = fable(raw)? {
            windows.set_item(FABLE[0], value)?;
        }
        for (key, item) in raw.iter().take(40) {
            let Ok(key) = key.extract::<String>() else {
                continue;
            };
            if !key.starts_with("seven_day_") || FABLE.contains(&key.as_str()) {
                continue;
            }
            if let Some(used) = history_number(get(&item, "utilization")?) {
                let wid = key.chars().take(100).collect::<String>();
                let label = format!(
                    "Неделя · {}",
                    key.chars().skip(10).take(80).collect::<String>()
                );
                windows.set_item(
                    &wid,
                    period(
                        py,
                        &wid,
                        &label,
                        Some(10080),
                        used,
                        get(&item, "resets_at")?,
                    )?,
                )?;
            }
        }
        let extra = get(raw, "extra_usage")?;
        if get(&extra, "is_enabled")?.is(PyBool::new(py, true)) {
            let row = period(
                py,
                "extra_monthly",
                "Месяц · дополнительное использование",
                None,
                get(&extra, "utilization")?,
                py.None().into_bound(py),
            )?;
            windows.set_item("extra_monthly", row)?;
        }
    } else {
        get(&data, "statistics")?.set_item(
            "reason",
            "API Go сообщает окна подписки; статистика токенов подписки недоступна",
        )?;
    }
    complete(data, windows)
}

#[pyfunction]
fn antigravity_quota<'py>(
    data: Row<'py>,
    payload: &Value<'py>,
    limit: usize,
) -> PyResult<Row<'py>> {
    let py = data.py();
    let command = get(payload, "command")?;
    if !get(payload, "status")?.eq("SUCCESS")? || !get(&command, "name")?.eq("usage")? {
        return Ok(data);
    }
    let groups = get(&get(&command, "data")?, "groups")?;
    let Ok(groups) = groups.cast::<PyList>() else {
        return Ok(data);
    };
    let windows = PyDict::new(py);
    for group in groups.iter().take(limit) {
        let buckets = get(&group, "buckets")?;
        let Ok(buckets) = buckets.cast::<PyList>() else {
            continue;
        };
        let group = get(&group, "name")?;
        if !group.is_instance_of::<PyString>() {
            continue;
        }
        let group = slice(&group.call_method0("strip")?, 0, 120)?;
        if !group.is_truthy()? {
            continue;
        }
        for bucket in buckets.iter().take(limit) {
            if windows.len() >= limit {
                break;
            }
            let Ok(id) = get(&bucket, "id")?.extract::<String>() else {
                continue;
            };
            if !(1..=100).contains(&id.len())
                || !id
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
                || windows.contains(&id)?
            {
                continue;
            }
            let period_id = get(&bucket, "window")?;
            if !period_id.is_instance_of::<PyString>() {
                continue;
            }
            let Some(remaining) =
                finite(&get(&bucket, "remaining_fraction")?).filter(|n| *n <= 1.0)
            else {
                continue;
            };
            let period = match period_id.extract::<String>().ok().as_deref() {
                Some("5h") => Some(WINDOWS[0]),
                Some("weekly") => Some(WINDOWS[1]),
                Some("monthly") => Some(WINDOWS[2]),
                _ => None,
            };
            let (name, minutes) = if let Some((_, label, minutes)) = period {
                (PyString::new(py, label).into_any(), minutes)
            } else {
                let name = get(&bucket, "name")?;
                if !name.is_instance_of::<PyString>() {
                    continue;
                }
                let name = slice(&name.call_method0("strip")?, 0, 70)?;
                if !name.is_truthy()? {
                    continue;
                }
                (name, None)
            };
            let label = group.add(" · ")?.add(name)?;
            let percent = ((1.0 - remaining) * 100.0)
                .into_pyobject(py)?
                .call_method1("__round__", (2,))?;
            windows.set_item(
                &id,
                quota_window(
                    PyString::new(py, &id).into_any(),
                    label,
                    Some(minutes.into_pyobject(py)?.into_any()),
                    Some(percent),
                    Some(get(&bucket, "reset_time")?),
                    None,
                )?,
            )?;
        }
    }
    if !windows.is_empty() {
        data.set_item("available", true)?;
        data.set_item("windows", windows.values())?;
        data.del_item("message")?;
    }
    Ok(data)
}

#[pyfunction]
fn deepseek_balance<'py>(raw: &Value<'py>, limit: usize) -> PyResult<Bound<'py, PyList>> {
    let py = raw.py();
    let float = py.import("builtins")?.getattr("float")?;
    let items = PyList::empty(py);
    let rows = get(raw, "balance_infos")?;
    for row in rows.cast::<PyList>()?.iter().take(limit) {
        let currency = get(&row, "currency")?;
        if !currency.is_instance_of::<PyString>() || !(1..=8).contains(&currency.len()?) {
            return Err(PyValueError::new_err("Неверная валюта"));
        }
        let item = row!(py, "currency" => currency);
        for (src, key) in [
            ("total_balance", "total"),
            ("granted_balance", "granted"),
            ("topped_up_balance", "topped_up"),
        ] {
            let value = float.call1((get(&row, src)?,))?;
            if finite(&value).is_none() {
                return Err(PyValueError::new_err("Неверный баланс"));
            }
            item.set_item(key, value)?;
        }
        items.append(item)?;
    }
    Ok(items)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("SUBSCRIPTION_WINDOWS", PyTuple::new(module.py(), WINDOWS)?)?;
    module.add("CLAUDE_FABLE_KEYS", FABLE)?;
    module.add_function(wrap_pyfunction!(quota_timestamp, module)?)?;
    module.add_function(wrap_pyfunction!(quota_window, module)?)?;
    module.add_function(wrap_pyfunction!(claude_daily, module)?)?;
    module.add_function(wrap_pyfunction!(codex_quota, module)?)?;
    module.add_function(wrap_pyfunction!(provider_quota, module)?)?;
    module.add_function(wrap_pyfunction!(antigravity_quota, module)?)?;
    module.add_function(wrap_pyfunction!(deepseek_balance, module)?)
}
