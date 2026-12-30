//! Маска локального контраста, повторное чтение страницы и проверка заголовка.
use crate::ocr::{extends_ocr, ocr_heading};
use crate::scan_jobs::scan_short;
use crate::scan_pipeline::scan_attempt;
use crate::scans::{dark_scan, scan_contrast};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;

// Скользящее среднее радиуса 7, как в BoxBlur(7). Два прохода, каждый с
// округлением до байта и продолжением крайнего пикселя за границы растра.
fn ink(pixels: &[u8], w: usize, h: usize) -> Vec<u8> {
    let mut hist = vec![0u64; 256];
    for &p in pixels {
        hist[p as usize] += 1;
    }
    let flip = if dark_scan(hist) { 255 } else { 0 };
    let mut temp = vec![0u8; pixels.len()];
    for (row, dst) in pixels.chunks_exact(w).zip(temp.chunks_exact_mut(w)) {
        let gray = |x: usize| (row[x] ^ flip) as u16;
        let mut sum = 7 * gray(0) + (0..8).map(gray).sum::<u16>();
        for (x, v) in dst.iter_mut().enumerate() {
            *v = ((sum + 7) / 15) as u8;
            sum += gray((x + 8).min(w - 1));
            sum -= gray(x.saturating_sub(7));
        }
    }
    let mut columns = vec![0u16; w];
    for y in 0..8 {
        for (x, s) in columns.iter_mut().enumerate() {
            *s += temp[y * w + x] as u16 * if y == 0 { 8 } else { 1 };
        }
    }
    let mut mask = vec![0; pixels.len()];
    for y in 0..h {
        let bottom = (y + 8).min(h - 1) * w;
        let top = y.saturating_sub(7) * w;
        for (x, s) in columns.iter_mut().enumerate() {
            let at = y * w + x;
            let diff = ((*s + 7) / 15).saturating_sub((pixels[at] ^ flip) as u16);
            mask[at] = if diff >= 18 { 255 } else { 0 };
            *s += temp[bottom + x] as u16;
            *s -= temp[top + x] as u16;
        }
    }
    mask
}

#[pyfunction]
pub(crate) fn scan_ink(
    py: Python<'_>,
    pixels: &[u8],
    size: (usize, usize),
    deskew: bool,
) -> PyResult<Option<Vec<u8>>> {
    let (w, h) = size;
    let (min, max) = if deskew { (180, 640) } else { (100, 1100) };
    if w.min(h) == 0 || w.max(h) > max || pixels.len() != w * h {
        return Err(PyValueError::new_err("mask"));
    }
    Ok((w.min(h) >= min).then(|| py.detach(|| ink(pixels, w, h))))
}

#[pyfunction]
pub(crate) fn scan_levels<'py>(gray: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let (lo, hi) = gray.call_method0("getextrema")?.extract::<(i32, i32)>()?;
    let Some(invert) = scan_contrast(gray.call_method0("histogram")?.extract()?, lo, hi) else {
        return Ok(None);
    };
    let start = if invert { 255 - hi } else { lo };
    let scale = 255. / (hi - lo) as f64;
    let offset = -(start as f64) * scale;
    let table = (0..=255)
        .map(|p| {
            let v = if invert { 255 - p } else { p };
            (v as f64 * scale + offset) as u8 as u16
        })
        .collect::<Vec<_>>();
    Ok(Some(
        gray.call_method1("point", (table,))?
            .call_method1("convert", ("RGB",))?,
    ))
}

#[pyfunction]
pub(crate) fn scan_rgb<'py>(image: &Value<'py>, maximum: Option<usize>) -> PyResult<Value<'py>> {
    let py = image.py();
    if let Some(side) = maximum {
        if image.getattr("format")?.eq("JPEG")? {
            image.call_method1("draft", ("RGB", (side, side)))?;
        }
        image.call_method0("load")?;
    }
    let image = py
        .import("PIL.ImageOps")?
        .call_method1("exif_transpose", (image,))?;
    if image.call_method0("getbands")?.contains("A")?
        || image.getattr("info")?.contains("transparency")?
    {
        let rgba = image.call_method1("convert", ("RGBA",))?;
        let rgb = py
            .import("PIL.Image")?
            .call_method1("new", ("RGB", rgba.getattr("size")?, "white"))?;
        let alpha = rgba.call_method1("getchannel", ("A",))?;
        rgb.call_method("paste", (rgba,), Some(&obj!(py,"mask"=>alpha)))?;
        return Ok(rgb);
    }
    image.call_method1("convert", ("RGB",))
}

#[pyfunction]
pub(crate) fn scan_wait(
    waited: Option<(f64, f64)>,
    now: f64,
    holding: bool,
    maximum: u64,
) -> PyResult<(f64, f64)> {
    let (shown, counted) = waited.unwrap_or((now, now));
    let counted = if holding { now } else { counted };
    if now - counted >= maximum as f64 {
        return Err(PyValueError::new_err(format!(
            "карта занята дольше {} минут — попробуйте позже",
            maximum / 60
        )));
    }
    Ok((shown, counted))
}

#[pyclass(module = "studio_native._core")]
pub(super) struct ScanReview {
    #[pyo3(get)]
    retries: usize,
    minimum: usize,
    warnings: (String, String),
    short: bool,
    check_heading: bool,
    #[pyo3(get)]
    fresh: HashSet<i64>,
}

#[pymethods]
impl ScanReview {
    #[new]
    pub(super) fn new(retries: usize, minimum: usize, warnings: (String, String)) -> Self {
        Self {
            retries,
            minimum,
            warnings,
            short: false,
            check_heading: true,
            fresh: HashSet::new(),
        }
    }

    fn suspicious(
        &mut self,
        py: Python<'_>,
        original: &str,
        failure: &Value<'_>,
        glyphs: usize,
    ) -> PyResult<bool> {
        self.short = scan_short(py, original, glyphs, self.minimum)?;
        Ok(self.retries > 0 && (failure.is_truthy()? || self.short))
    }

    fn retry(&mut self, variant: bool, compact: bool, glyphs: usize) -> bool {
        if self.retries > 0 && (variant || (!compact && glyphs >= self.minimum)) {
            self.retries -= 1;
            return true;
        }
        false
    }

    fn reconsider<'py>(
        &mut self,
        png: &Value<'py>,
        text: &str,
        failure: &Value<'py>,
        compact: bool,
        render: &Value<'py>,
    ) -> PyResult<(usize, Option<Value<'py>>)> {
        let glyphs = render.call_method1("estimate_glyphs", (png,))?.extract()?;
        if self.suspicious(png.py(), text, failure, glyphs)? {
            let variant = render.call_method1("contrast_variant", (png,))?;
            if self.retry(!variant.is_none(), compact, glyphs) {
                let retry = if variant.is_truthy()? {
                    variant
                } else {
                    png.clone()
                };
                return Ok((glyphs, Some(retry)));
            }
        }
        Ok((glyphs, None))
    }

    fn choose(
        &mut self,
        py: Python<'_>,
        original: &str,
        failure: &Value<'_>,
        candidate: Option<&str>,
        glyphs: usize,
    ) -> PyResult<(Option<String>, Option<String>)> {
        let mut selected = original;
        let none = py.None().into_bound(py);
        let mut error = failure;
        if let Some(new) = candidate {
            if original.is_empty() || extends_ocr(py, original, new)? {
                selected = new;
                error = &none;
                self.short = scan_short(py, new, glyphs, self.minimum)?;
            }
        }
        if let Some((text, why, _)) = scan_attempt(
            Some(selected.to_owned()),
            error,
            self.short,
            self.retries,
            self.warnings.clone(),
        )? {
            return Ok((text, Some(why)));
        }
        Ok((Some(selected.to_owned()), None))
    }

    fn heading<'a>(&mut self, text: Option<&'a str>) -> Option<(usize, &'a str)> {
        if !self.check_heading {
            return None;
        }
        let result = ocr_heading(text?)?;
        self.check_heading = false;
        Some(result)
    }

    pub(super) fn page(
        &mut self,
        n: i64,
        text: Option<String>,
        warning: &Value<'_>,
        corrected: Option<String>,
    ) -> PyResult<(&'static str, Option<String>, Option<String>)> {
        let (text, original) = if corrected.is_some() && corrected != text {
            (corrected, text)
        } else {
            (text, None)
        };
        if text.as_ref().is_some_and(|s| !s.is_empty()) && warning.is_truthy()? {
            self.fresh.insert(n);
        }
        Ok((
            if text.is_none() { "failed" } else { "done" },
            text,
            original,
        ))
    }
}

#[pyfunction]
pub(super) fn scan_external(
    external: &Bound<'_, PyDict>,
    releasing: &Bound<'_, PyDict>,
    uid: i64,
    key: &Value<'_>,
) -> PyResult<bool> {
    for (k, v) in external.iter().chain(releasing.iter()) {
        if v.eq(uid)? && !k.eq(key)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn scan_repeat_files<'py>(
    source: &Value<'py>,
    pages: &Value<'py>,
) -> PyResult<(Vec<Value<'py>>, Vec<Value<'py>>)> {
    let mut files = Vec::new();
    let mut media = Vec::new();
    if source.is_truthy()? {
        files.push(source.clone())
    }
    for page in pages.try_iter()? {
        let p = page?;
        let id = p.get_item("media_id")?;
        if !source.is_truthy()? && p.get_item("state")?.eq("waiting")? {
            files.push(id.clone())
        }
        media.push(id);
    }
    Ok((files, media))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_ink, m)?)?;
    m.add_function(wrap_pyfunction!(scan_levels, m)?)?;
    m.add_function(wrap_pyfunction!(scan_rgb, m)?)?;
    m.add_function(wrap_pyfunction!(scan_wait, m)?)?;
    m.add_function(wrap_pyfunction!(scan_external, m)?)?;
    m.add_function(wrap_pyfunction!(scan_repeat_files, m)?)?;
    m.add_class::<ScanReview>()?;
    Ok(())
}
