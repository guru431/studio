//! Параметры запроса, стадии серии и освобождение слотов галереи.
use crate::binary::base64_text;
use crate::gallery_tasks::photo_support;
use crate::photo::{photo_description, photo_slots};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn picture_decode(
    format_: Option<&str>,
    width: u32,
    height: u32,
    max_pixels: u64,
    fit: bool,
    normal_pixels: u64,
) -> Option<bool> {
    let pixels = u64::from(width) * u64::from(height);
    if pixels > max_pixels || !matches!(format_, Some("PNG" | "JPEG" | "WEBP" | "BMP")) {
        return None;
    }
    Some(fit && format_ == Some("JPEG") && pixels > normal_pixels)
}

#[pyfunction]
pub fn photo_active<'py>(
    jobs: &Value<'py>,
    uid: &Value<'py>,
    terminal: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    for job in jobs.try_iter()? {
        let job = job?;
        if job.getattr("user_id")?.eq(uid)? && !terminal.contains(job.getattr("state")?)? {
            return Ok(Some(job));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn photo_busy<'py>(job: &Value<'py>) -> PyResult<Dict<'py>> {
    let message = if job.getattr("state")?.eq("cancelling")? {
        "предыдущее задание отменяется — дождитесь освобождения карты"
    } else {
        "предыдущее задание ещё выполняется"
    };
    Ok(
        obj!(job.py(),"code"=>"busy","message"=>message,"id"=>job.getattr("id")?,"kind"=>job.getattr("kind")?),
    )
}

#[pyfunction]
pub fn photo_validation(
    body: &Value<'_>,
    uploaded: bool,
    limit: usize,
) -> PyResult<Option<&'static str>> {
    let series = body.getattr("series")?;
    if !series.is_none() {
        if series.getattr("count")?.gt(limit)? {
            return Ok(Some("В серии больше вариантов, чем разрешено на сервере"));
        }
        if uploaded || !body.getattr("mask_media_id")?.is_none() {
            return Ok(Some(
                "серия — без кисти: правка по маске — только одиночная",
            ));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn photo_model<'py>(
    kind: &str,
    option: &Dict<'py>,
    mask: bool,
    upscale: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if mask && !photo_support(kind, option, "mask")? {
        return Ok(Some(
            obj!(option.py(),"code"=>"brush","message"=>"выбранная модель не поддерживает правку кистью"),
        ));
    }
    let format = option.call_method1("get", ("format",))?;
    if format.eq("description")? || upscale.contains(format)? {
        return Ok(Some(
            obj!(option.py(),"code"=>"model","message"=>"выбранная модель не предназначена для генерации фото"),
        ));
    }
    Ok(None)
}

#[pyfunction]
pub fn photo_release<'py>(models: &Dict<'py>) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = models.py();
    let targets = PyList::empty(py);
    let labels = PyDict::new(py);
    for (slot, name) in photo_slots(models)? {
        targets.append((name, slot, false))?;
    }
    for (name, option) in models {
        if option.call_method1("get", ("format",))?.eq("description")? {
            targets.append((name, "", true))?;
        }
    }
    for target in &targets {
        let name = target.get_item(0)?;
        let label = models
            .as_any()
            .get_item(&name)?
            .call_method1("get", ("label",))?;
        labels.set_item(&name, if label.is_truthy()? { &label } else { &name })?;
    }
    Ok((targets, labels))
}

#[pyfunction]
pub fn photo_released<'py>(status: u16, message: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = message.py();
    let (state, label) = match status {
        200 => ("released", PyString::new(py, "освобождена").into_any()),
        409 if !message.is_truthy()? => ("busy", PyString::new(py, "занята генерацией").into_any()),
        409 => ("busy", message.clone()),
        _ => ("error", message.clone()),
    };
    Ok(obj!(py,"state"=>state,"message"=>label))
}

#[pyfunction]
pub fn photo_transport<'py>(
    payload: &Value<'py>,
    image: &Value<'py>,
    scale: &Value<'py>,
    mode: &Value<'py>,
) -> PyResult<(&'static str, Dict<'py>)> {
    let py = payload.py();
    if !scale.is_none() {
        if mode.is_none() {
            return Err(PyValueError::new_err(
                "для модели не настроен режим улучшения фото",
            ));
        }
        let data = obj!(py,"mode"=>mode,"scale"=>scale.str()?);
        let files = obj!(py,"image"=>("input",image,"application/octet-stream"));
        Ok(("/images/upscales", obj!(py,"data"=>data,"files"=>files)))
    } else if !image.is_none() {
        let files = obj!(py,"image"=>("input.png",image,"image/png"));
        Ok(("/images/edits", obj!(py,"data"=>payload,"files"=>files)))
    } else {
        Ok(("/images/generations", obj!(py,"json"=>payload)))
    }
}

#[pyfunction]
pub fn photo_text_request<'py>(
    job: &Value<'py>,
    description: &str,
    translation: &str,
    tokens: usize,
) -> PyResult<Dict<'py>> {
    let encoded = if job.getattr("kind")?.eq("translation")? {
        None
    } else {
        Some(base64_text(&job.getattr("image")?)?)
    };
    photo_description(
        job.py(),
        job.getattr("gateway_model")?.extract()?,
        job.getattr("prompt")?.extract()?,
        encoded.as_ref().map(|s| s.as_bytes()),
        description,
        translation,
        tokens,
    )
}

#[pyfunction]
pub fn photo_begin(
    job: &Value<'_>,
    index: usize,
    now: f64,
    resumed: &str,
    working: &str,
) -> PyResult<&'static str> {
    let state = job.getattr("state")?;
    if state.eq("queued")? {
        job.setattr("state", "working")?;
        job.setattr("started", now)?;
        job.setattr(
            "detail",
            if job.getattr("resumed")?.is_truthy()? {
                resumed
            } else {
                working
            },
        )?;
        return Ok("start");
    }
    if index == 0 && (state.eq("working")? || state.eq("cancelling")?) {
        Ok("continue")
    } else {
        Ok("skip")
    }
}

#[pyfunction]
pub fn photo_stopped(
    job: &Value<'_>,
    kinds: &Value<'_>,
    interrupted: &str,
    restarting: &str,
) -> PyResult<()> {
    job.setattr("description", job.py().None())?;
    if kinds.contains(job.getattr("kind")?)? {
        job.setattr("state", "cancelled")?;
        job.setattr("detail", "отменено остановкой студии")
    } else {
        let stop =
            job.getattr("resumed")?.is_truthy()? || job.getattr("state")?.eq("cancelling")?;
        job.setattr("state", "error")?;
        job.setattr("detail", if stop { interrupted } else { restarting })
    }
}

#[pyfunction]
pub fn photo_settle(job: &Value<'_>, state: &str, detail: &str, seed: &Value<'_>) -> PyResult<()> {
    job.setattr("detail", detail)?;
    if !seed.is_none() {
        job.setattr("seed", seed)?;
    }
    job.setattr("state", state)
}

#[pyfunction]
pub fn photo_finished(job: &Value<'_>, now: f64) -> PyResult<()> {
    let py = job.py();
    job.setattr("image", py.None())?;
    job.setattr("mask", py.None())?;
    job.setattr("prompt", "")?;
    job.setattr("finished_at", now)
}

#[pyfunction]
pub fn video_sequence(body: &Value<'_>, option: &Dict<'_>) -> PyResult<()> {
    let sequence = body.getattr("sequence_seconds")?;
    if sequence.is_truthy()? {
        body.setattr("seconds", 5)?;
        if let Some(fixed) = option.get_item("fixed_seconds")? {
            if fixed.is_truthy()? && (!fixed.eq(5)? || sequence.extract::<u32>()? % 5 != 0) {
                return Err(PyValueError::new_err(
                    "Модель не поддерживает выбранную длину серии",
                ));
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn video_refusal<'py>(code: u16, message: &Value<'py>) -> PyResult<(u16, Dict<'py>)> {
    let py = message.py();
    let message = if code == 429 {
        let text = if message.is_truthy()? {
            message.extract::<&str>()?
        } else {
            "код 429"
        };
        PyString::new(
            py,
            &format!("очередь роликов полна — дождитесь готовых: {text}"),
        )
        .into_any()
    } else {
        message.clone()
    };
    let status = if matches!(code, 400 | 409 | 429 | 503 | 504) {
        code
    } else {
        502
    };
    Ok((status, obj!(py,"code"=>"gateway","message"=>message)))
}
