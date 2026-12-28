//! Ресурсы PDF, растры OCR и размещение изображения под текстовым слоем.
use crate::{layout::num, scans::dark_scan};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;

fn inspect_images(
    resources: &Bound<'_, PyAny>,
    depth: u32,
    objects: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    if resources.is_none() {
        return Ok(false);
    }
    let entries = if objects.is_none() {
        let refs = resources
            .call_method0("get_object")?
            .call_method1("get", ("/XObject",))?;
        if refs.is_none() {
            return Ok(false);
        }
        refs.call_method0("get_object")?.call_method0("values")?
    } else {
        objects.call1((resources,))?
    };
    for obj in entries.try_iter()? {
        let obj = if objects.is_none() {
            obj?.call_method0("get_object")?
        } else {
            obj?
        };
        let subtype = obj.call_method1("get", ("/Subtype",))?;
        if subtype.eq("/Image")? {
            return Ok(true);
        }
        if subtype.eq("/Form")? && depth < 3 {
            let nested = obj.call_method1("get", ("/Resources",))?;
            if inspect_images(&nested, depth + 1, objects)? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn pdf_has_image(
    resources: &Bound<'_, PyAny>,
    depth: u32,
    objects: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    match inspect_images(resources, depth, objects) {
        // Если pypdf не смог прочитать ресурсы, всё равно пробуем распознавание.
        Err(e) if e.is_instance_of::<PyException>(resources.py()) => Ok(true),
        result => result,
    }
}

#[pyfunction]
pub fn scan_scale(size: (f64, f64), dpi: f64, maximum: f64) -> f64 {
    let (w, h) = size;
    (dpi / 72.).min(maximum / w.max(h).max(1.))
}

#[pyfunction]
pub fn scan_photo_status(
    fmt: Option<&str>,
    size: (u64, u64),
    formats: Vec<String>,
    limit: u64,
) -> Option<u16> {
    let (w, h) = size;
    if !fmt.is_some_and(|s| formats.iter().any(|f| f == s)) {
        Some(415)
    } else if w as u128 * h as u128 > limit as u128 {
        Some(413)
    } else {
        None
    }
}

#[pyfunction]
pub fn scan_mask(
    size: (u32, u32),
    deskew: bool,
    histogram: &Bound<'_, PyAny>,
) -> PyResult<Option<(bool, Vec<u16>)>> {
    let (w, h) = size;
    if w.min(h) < if deskew { 180 } else { 100 } {
        return Ok(None);
    }
    let invert = dark_scan(histogram.call0()?.extract()?);
    let mut table = vec![255; 256];
    table[..18].fill(0);
    Ok(Some((invert, table)))
}

#[pyfunction]
pub fn heading_crop(size: (u32, u32)) -> (u32, u32, u32, u32) {
    let (w, h) = size;
    (0, 0, w, (h / 3).max(1))
}

#[pyfunction]
pub fn heading_size(size: (u32, u32), extrema: (u8, u8), maximum: f64) -> Option<(u32, u32)> {
    let (w, h) = size;
    let (low, high) = extrema;
    if high.saturating_sub(low) < 12 {
        return None;
    }
    let scale = (maximum / f64::from(w.max(h))).min(2.);
    let resize = |v| ((f64::from(v) * scale).round_ties_even() as u32).max(1);
    Some((resize(w), resize(h)))
}

#[pyfunction]
pub fn pdf_picture_mode(indexed: bool, image: bool, sized: bool) -> &'static str {
    if indexed {
        "source"
    } else if !image {
        "blank"
    } else if sized {
        "flate"
    } else {
        "jpeg"
    }
}

#[pyfunction]
pub fn pdf_picture(w: f64, h: f64, side: f64, size: Option<(f64, f64)>) -> (f64, f64, String) {
    let (width, height) = size.unwrap_or_else(|| {
        let scale = side / w.max(h);
        (w * scale, h * scale)
    });
    let draw = format!(
        "q {} 0 0 {} 0 0 cm /StudioPage Do Q\n",
        num(width),
        num(height)
    );
    (width, height, draw)
}
