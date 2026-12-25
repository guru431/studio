//! Ограничение сложности JSON до разбора и заголовки аудиофайлов.
use pyo3::prelude::*;

#[pyfunction]
pub fn frame_within_budget(text: &str, limit: usize) -> bool {
    within_budget(text.as_bytes(), limit)
}

pub(super) fn within_budget(bytes: &[u8], limit: usize) -> bool {
    if bytes.len() <= limit {
        return true;
    }
    // Пропускаем длинные строки Base64. На плотном JSON считаем векторизуемыми блоками.
    let mut marks = memchr::memchr3_iter(b',', b'[', b'{', bytes);
    let Some(pos) = marks.nth(limit.min(31)) else {
        return true;
    };
    if limit < 32 {
        return false;
    }
    let mut remain = limit - 32;
    for block in bytes[pos + 1..].chunks(65536) {
        let n = block
            .iter()
            .filter(|&&b| matches!(b, b',' | b'[' | b'{'))
            .count();
        if n > remain {
            return false;
        }
        remain -= n;
    }
    true
}

#[pyfunction]
pub fn mp3_offset(head: &[u8]) -> u32 {
    if head.len() != 10 || !head.starts_with(b"ID3") {
        return 0;
    }
    let size = head[6..]
        .iter()
        .fold(0u32, |n, b| (n << 7) | u32::from(b & 0x7f));
    size + 10 + if head[5] & 16 != 0 { 10 } else { 0 }
}

#[pyfunction]
pub fn mp3_header(data: &[u8]) -> Option<(u8, u8, u8, bool)> {
    for h in data.windows(4) {
        if h[0] != 255 || h[1] & 224 != 224 {
            continue;
        }
        let (version, layer, rate) = ((h[1] >> 3) & 3, (h[1] >> 1) & 3, (h[2] >> 2) & 3);
        if version != 1 && layer != 0 && rate != 3 && h[2] >> 4 != 15 {
            return Some((version, layer, rate, h[3] >> 6 == 3));
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dense_after_sparse_counts_all_delimiters() {
        let text = "a".repeat(90_000) + &"[{,".repeat(60_000);
        for limit in [0, 1, 31, 32, 33, 179_999, 180_000] {
            assert_eq!(frame_within_budget(&text, limit), limit >= 180_000);
        }
    }
}
