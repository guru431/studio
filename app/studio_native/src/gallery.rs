//! Представление записей фото и видео. Состав цепочек проверяет владелец хранилища.
use crate::schema::{at, is};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
use regex::Regex;
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
const MAX_SEED: u64 = (1 << 53) - 1;

pub(super) fn fields<'py>(row: &Value<'py>, keys: &[&str]) -> PyResult<Dict<'py>> {
    let out = PyDict::new(row.py());
    for &key in keys {
        out.set_item(key, row.get_item(key)?)?;
    }
    Ok(out)
}

fn decoded<'py>(row: &Value<'py>, key: &str) -> PyResult<Value<'py>> {
    let raw = row.get_item(key)?;
    if raw.is_truthy()? {
        row.py().import("json")?.call_method1("loads", (raw,))
    } else {
        Ok(PyDict::new(row.py()).into_any())
    }
}

#[pyfunction]
pub fn image_view<'py>(
    row: &Value<'py>,
    chain: &Value<'py>,
    start: f64,
    end: f64,
) -> PyResult<Dict<'py>> {
    let out = fields(
        row,
        &[
            "id",
            "kind",
            "state",
            "detail",
            "model",
            "prompt",
            "size",
            "seed",
            "strength",
            "source_media_id",
            "mask_media_id",
            "media_id",
            "created",
        ],
    )?;
    out.set_item("elapsed", (end - start).max(0.) as u64)?;
    out.set_item("steps", chain.len()?)?;
    let last = chain.get_item(-1)?;
    for key in ["seed_supported", "model_label"] {
        if let Some(v) = at(&last, &[key]) {
            out.set_item(key, v)?;
        }
    }
    if row.get_item("route")?.is_truthy()? {
        out.set_item("connection_id", decoded(row, "route")?.get_item(0)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn video_view<'py>(
    row: &Value<'py>,
    steps: &Value<'py>,
    end: f64,
    active: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = fields(
        row,
        &[
            "id",
            "state",
            "progress",
            "detail",
            "prompt",
            "prompt_source",
            "seconds",
            "quality",
            "seed",
            "model",
            "source_media_id",
            "media_id",
            "created",
        ],
    )?;
    out.set_item("smooth", row.get_item("smooth")?.is_truthy()?)?;
    out.set_item(
        "elapsed",
        (end - row.get_item("created")?.extract::<f64>()?).max(0.) as u64,
    )?;
    out.set_item("steps", steps)?;
    let total = row.get_item("sequence_seconds")?;
    if total.is_truthy()? {
        let assembled = row.get_item("assembled_seconds")?;
        out.set_item("sequence_seconds", &total)?;
        out.set_item("assembled_seconds", &assembled)?;
        if active.contains(row.get_item("state")?)? {
            let progress = row.get_item("progress")?.extract::<i64>()?;
            let seconds = row.get_item("seconds")?.extract::<i64>()?;
            let done = assembled.extract::<i64>()?;
            let elapsed = 100 * i128::from(done) + i128::from(progress) * i128::from(seconds);
            let duration = total.extract::<i64>()?;
            if duration <= 0 {
                return Err(PyValueError::new_err("duration"));
            }
            out.set_item("media_id", row.py().None())?;
            out.set_item("seconds", total)?;
            out.set_item("progress", (elapsed / i128::from(duration)).min(99))?;
        }
    }
    Ok(out)
}

fn photo(meta: &Dict<'_>, report: &str) -> PyResult<()> {
    static REPORT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"^([1-9][0-9]{0,4})[×x]([1-9][0-9]{0,4}), ([0-9]{1,3}) шт\., seed ([0-9]{1,16})\.",
        )
        .unwrap()
    });
    if let Some(m) = REPORT.captures(report) {
        meta.set_item("size", format!("{}x{}", &m[1], &m[2]))?;
        if &m[3] == "1" {
            if let Some(seed) = m[4].parse::<u64>().ok().filter(|n| *n <= MAX_SEED) {
                meta.set_item("seed", seed)?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn mcp_photo_metadata<'py>(result: &Dict<'py>) -> PyResult<Dict<'py>> {
    let meta = match result.get_item("photo")?.filter(|v| !v.is_none()) {
        Some(value) => value.cast::<PyDict>()?.copy()?,
        None => PyDict::new(result.py()),
    };
    if let Some(text) = result.get_item("text")? {
        photo(&meta, &text.cast::<PyString>()?.to_string_lossy())?;
    }
    Ok(meta)
}

#[pyfunction]
pub fn mcp_photo_view<'py>(row: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let meta = decoded(row, "photo")?.cast_into::<PyDict>()?;
    let report = row.get_item("report")?;
    if report.is_truthy()? {
        photo(&meta, report.extract()?)?;
    }
    let mask = meta.get_item("mask_media_id")?;
    let tool = row.get_item("tool")?;
    let kind = if mask
        .as_ref()
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        "brush"
    } else {
        match tool.extract::<&str>()? {
            "image_edit" | "edit_image" => "edit",
            "upscale_image" => "upscale",
            _ => "generation",
        }
    };
    let step = fields(
        row,
        &["model", "prompt", "mcp_job_id", "created", "media_id"],
    )?;
    step.set_item("image_id", row.get_item("id")?)?;
    step.set_item("kind", kind)?;
    step.set_item("server", row.get_item("mcp_server")?)?;
    step.set_item("size", meta.call_method1("get", ("size", ""))?)?;
    step.set_item("seed", meta.get_item("seed")?)?;
    let (state, detail) = match row.get_item("status")?.extract::<&str>()? {
        "queued" => ("queued", "В очереди"),
        "waiting_gpu" => ("queued", "Ожидает GPU"),
        "running" => ("queued", "Генерирую"),
        "saving" => ("queued", "Сохраняю"),
        "cancelled" => ("cancelled", ""),
        _ => ("error", ""),
    };
    let out = step.copy()?;
    out.set_item("id", row.get_item("id")?)?;
    out.set_item("mcp_server", row.get_item("mcp_server")?)?;
    out.set_item("mcp_server_id", row.get_item("server_id")?)?;
    out.set_item("mcp_tool", tool)?;
    out.set_item(
        "state",
        if row.get_item("media_id")?.is_truthy()? {
            "done"
        } else {
            state
        },
    )?;
    out.set_item("detail", detail)?;
    if row.get_item("error")?.is_truthy()? {
        out.set_item("detail", row.get_item("error")?)?;
    }
    out.set_item("elapsed", 0)?;
    for k in ["strength", "source_media_id", "mask_media_id"] {
        out.set_item(k, meta.get_item(k)?)?;
    }
    out.set_item("steps", 1)?;
    out.set_item("chain", PyList::new(py, [step])?)?;
    Ok(out)
}

#[pyfunction]
pub fn mcp_video_view<'py>(
    row: &Value<'py>,
    steps: usize,
    now: f64,
    active: &Value<'py>,
    with_chain: bool,
) -> PyResult<Dict<'py>> {
    static REPORT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^([1-9][0-9]{0,4}[×x][1-9][0-9]{0,4}), ([0-9]{1,3}(?:\.[0-9]{1,3})?) с(?: \([^)]{1,40}\))?, seed ([0-9]{1,16})\.").unwrap()
    });
    let py = row.py();
    let meta = decoded(row, "video")?.cast_into::<PyDict>()?;
    let args = meta
        .get_item("arguments")?
        .unwrap_or_else(|| PyDict::new(py).into_any());
    let mut seed = meta
        .get_item("seed")?
        .or_else(|| at(&args, &["seed"]))
        .filter(|v| v.is_exact_instance_of::<PyInt>())
        .and_then(|v| v.extract::<u64>().ok())
        .filter(|n| *n <= MAX_SEED);
    let out = fields(
        row,
        &[
            "id",
            "mcp_job_id",
            "prompt",
            "model",
            "source_media_id",
            "media_id",
            "created",
        ],
    )?;
    for (target, key) in [
        ("mcp_server_id", "server_id"),
        ("mcp_server", "server"),
        ("mcp_tool", "tool"),
    ] {
        out.set_item(target, row.get_item(key)?)?;
    }
    for key in ["seconds", "quality", "smooth"] {
        out.set_item(key, at(&args, &[key]))?;
    }
    out.set_item("size", py.None())?;
    if let Some(m) = REPORT.captures(
        row.get_item("report")?
            .extract::<Option<&str>>()?
            .unwrap_or_default(),
    ) {
        out.set_item("size", m[1].replace('x', "×"))?;
        out.set_item("seconds", m[2].parse::<f64>().unwrap())?;
        if let Some(value) = m[3].parse::<u64>().ok().filter(|n| *n <= MAX_SEED) {
            seed = Some(value);
        }
    }
    let (status, detail) = if row.get_item("media_id")?.is_truthy()? {
        ("done", "Готово")
    } else {
        match row.get_item("status")?.extract::<&str>()? {
            "queued" => ("queued", "В очереди"),
            "waiting_gpu" => ("queued", "Ожидает GPU"),
            "running" => ("in_progress", "Генерирую"),
            "saving" => ("in_progress", "Сохраняю"),
            "cancelled" => ("cancelled", "Отменено"),
            _ => ("failed", "Ошибка"),
        }
    };
    let finished = if active.contains(status)? {
        Some(now)
    } else {
        meta.get_item("finished")?
            .filter(|v| !v.is_none())
            .map(|v| v.extract::<f64>())
            .transpose()?
    };
    let created = row.get_item("created")?.extract::<f64>()?;
    out.set_item("state", status)?;
    out.set_item("detail", detail)?;
    if row.get_item("error")?.is_truthy()? {
        out.set_item("detail", row.get_item("error")?)?;
    }
    out.set_item("progress", py.None())?;
    out.set_item(
        "prompt_source",
        row.get_item("prompt")?.is_truthy()?.then_some("given"),
    )?;
    out.set_item("elapsed", finished.map(|t| (t - created).max(0.) as u64))?;
    out.set_item("seed", seed)?;
    out.set_item("steps", steps)?;
    if with_chain {
        out.set_item("mcp_arguments", args)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn asked_prompt<'py>(row: &Value<'py>) -> PyResult<Value<'py>> {
    let empty = || PyString::new(row.py(), "").into_any();
    if row.get_item("chain")?.is_truthy()? {
        let chain = decoded(row, "chain")?;
        if chain.is_truthy()? {
            let last = chain.get_item(-1)?;
            if is(&last, &["kind"], "video") {
                return Ok(at(&last, &["prompt"])
                    .filter(|v| v.is_truthy().unwrap_or(false))
                    .unwrap_or_else(empty));
            }
        }
    }
    let origin = row.get_item("prompt_source")?;
    if origin.is_none() || origin.eq("given")? {
        row.get_item("prompt")
    } else {
        Ok(empty())
    }
}

#[pyfunction]
pub fn upscale_size(width: u32, height: u32, scale: f64, fast: bool) -> PyResult<String> {
    let w = (width as f64 * scale).round_ties_even() as u64;
    let h = (height as f64 * scale).round_ties_even() as u64;
    if w.max(h) > 4096 {
        return Err(PyValueError::new_err(
            "Результат должен быть не больше 4096 пикселей по длинной стороне",
        ));
    }
    if fast && u64::from(width) * u64::from(height) > 2_250_000 {
        return Err(PyValueError::new_err(
            "Для быстрого режима нужен исходник до 2,25 Мп",
        ));
    }
    Ok(format!("{w}x{h}"))
}
