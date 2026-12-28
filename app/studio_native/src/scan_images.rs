//! Подготовка страницы для распознавания и запись растра в PDF.
use crate::page_images::{heading_crop, heading_size};
use crate::raster::{deskew_angle, scan_glyphs};
use crate::scan_review::{scan_ink, scan_levels, scan_rgb};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub(crate) fn scan_png<'py>(image: &Value<'py>) -> PyResult<Value<'py>> {
    image.getattr("info")?.call_method0("clear")?;
    let out = image.py().import("io")?.call_method0("BytesIO")?;
    image.call_method1("save", (&out, "PNG"))?;
    out.call_method0("getvalue")
}

#[pyfunction]
pub(super) fn scan_thumbnail<'py>(image: &Value<'py>, side: usize) -> PyResult<Value<'py>> {
    image.call_method1("thumbnail", ((side, side),))?;
    scan_png(image)
}

#[pyfunction]
pub(super) fn scan_empty(gray: &Value<'_>, threshold: f64) -> PyResult<bool> {
    crate::scans::blank_histogram(
        gray.call_method0("histogram")?.extract()?,
        threshold,
        || {
            gray.call_method1("reduce", (2,))?
                .call_method0("histogram")?
                .extract()
        },
    )
}

fn filter<'py>(py: Python<'py>, name: &str) -> PyResult<Value<'py>> {
    py.import("PIL.Image")?.getattr("Resampling")?.getattr(name)
}

// Маска остаётся в Rust от локального контраста до подсчёта строк или выбора угла.
fn mask(gray: &Value<'_>, deskew: bool) -> PyResult<(Option<Vec<u8>>, usize, usize)> {
    let py = gray.py();
    let side = if deskew { 640 } else { 1100 };
    gray.call_method1("thumbnail", ((side, side), filter(py, "LANCZOS")?))?;
    let (w, h) = gray.getattr("size")?.extract()?;
    let pixels = gray.call_method0("tobytes")?;
    Ok((scan_ink(py, pixels.extract()?, (w, h), deskew)?, w, h))
}

#[pyfunction]
pub(super) fn scan_estimate(gray: &Value<'_>) -> PyResult<usize> {
    let (data, w, h) = mask(gray, false)?;
    match data {
        Some(ink) => scan_glyphs(gray.py(), &ink, w, h),
        None => Ok(0),
    }
}

#[pyfunction]
pub(super) fn scan_straighten<'py>(
    image: &Value<'py>,
    original: &Value<'py>,
    side: usize,
) -> PyResult<Value<'py>> {
    let py = image.py();
    let (data, w, h) = mask(&image.call_method1("convert", ("L",))?, true)?;
    let Some(ink) = data else {
        return Ok(original.clone());
    };
    let angle = deskew_angle(py, &ink, w, h)?;
    if angle == 0. {
        return Ok(original.clone());
    }
    let opts = obj!(py, "resample"=>filter(py, "BICUBIC")?, "expand"=>true, "fillcolor"=>"white");
    let level = image.call_method("rotate", (angle,), Some(&opts))?;
    level.call_method1("thumbnail", ((side, side), filter(py, "LANCZOS")?))?;
    scan_png(&level)
}

#[pyfunction]
pub(super) fn scan_heading_image<'py>(
    image: &Value<'py>,
    maximum: f64,
) -> PyResult<Option<Value<'py>>> {
    let top = image.call_method1("crop", (heading_crop(image.getattr("size")?.extract()?),))?;
    let current = top.getattr("size")?.extract()?;
    let extrema = top
        .call_method1("convert", ("L",))?
        .call_method0("getextrema")?
        .extract()?;
    let Some(size) = heading_size(current, extrema, maximum) else {
        return Ok(None);
    };
    let result = if size == current {
        top
    } else {
        top.call_method1("resize", (size, filter(image.py(), "LANCZOS")?))?
    };
    scan_png(&result).map(Some)
}

#[pyfunction]
pub(super) fn scan_variant<'py>(gray: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    scan_levels(gray)?.as_ref().map(scan_png).transpose()
}

#[pyfunction]
fn scan_raster<'py>(
    image: &Value<'py>,
    flate: bool,
    quality: u8,
) -> PyResult<(Value<'py>, usize, usize)> {
    let (rgb, data) = if flate {
        let rgb = image.call_method1("convert", ("RGB",))?;
        let data = rgb.call_method0("tobytes")?;
        (rgb, data)
    } else {
        let rgb = scan_rgb(image, None)?;
        let out = image.py().import("io")?.call_method0("BytesIO")?;
        rgb.call_method(
            "save",
            (&out, "JPEG"),
            Some(&obj!(image.py(), "quality"=>quality)),
        )?;
        (rgb, out.call_method0("getvalue")?)
    };
    Ok((
        data,
        rgb.getattr("width")?.extract()?,
        rgb.getattr("height")?.extract()?,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_png, m)?)?;
    m.add_function(wrap_pyfunction!(scan_thumbnail, m)?)?;
    m.add_function(wrap_pyfunction!(scan_empty, m)?)?;
    m.add_function(wrap_pyfunction!(scan_estimate, m)?)?;
    m.add_function(wrap_pyfunction!(scan_straighten, m)?)?;
    m.add_function(wrap_pyfunction!(scan_heading_image, m)?)?;
    m.add_function(wrap_pyfunction!(scan_variant, m)?)?;
    m.add_function(wrap_pyfunction!(scan_raster, m)?)?;
    Ok(())
}
