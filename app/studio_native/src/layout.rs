//! Координаты распознанных строк, группировка и невидимый текст PDF.
use crate::phrases::compact;
use crate::text::{decimal, lines, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;
use std::collections::HashMap;
use std::fmt::Write;
use std::sync::LazyLock;

type Rect<T> = (T, T, T, T);
type Line<T> = (String, Rect<T>);

#[pyfunction]
pub fn spot_lines(text: &str, scale: u32) -> Vec<Line<u32>> {
    static BOX: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\(\d+,\d+\)(?:,\(\d+,\d+\))+").unwrap());
    static POINT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\((\d+),(\d+)\)").unwrap());
    let mut pos = 0;
    let mut rows = vec![];
    for m in BOX.find_iter(text) {
        let s = trim(&text[pos..m.start()]);
        pos = m.end();
        if s.is_empty() {
            continue;
        }
        let mut b = (scale, scale, 0, 0);
        let clamp = |v: &str| decimal(v).unwrap_or(u64::MAX).min(scale.into()) as u32;
        for c in POINT.captures_iter(m.as_str()) {
            let (x, y) = (clamp(&c[1]), clamp(&c[2]));
            b = (b.0.min(x), b.1.min(y), b.2.max(x), b.3.max(y));
        }
        rows.push((s.to_owned(), b));
    }
    rows
}

#[pyfunction]
pub fn spot_blocks(rows: Vec<Line<i32>>, gap: f64, heights: f64) -> Vec<Line<i32>> {
    let mut blocks: Vec<(String, Rect<i32>, Rect<i32>)> = vec![];
    for (s, b) in rows {
        let fits = |last: Rect<i32>| {
            let h = b.3 as f64 - b.1 as f64;
            let lh = last.3 as f64 - last.1 as f64;
            last.1 < b.1
                && b.1 as f64 - last.3 as f64 <= gap * h
                && b.0 < last.2
                && last.0 < b.2
                && h.max(lh) <= heights * h.min(lh)
        };
        if let Some((text, rect, last)) = blocks.iter_mut().rev().find(|t| fits(t.2)) {
            if text.ends_with('-') && s.starts_with(char::is_lowercase) {
                text.pop();
            } else {
                text.push(' ');
            }
            text.push_str(&s);
            *rect = (
                rect.0.min(b.0),
                rect.1.min(b.1),
                rect.2.max(b.2),
                rect.3.max(b.3),
            );
            *last = b;
        } else {
            blocks.push((s, b, b));
        }
    }
    blocks.into_iter().map(|(s, b, _)| (s, b)).collect()
}

#[pyfunction]
pub fn pdf_flow(text: &str, scale: f64, top: f64, step: f64, width: f64) -> Vec<Line<f64>> {
    let rows: Vec<_> = lines(text).map(compact).filter(|s| !s.is_empty()).collect();
    let step = step.min((scale - 2. * top) / rows.len().max(1) as f64);
    rows.into_iter()
        .enumerate()
        .map(|(i, s)| {
            let right = (scale - top).min(top + width * s.chars().count() as f64);
            (
                s,
                (
                    top,
                    top + i as f64 * step,
                    right,
                    top + (i + 1) as f64 * step,
                ),
            )
        })
        .collect()
}

pub(crate) fn num(v: f64) -> String {
    format!("{v:.2}")
        .trim_end_matches('0')
        .trim_end_matches('.')
        .to_owned()
}

#[pyclass(module = "studio_native._core")]
#[derive(Default)]
pub struct PdfFonts {
    chars: Vec<char>,
    codes: HashMap<char, usize>,
}

#[pymethods]
impl PdfFonts {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    pub(crate) fn count(&self) -> usize {
        self.chars.len().div_ceil(256)
    }

    pub(crate) fn cmap(&self, index: usize) -> PyResult<(usize, Vec<u8>)> {
        let chars = self
            .chars
            .chunks(256)
            .nth(index)
            .ok_or_else(|| PyValueError::new_err("font"))?;
        let mut out = String::from(
            "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n",
        );
        for (i, part) in chars.chunks(100).enumerate() {
            writeln!(out, "{} beginbfchar", part.len()).unwrap();
            for (j, c) in part.iter().enumerate() {
                write!(out, "<{:02X}> <", i * 100 + j).unwrap();
                for unit in c.encode_utf16(&mut [0; 2]) {
                    write!(out, "{unit:04X}").unwrap();
                }
                out.push_str(">\n");
            }
            out.push_str("endbfchar\n");
        }
        out.push_str("endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n");
        Ok((chars.len() - 1, out.into_bytes()))
    }

    pub(crate) fn text(
        &mut self,
        rows: Vec<Line<f64>>,
        area: Rect<f64>,
        scale: f64,
        baseline: f64,
        glyph: f64,
    ) -> PyResult<String> {
        static HIDDEN: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"[\p{C}\p{Z}&&[^ ]]").unwrap());
        let (left, bottom, right, top) = area;
        let (width, height) = (right - left, top - bottom);
        let mut out = String::new();
        for (s, (x1, y1, x2, y2)) in rows {
            let s = HIDDEN.replace_all(&s, "");
            if s.is_empty() || x2 <= x1 || y2 <= y1 {
                continue;
            }
            if out.is_empty() {
                out.push_str("BT 3 Tr");
            }
            let size = (y2 - y1) / scale * height;
            let x = left + x1 / scale * width;
            let y = top - y2 / scale * height + baseline * size;
            let ratio = 100. * (x2 - x1) / scale * width
                / (s.chars().count() as f64 * glyph / 1000. * size);
            if !ratio.is_finite() {
                return Err(PyValueError::new_err("PDF geometry"));
            }
            write!(out, "\n{} Tz 1 0 0 1 {} {} Tm", num(ratio), num(x), num(y)).unwrap();
            let size = num(size);
            let mut font = None;
            for c in s.chars() {
                let id = *self.codes.entry(c).or_insert_with(|| {
                    self.chars.push(c);
                    self.chars.len() - 1
                });
                let k = id / 256;
                if font != Some(k) {
                    if font.is_some() {
                        out.push_str("> Tj");
                    }
                    write!(out, "\n/StudioOcr{k} {size} Tf <").unwrap();
                    font = Some(k);
                }
                write!(out, "{:02X}", id % 256).unwrap();
            }
            out.push_str("> Tj");
        }
        if !out.is_empty() {
            out.push_str("\nET");
        }
        Ok(out)
    }
}
