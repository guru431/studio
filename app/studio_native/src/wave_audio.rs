//! WAV PCM для временного образца голоса и проверки дорожки дубляжа.
use crate::narration::{count_voiced, dub_audible};
use crate::samples::{clean_wav, pcm_header};
use crate::subtitles::voiced_pcm;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::fs::File;
use std::io::{BufReader, Cursor, Read, Seek, SeekFrom};
use std::path::PathBuf;

type Value<'py> = Bound<'py, PyAny>;

struct Pcm {
    rate: u32,
    width: u16,
    channels: u16,
    frames: u64,
    offset: u64,
}

// Читаем только обычный PCM с целыми кадрами. Другие варианты WAV, включая
// WAVE_FORMAT_EXTENSIBLE и неполные заголовки, разбирает установленный wave.
fn pcm(reader: &mut (impl Read + Seek), available: u64) -> Option<Pcm> {
    if cfg!(target_endian = "big") {
        return None;
    }
    let mut riff = [0u8; 12];
    reader.read_exact(&mut riff).ok()?;
    if &riff[..4] != b"RIFF" || &riff[8..] != b"WAVE" {
        return None;
    }
    let end = 8 + u64::from(u32::from_le_bytes(riff[4..8].try_into().ok()?));
    if end > available {
        return None;
    }
    let mut offset = 12u64;
    let mut format = None;
    while offset + 8 <= end {
        let mut chunk = [0u8; 8];
        reader.read_exact(&mut chunk).ok()?;
        let size = u64::from(u32::from_le_bytes(chunk[4..].try_into().ok()?));
        offset += 8;
        if offset + size > end {
            return None;
        }
        match &chunk[..4] {
            b"fmt " => {
                if size < 16 || format.is_some() {
                    return None;
                }
                let mut fmt = [0u8; 16];
                reader.read_exact(&mut fmt).ok()?;
                let codec = u16::from_le_bytes([fmt[0], fmt[1]]);
                let channels = u16::from_le_bytes([fmt[2], fmt[3]]);
                let rate = u32::from_le_bytes(fmt[4..8].try_into().ok()?);
                let bits = u16::from_le_bytes([fmt[14], fmt[15]]);
                if codec != 1 || channels == 0 || !matches!(bits, 8 | 16 | 24 | 32) {
                    return None;
                }
                format = Some((rate, bits / 8, channels));
            }
            b"data" => {
                let (rate, width, channels) = format?;
                let frame = u64::from(width) * u64::from(channels);
                if size % frame != 0 {
                    return None;
                }
                return Some(Pcm {
                    rate,
                    width,
                    channels,
                    frames: size / frame,
                    offset,
                });
            }
            _ => (),
        }
        offset += size + (size & 1);
        reader.seek(SeekFrom::Start(offset)).ok()?;
    }
    None
}

fn with_wave<'py, T>(
    source: &Value<'py>,
    read: impl FnOnce(&Value<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let wave = source
        .py()
        .import("wave")?
        .call_method1("open", (source, "rb"))?;
    let result = read(&wave);
    wave.call_method0("close")?;
    result
}

#[pyfunction]
pub(super) fn wave_clean<'py>(
    raw: &Bound<'py, PyBytes>,
    sample: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = raw.py();
    let data = raw.as_bytes();
    if let Some(fmt) = py.detach(|| pcm(&mut Cursor::new(data), data.len() as u64)) {
        let (header, size) = pcm_header(fmt.rate, fmt.frames, fmt.width, fmt.channels, sample)?;
        let start = fmt.offset as usize;
        let samples = &data[start..start + size];
        return PyBytes::new_with(py, header.len() + size, |out| {
            let (prefix, body) = out.split_at_mut(header.len());
            prefix.copy_from_slice(&header);
            py.detach(|| body.copy_from_slice(samples));
            Ok(())
        });
    }
    let stream = py.import("io")?.call_method1("BytesIO", (raw,))?;
    with_wave(&stream, |wave| {
        clean_wav(
            wave.call_method0("getframerate")?.extract()?,
            wave.call_method0("getnframes")?.extract()?,
            wave.call_method0("getsampwidth")?.extract()?,
            wave.call_method0("getnchannels")?.extract()?,
            sample,
            &wave.getattr("readframes")?,
        )
    })
}

fn audible(path: PathBuf, seconds: f64) -> PyResult<Option<bool>> {
    let file = File::open(path)?;
    let len = file.metadata()?.len();
    let mut stream = BufReader::new(file);
    let Some(fmt) = pcm(&mut stream, len) else {
        return Ok(None);
    };
    if !(8000..=96000).contains(&fmt.rate) {
        return Ok(None);
    }
    let mut buffer = Vec::new();
    let mut left = fmt.frames * 2;
    count_voiced(
        fmt.width.into(),
        fmt.channels.into(),
        fmt.rate,
        fmt.frames,
        seconds,
        |frames| {
            if left == 0 {
                return Ok(None);
            }
            let n = left.min(u64::from(frames) * 2) as usize;
            buffer.resize(n, 0);
            stream.read_exact(&mut buffer)?;
            left -= n as u64;
            voiced_pcm(&buffer).map(Some)
        },
    )
    .map(Some)
}

#[pyfunction]
fn wave_audible(path: &Value<'_>, seconds: f64) -> PyResult<bool> {
    let py = path.py();
    let name = path.str()?;
    let file = name.extract::<PathBuf>()?;
    if let Some(answer) = py.detach(|| audible(file, seconds))? {
        return Ok(answer);
    }
    with_wave(&name, |wave| {
        dub_audible(
            wave.call_method0("getsampwidth")?.extract()?,
            wave.call_method0("getnchannels")?.extract()?,
            wave.call_method0("getframerate")?.extract()?,
            wave.call_method0("getnframes")?.extract()?,
            seconds,
            &wave.getattr("readframes")?,
        )
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(wave_clean, m)?)?;
    m.add_function(wrap_pyfunction!(wave_audible, m)?)?;
    Ok(())
}
