//! Проекции маски штрихов. Размеры ограничены миниатюрами, на которых работает OCR.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

struct Mask<'a> {
    pixels: &'a [u8],
    width: usize,
    height: usize,
}

impl<'a> Mask<'a> {
    fn new(pixels: &'a [u8], width: usize, height: usize, max: usize) -> PyResult<Self> {
        if width == 0
            || height == 0
            || width > max
            || height > max
            || pixels.len() != width * height
        {
            return Err(PyValueError::new_err("mask"));
        }
        Ok(Self {
            pixels,
            width,
            height,
        })
    }

    fn glyphs(&self) -> usize {
        let mut rows = 0;
        let mut glyphs = 0;
        let mut columns = vec![0u8; self.width];
        let mut height = 0;
        for row in self.pixels.chunks_exact(self.width).chain([&[][..]]) {
            if !row.is_empty() && average(row.iter().map(|&b| b as u32).sum(), self.width) >= 4 {
                height += 1;
                if height <= 36 {
                    for (dst, src) in columns.iter_mut().zip(row) {
                        *dst |= *src;
                    }
                }
                continue;
            }
            if (4..=36).contains(&height) {
                let count = columns
                    .split(|&v| v == 0)
                    .filter(|run| (1..=35).contains(&run.len()))
                    .count();
                if count >= 8 {
                    rows += 1;
                    glyphs += count;
                }
            }
            if height != 0 {
                columns.fill(0);
                height = 0;
            }
        }
        if rows >= 8 { glyphs } else { 0 }
    }

    fn projection(&self, angle: f64) -> Vec<u32> {
        // Обратное отображение центров пикселей с ближайшим соседом (фиксированная точка 16.16).
        // Пропускаем поля листа и не выделяем повёрнутую копию изображения.
        let (w, h) = (self.width, self.height);
        let (left, top) = (w / 8, h / 8);
        let (cx, cy) = (w as f64 / 2., h as f64 / 2.);
        let (s, c) = angle.to_radians().sin_cos();
        let fixed = |x: f64| (x * 65536.0).round() as i32;
        let (dx, dy) = (fixed(c), fixed(s));
        let x0 = fixed(cx + c * (0.5 - cx) - s * (0.5 - cy)) + left as i32 * dx;
        let y0 = fixed(cy + s * (0.5 - cx) + c * (0.5 - cy)) + left as i32 * dy;
        let mut density = Vec::with_capacity(h - 2 * top);
        for y in top..h - top {
            let mut sx = x0 - y as i32 * dy;
            let mut sy = y0 + y as i32 * dx;
            let mut sum = 0;
            for _ in left..w - left {
                let (x, y) = ((sx >> 16) as usize, (sy >> 16) as usize);
                if x < w && y < h {
                    sum += self.pixels[y * w + x] as u32;
                }
                sx += dx;
                sy += dy;
            }
            density.push(average(sum, w - 2 * left));
        }
        density
    }

    fn deskew(&self) -> f64 {
        let (w, h) = (self.width, self.height);
        let ink = self
            .pixels
            .chunks_exact(w)
            .skip(h / 8)
            .take(h - 2 * (h / 8))
            .map(|r| r[w / 8..w - w / 8].iter().filter(|&&b| b == 255).count())
            .sum::<usize>();
        if ink < 900 {
            return 0.;
        }
        let mut best = 0.;
        let mut maximum = -1.;
        let mut baseline = 0.;
        let mut density = vec![];
        for step in -8..=8 {
            let projection = self.projection(step as f64);
            let value = score(&projection);
            if step == 0 {
                baseline = value;
            }
            if value > maximum {
                maximum = value;
                best = step as f64;
            }
        }
        if best.abs() == 8. {
            return 0.;
        }
        let coarse = best;
        maximum = -1.;
        for step in -3..=3 {
            let angle = coarse + step as f64 / 4.;
            let projection = self.projection(angle);
            let value = score(&projection);
            if value > maximum {
                maximum = value;
                best = angle;
                density = projection;
            }
        }
        if best.abs() < 0.5 || maximum < baseline * 1.18 {
            return 0.;
        }
        // Не принимаем одиночную печать или подпись за направление текста на странице.
        let floor = 20.max(density.iter().copied().max().unwrap_or_default());
        let bands = density
            .split(|&n| n * 5 < floor)
            .filter(|band| band.len() >= 2)
            .count();
        if bands >= 3 { best } else { 0. }
    }
}

// Равные веса фильтра BOX в Pillow квантуются с точностью 22 бита до суммирования.
fn average(sum: u32, width: usize) -> u32 {
    let weight = ((1 << 22) + width as u32 / 2) / width as u32;
    (sum * weight + (1 << 21)) >> 22
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn last_band_and_last_column_count_without_trailing_whitespace() {
        let mut pixels = vec![0; 120 * 120];
        for start in (10..120).step_by(15) {
            for y in start..start + 5 {
                for x in (14..120).step_by(15) {
                    pixels[y * 120 + x] = 255;
                }
            }
        }
        let mask = Mask {
            pixels: &pixels,
            width: 120,
            height: 120,
        };
        assert_eq!(mask.glyphs(), 64);
        assert_eq!(mask.deskew(), 0.);
    }
}

fn score(rows: &[u32]) -> f64 {
    rows.iter().map(|x| x * x).sum::<u32>() as f64 / rows.iter().sum::<u32>().max(1) as f64
}

#[pyfunction]
pub fn deskew_angle(py: Python<'_>, pixels: &[u8], width: usize, height: usize) -> PyResult<f64> {
    let mask = Mask::new(pixels, width, height, 640)?;
    Ok(py.detach(|| mask.deskew()))
}

#[pyfunction]
pub fn scan_glyphs(py: Python<'_>, pixels: &[u8], width: usize, height: usize) -> PyResult<usize> {
    let mask = Mask::new(pixels, width, height, 1100)?;
    Ok(py.detach(|| mask.glyphs()))
}
