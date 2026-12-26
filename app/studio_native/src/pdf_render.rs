//! Развороты, масштаб перевода, параметры вывода и сжатия PDF.
use crate::phrases::compact;
use pyo3::exceptions::{PyKeyError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Rect = (f64, f64, f64, f64);
type Placement = (f64, f64, f64, f64, f64, f64, String);

#[pyfunction]
pub fn pdf_translation_scale(size: (f64, f64), pixels: f64) -> PyResult<(f64, f64)> {
    let (w, h) = size;
    let side = w.max(h);
    if side == 0. {
        return Err(PyZeroDivisionError::new_err("division by zero"));
    }
    let scale = (1800. / side).min(1.7);
    let total = pixels + w * h * (scale * scale);
    if total > 90_000_000. {
        return Err(PyValueError::new_err(
            "для перевода с макетом разделите PDF на части",
        ));
    }
    Ok((scale, total))
}

#[pyfunction]
pub fn pdf_translation_rect(
    rect: Rect,
    replacement: &str,
    measure: &Value<'_>,
) -> PyResult<Placement> {
    let (left, bottom, right, top) = rect;
    let text = compact(replacement);
    let width = measure.call1((&text, "Studio", 1))?.extract::<f64>()?;
    let size = (top - bottom).min((right - left) / width.max(0.1));
    let baseline = bottom + (top - bottom - size) / 2. + size * 0.2;
    Ok((
        left,
        bottom,
        right - left,
        top - bottom,
        size,
        baseline,
        text,
    ))
}

#[pyfunction]
pub fn spread_boxes(crop: Rect) -> ((f64, f64), [Rect; 2]) {
    let (x0, y0, x1, y1) = crop;
    let mid = (x0 + x1) / 2.;
    ((mid - x0, y1 - y0), [(x0, y0, mid, y1), (mid, y0, x1, y1)])
}

#[pyfunction]
pub fn spread_crop(size: (usize, usize), right: bool) -> (usize, usize, usize, usize) {
    let (w, h) = size;
    if right {
        (w / 2, 0, w, h)
    } else {
        (0, 0, w / 2, h)
    }
}

#[pyfunction]
pub fn pdf_details<'py>(
    width: f64,
    height: f64,
    metadata: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = metadata.py();
    let selected = PyDict::new(py);
    if metadata.is_truthy()? {
        for pair in metadata.call_method0("items")?.try_iter()? {
            let pair = pair?;
            let value = pair.get_item(1)?;
            if value.is_instance_of::<PyString>() {
                selected.set_item(
                    pair.get_item(0)?,
                    value
                        .extract::<&str>()?
                        .chars()
                        .take(500)
                        .collect::<String>(),
                )?;
            }
        }
    }
    let mm = |pt| PyFloat::new(py, pt * 25.4 / 72.).call_method1("__round__", (1,));
    Ok(obj!(py, "width_mm"=>mm(width)?,"height_mm"=>mm(height)?,"metadata"=>selected))
}

#[pyfunction]
pub fn pdf_compress(pages: &Value<'_>, quality: &str, resample: &Value<'_>) -> PyResult<()> {
    let py = pages.py();
    let seen = PySet::empty(py)?;
    for page in pages.try_iter()? {
        let page = page?;
        page.call_method0("compress_content_streams")?;
        let (side, jpeg) = match quality {
            "lossless" => continue,
            "screen" => (1024, 55),
            "ebook" => (1600, 72),
            "printer" => (2400, 85),
            "prepress" => (3600, 93),
            _ => return Err(PyKeyError::new_err(quality.to_owned())),
        };
        for picture in page.getattr("images")?.try_iter()? {
            let picture = picture?;
            let reference = picture.getattr("indirect_reference")?;
            if !reference.is_truthy()? {
                continue;
            }
            let key = reference.getattr("idnum")?;
            if seen.contains(&key)? {
                continue;
            }
            let object = reference.call_method0("get_object")?;
            if object.contains("/SMask")? || object.contains("/Mask")? {
                continue;
            }
            seen.add(key)?;
            let image = picture.getattr("image")?;
            if image.is_truthy()?
                && matches!(image.getattr("mode")?.extract::<&str>()?, "RGB" | "L")
                && picture.getattr("data")?.len()? > 32768
            {
                let reduced = image.call_method0("copy")?;
                reduced.call_method1("thumbnail", ((side, side), resample))?;
                picture.call_method("replace", (reduced,), Some(&obj!(py,"quality"=>jpeg)))?;
            }
        }
    }
    Ok(())
}
