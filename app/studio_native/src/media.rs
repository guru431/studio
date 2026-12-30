//! Планирование аудиоопераций. Пути передаёт сервер. Файлы и процессы ядро не открывает.
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList};
use regex::Regex;
use std::sync::LazyLock;

fn invalid() -> PyErr {
    PyValueError::new_err("audio options")
}

fn position(s: &str) -> PyResult<u64> {
    static TIME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^(?:(?:[0-9]{1,3}:)?[0-9]{1,3}:[0-5][0-9]|[0-9]{1,7})(?:\.[0-9]{1,3})?$")
            .unwrap()
    });
    if !TIME.is_match(s) {
        return Err(PyValueError::new_err("time"));
    }
    let (base, ms) = s.split_once('.').unwrap_or((s, ""));
    let fields = base
        .split(':')
        .filter_map(|s| s.parse::<u64>().ok())
        .collect::<Vec<_>>();
    if fields.len() == 3 && fields[1] > 59 {
        return Err(PyValueError::new_err("minutes"));
    }
    let seconds = fields.into_iter().fold(0, |t, n| t * 60 + n);
    Ok(seconds * 1000 + ms.parse::<u64>().unwrap_or_default() * 10u64.pow(3 - ms.len() as u32))
}

/// Return pairs of millisecond positions in the user's order.
#[pyfunction]
pub fn cut_ranges(spec: &str) -> PyResult<Vec<(u64, Option<u64>)>> {
    let mut intervals = vec![];
    for pair in spec.split(';') {
        let pair = trim(pair).replace('–', "-");
        let (start, end) = pair.split_once('-').unwrap_or((&pair, ""));
        let a = position(trim(start))?;
        let b = if trim(end).is_empty() {
            None
        } else {
            Some(position(trim(end))?)
        };
        if !pair.contains('-') || b.is_some_and(|b| b <= a) || intervals.len() >= 50 {
            return Err(PyValueError::new_err("cut"));
        }
        intervals.push((a, b));
    }
    Ok(intervals)
}

#[pyfunction]
pub fn probe_seconds(data: &[u8]) -> Option<f64> {
    let time = data
        .split(|b| matches!(*b, b'\r' | b'\n'))
        .rev()
        .find_map(|line| line.strip_prefix(b"out_time_us="))?;
    Some(std::str::from_utf8(time).ok()?.trim().parse::<i64>().ok()? as f64 / 1e6)
}

fn integer(v: &Bound<'_, PyAny>) -> PyResult<i64> {
    if !v.is_exact_instance_of::<PyInt>() {
        return Err(invalid());
    }
    v.extract().map_err(|_| invalid())
}

fn number(v: &Bound<'_, PyAny>, max: f64, min: f64) -> PyResult<String> {
    if !v.is_exact_instance_of::<PyInt>() && !v.is_exact_instance_of::<PyFloat>() {
        return Err(invalid());
    }
    if !(min..=max).contains(&v.extract::<f64>().map_err(|_| invalid())?) {
        return Err(invalid());
    }
    Ok(v.str()?.to_str()?.to_owned())
}

struct Dub {
    mix: String,
    volume: String,
    cues: Vec<(i64, i64, String)>,
    end: i64,
}

fn dub_options(options: &Bound<'_, PyDict>, count: usize) -> PyResult<Dub> {
    let value = |k: &str| options.get_item(k)?.ok_or_else(invalid);
    if options.len() != 4 {
        return Err(invalid());
    }
    let duration = integer(&value("duration")?)?;
    let mix: String = value("mix")?.extract().map_err(|_| invalid())?;
    let volume = number(&value("volume")?, 1., 0.)?;
    let rows = value("cues")?
        .cast_into::<PyList>()
        .map_err(|_| invalid())?;
    if !(1..=600000).contains(&duration)
        || !matches!(mix.as_str(), "mix" | "add" | "replace")
        || !(1..=80).contains(&rows.len())
        || count != rows.len() + 2
    {
        return Err(invalid());
    }
    let mut cues = vec![];
    let mut end = duration;
    for row in rows.iter() {
        let [a, b, speed] = row
            .extract::<[Bound<'_, PyAny>; 3]>()
            .map_err(|_| invalid())?;
        let (a, b) = (integer(&a)?, integer(&b)?);
        if a < 0 || b <= a || b > duration + 60000 {
            return Err(invalid());
        }
        cues.push((a, b, number(&speed, 8., 1.)?));
        end = end.max(b);
    }
    Ok(Dub {
        mix,
        volume,
        cues,
        end,
    })
}

#[pyfunction]
pub fn validate_dub(options: &Bound<'_, PyDict>, count: usize) -> PyResult<()> {
    dub_options(options, count).map(|_| ())
}

const INPUT: [&str; 5] = [
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    "aac,ac3,aiff,amr,ape,asf,avi,caf,dts,eac3,flac,flv,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,mp3,mpeg,mpegts,ogg,rm,wav,wv,w64",
    "-i",
];
const COMPRESS: [&str; 9] = [
    "-vn",
    "-ac",
    "1",
    "-ar",
    "16000",
    "-c:a",
    "libmp3lame",
    "-b:a",
    "32k",
];
const WAV: [&str; 7] = ["-vn", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le"];

fn base(binary: &str) -> Vec<String> {
    [
        binary,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
    ]
    .map(String::from)
    .to_vec()
}

fn input(cmd: &mut Vec<String>, source: &str) {
    cmd.extend(INPUT.map(String::from));
    cmd.push(source.to_owned());
}

#[pyfunction]
pub fn voiceover(
    binary: &str,
    sources: Vec<String>,
    destination: &str,
    options: &Bound<'_, PyDict>,
) -> PyResult<Vec<String>> {
    let Dub {
        cues,
        end,
        mix,
        volume,
    } = dub_options(options, sources.len())?;
    let stamp = |ms: i64| format!("{:?}", ms as f64 / 1000.);
    let end = stamp(end);
    if sources[1].contains(['\'', '\n', '\r', ',', ';', '[', ']']) {
        return Err(PyValueError::new_err("caption"));
    }
    let caption = sources[1].replace('\\', r"\\").replace(':', r"\:");
    let mut cmd = base(binary);
    input(&mut cmd, &sources[0]);
    let mut filters = vec![];
    let mut tracks = String::new();
    let mut active = vec![];
    for ((start, stop, speed), i) in cues.iter().zip(1..) {
        input(&mut cmd, &sources[i + 1]);
        filters.push(format!("[{i}:a:0]aresample=24000,atempo={speed},atrim=duration={},asetpts=PTS-STARTPTS,adelay={start}:all=1[cue{i}]",stamp(stop-start)));
        tracks.push_str(&format!("[cue{i}]"));
        active.push(format!("between(t,{},{})", stamp(*start), stamp(*stop)));
    }
    filters.push(format!(
        "{tracks}amix=inputs={}:normalize=0,apad=whole_dur={end}[read]",
        cues.len()
    ));
    if mix == "mix" {
        filters.push(format!(
            "[0:a:0]volume={volume}:enable='{}'[bed]",
            active.join("+")
        ));
        filters
            .push("[bed][read]amix=inputs=2:duration=longest:normalize=0,alimiter[out]".to_owned());
    }
    let video = format!(
        "scale='min(iw,1920)':'min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2,tpad=stop_mode=clone:stop_duration={end},subtitles=filename='{caption}'"
    );
    cmd.extend(
        [
            "-filter_complex",
            &filters.join(";"),
            "-map",
            "0:V:0",
            "-vf",
            &video,
        ]
        .map(String::from),
    );
    if mix == "add" {
        cmd.extend(["-map", "0:a:0"].map(String::from));
    }
    cmd.extend(
        [
            "-map",
            if mix == "mix" { "[out]" } else { "[read]" },
            if mix == "add" {
                "-metadata:s:a:1"
            } else {
                "-metadata:s:a:0"
            },
            "language=rus",
            "-metadata",
            "comment=Synthetic voice",
            "-t",
            &end,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            destination,
        ]
        .map(String::from),
    );
    Ok(cmd)
}

#[pyfunction]
pub fn audio_plan(
    binary: &str,
    operation: &str,
    sources: Vec<String>,
    destination: &str,
    timing: (Option<f64>, Option<f64>),
    speech: (&str, &str),
    listing: Option<&str>,
) -> PyResult<(Vec<String>, Option<String>)> {
    let mut cmd = base(binary);
    let Some(first) = sources.first() else {
        return Err(invalid());
    };
    if matches!(operation, "concat" | "concat_video") {
        if sources.iter().any(|s| s.contains(['\n', '\r'])) {
            return Err(invalid());
        }
        let path = listing.ok_or_else(invalid)?;
        let text = sources
            .iter()
            .map(|s| format!("file '{}'\n", s.replace('\'', r"'\''")))
            .collect();
        let formats = if operation == "concat" {
            "concat,mp3"
        } else {
            "concat,mov,mp4,m4a,3gp,3g2,mj2"
        };
        cmd.extend(
            [
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                formats,
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                path,
                "-c",
                "copy",
                destination,
            ]
            .map(String::from),
        );
        return Ok((cmd, Some(text)));
    }
    if matches!(
        operation,
        "original_voice" | "vot_voice" | "video_check" | "probe" | "last_frame"
    ) {
        if operation == "last_frame" {
            cmd.extend(["-sseof", "-1"].map(String::from));
        }
        input(&mut cmd, first);
        match operation {
            "original_voice" => {
                cmd.extend(["-map", "0:a:0"].map(String::from));
                cmd.extend(COMPRESS.map(String::from));
                cmd.push(destination.to_owned());
            }
            "vot_voice" => {
                cmd.extend(["-map", "0:a:m:language:rus"].map(String::from));
                cmd.extend(WAV.map(String::from));
                cmd.extend(["-t", "605", destination].map(String::from));
            }
            "video_check" => cmd.extend(
                [
                    "-map", "0:V:0", "-map", "0:a:0", "-t", "0.5", "-f", "null", "-",
                ]
                .map(String::from),
            ),
            "probe" => cmd.extend(
                ["-vn", "-f", "null", "-progress", "pipe:1", "-nostats", "-"].map(String::from),
            ),
            _ => cmd.extend(
                [
                    "-map",
                    "0:V:0",
                    "-an",
                    "-fps_mode",
                    "passthrough",
                    "-update",
                    "1",
                    destination,
                ]
                .map(String::from),
            ),
        }
        return Ok((cmd, None));
    }
    let (start, length) = timing;
    let length = || length.map(|v| format!("{v:.3}")).ok_or_else(invalid);
    if let Some(start) = start {
        cmd.extend(["-ss".to_owned(), format!("{start:.3}")]);
    }
    if operation == "cut" {
        cmd.extend(["-t".to_owned(), length()?]);
    }
    for path in &sources {
        input(&mut cmd, path);
    }
    match operation {
        op if op.starts_with("speech-") => {
            let (speed, codec) = speech;
            cmd.extend(["-vn", "-af", &format!("atempo={speed}"), "-c:a", codec].map(String::from));
            if op == "speech-pcm" {
                cmd.extend(["-f", "s16le", "-ac", "1", "-ar", "24000"].map(String::from));
            }
        }
        "join" => {
            let n = sources.len();
            let parts: String = (0..n).map(|i| format!("[{i}:a]")).collect();
            cmd.extend(
                [
                    "-filter_complex",
                    &format!("{parts}concat=n={n}:v=0:a=1[a]"),
                    "-map",
                    "[a]",
                    "-ac",
                    "1",
                    "-c:a",
                    "libmp3lame",
                    "-q:a",
                    "4",
                ]
                .map(String::from),
            );
        }
        "wav" => {
            cmd.extend(WAV.map(String::from));
            cmd.extend(["-t".to_owned(), length()?]);
        }
        "cut" => cmd.extend(["-vn", "-c:a", "copy"].map(String::from)),
        _ => cmd.extend(COMPRESS.map(String::from)),
    }
    cmd.push(destination.to_owned());
    Ok((cmd, None))
}
