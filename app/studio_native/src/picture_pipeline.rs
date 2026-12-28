//! Размеры, ориентация, маски и режимы кадров. Пиксельные операции выполняет Pillow без копирования в Rust.
use crate::creation::motion_prompt;
use crate::gallery::upscale_size;
use crate::gallery_tasks::fit_brush;
use crate::photo_delivery::picture_decode;
use crate::text::trim;
use crate::uploads::thumbnail_size;
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Value<'py> = Bound<'py, PyAny>;
type Size = (u32, u32);

fn size(image: &Value<'_>) -> PyResult<Size> {
    image.getattr("size")?.extract()
}

#[pyfunction]
pub(super) fn picture_normalize<'py>(
    image: &Value<'py>,
    max_pixels: u64,
    fit: bool,
    normal_pixels: u64,
    transpose: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let (width, height) = size(image)?;
    let format = image.getattr("format")?;
    let Some(draft) = picture_decode(
        format.extract()?,
        width,
        height,
        max_pixels,
        fit,
        normal_pixels,
    ) else {
        return Ok(None);
    };
    if draft {
        image.call_method1("draft", ("RGB", (2048, 2048)))?;
    }
    image.call_method0("load")?;
    let normalized = transpose
        .call1((image,))?
        .call_method1("convert", ("RGB",))?;
    if fit {
        let (w, h) = size(&normalized)?;
        normalized.call_method1("thumbnail", (thumbnail_size(w, h),))?;
    }
    normalized.getattr("info")?.call_method0("clear")?;
    Ok(Some(normalized))
}

#[pyfunction]
pub(super) fn picture_mask<'py>(
    image: &Value<'py>,
    source: &Value<'py>,
    image_size: &Value<'py>,
) -> PyResult<(Option<Value<'py>>, Option<&'static str>)> {
    if !image.getattr("format")?.eq("PNG")?
        || !image.getattr("size")?.eq(image_size.call1((source,))?)?
    {
        return Ok((
            None,
            Some("маска должна быть PNG того же размера, что исходное фото"),
        ));
    }
    let mask = image.call_method1("convert", ("L",))?;
    if mask.call_method0("getextrema")?.get_item(1)?.eq(0)? {
        return Ok((None, Some("выделите кистью область для изменения")));
    }
    mask.getattr("info")?.call_method0("clear")?;
    Ok((Some(mask), None))
}

#[pyfunction]
pub(super) fn picture_brush<'py>(
    image: &Value<'py>,
    target: Size,
    limit: u64,
    nearest: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let (width, height) = size(image)?;
    let format = image.getattr("format")?;
    if !fit_brush(format.extract()?, width, height, target, limit) {
        return Ok(None);
    }
    let gray = image.call_method1("convert", ("L",))?;
    Ok(Some(gray.call_method1("resize", (target, nearest))?))
}

#[pyfunction]
pub(super) fn picture_merge<'py>(
    original: &Value<'py>,
    result: &Value<'py>,
    selection: &Value<'py>,
    lanczos: &Value<'py>,
    composite: &Value<'py>,
) -> PyResult<Value<'py>> {
    let original = original.call_method1("convert", ("RGB",))?;
    let mut result = result.call_method1("convert", ("RGB",))?;
    let target = size(&original)?;
    if size(&result)? != target {
        result = result.call_method1("resize", (target, lanczos))?;
    }
    let mask = selection.call_method1("convert", ("L",))?;
    composite.call1((result, original, mask))
}

#[pyfunction]
pub(super) fn picture_thumbnail<'py>(image: &Value<'py>, side: u32) -> PyResult<Value<'py>> {
    image.call_method1("thumbnail", ((side, side),))?;
    if matches!(image.getattr("mode")?.extract::<&str>()?, "RGB" | "RGBA") {
        return Ok(image.clone());
    }
    let alpha = image.call_method0("getbands")?.contains("A")?
        || image.getattr("info")?.contains("transparency")?;
    image.call_method1("convert", (if alpha { "RGBA" } else { "RGB" },))
}

#[pyfunction]
pub(super) fn picture_upscale(
    size: Size,
    orientation: &Value<'_>,
    scale: f64,
    fast: bool,
) -> PyResult<String> {
    let rotate = matches!(orientation.extract::<i64>(), Ok(5..=8));
    let (w, h) = size;
    if rotate {
        upscale_size(h, w, scale, fast)
    } else {
        upscale_size(w, h, scale, fast)
    }
}

#[pyfunction]
pub(super) fn picture_result<'py>(
    image: &Value<'py>,
    types: &Bound<'py, PyDict>,
    limit: u64,
) -> PyResult<(Option<Value<'py>>, bool)> {
    if !types.contains(image.getattr("format")?)? {
        return Ok((None, false));
    }
    let (width, height) = size(image)?;
    if u64::from(width) * u64::from(height) > limit {
        return Ok((None, true));
    }
    image.call_method0("load")?;
    Ok((
        Some(types.as_any().get_item(image.getattr("format")?)?),
        false,
    ))
}

#[pyfunction]
pub(super) fn video_frame<'py>(
    source: &Value<'py>,
    orientation: &str,
    ops: &Value<'py>,
    blur: &Value<'py>,
) -> PyResult<Value<'py>> {
    let target: Size = match orientation {
        "portrait" => (720, 1280),
        "landscape" => (1280, 720),
        "square" => (1024, 1024),
        _ => return Err(PyKeyError::new_err(orientation.to_owned())),
    };
    let frame = ops
        .call_method1("fit", (source, target))?
        .call_method1("filter", (blur.call1((26,))?,))?;
    let fitted = ops.call_method1("contain", (source, target))?;
    let (w, h) = size(&fitted)?;
    let offset = (
        (i64::from(target.0) - i64::from(w)).div_euclid(2),
        (i64::from(target.1) - i64::from(h)).div_euclid(2),
    );
    frame.call_method1("paste", (fitted, offset))?;
    Ok(frame)
}

#[pyfunction]
pub(super) fn video_motion(
    frame: &Value<'_>,
    body: &Value<'_>,
    render: &Value<'_>,
) -> PyResult<String> {
    let raw = body.getattr("prompt")?;
    let prompt = trim(raw.extract()?);
    if !body.getattr("refine_motion")?.is_truthy()? {
        return Ok(prompt.to_owned());
    }
    let light = frame
        .call_method1("convert", ("L",))?
        .call_method1("resize", ((1, 1),))?
        .call_method1("getpixel", ((0, 0),))?;
    let (width, height) = size(frame)?;
    motion_prompt(
        prompt,
        width,
        height,
        light.extract()?,
        body.getattr("seconds")?.extract()?,
        render,
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(picture_normalize, m)?)?;
    m.add_function(wrap_pyfunction!(picture_mask, m)?)?;
    m.add_function(wrap_pyfunction!(picture_brush, m)?)?;
    m.add_function(wrap_pyfunction!(picture_merge, m)?)?;
    m.add_function(wrap_pyfunction!(picture_thumbnail, m)?)?;
    m.add_function(wrap_pyfunction!(picture_upscale, m)?)?;
    m.add_function(wrap_pyfunction!(picture_result, m)?)?;
    m.add_function(wrap_pyfunction!(video_frame, m)?)?;
    m.add_function(wrap_pyfunction!(video_motion, m)?)?;
    Ok(())
}
