//! Команды редактора медиа. Монтажные списки содержат только имена частей, заданные здесь.
use crate::media::cut_ranges;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::path::Path;

type Plan = (Vec<Vec<String>>, Option<(String, String)>);
fn path(dir: &str, name: &str) -> String {
    Path::new(dir).join(name).to_string_lossy().into_owned()
}

macro_rules! add {
    ($cmd:expr,$($arg:expr),+ $(,)?)=>{$cmd.extend([$($arg.to_string()),+])};
}

fn input(cmd: &mut Vec<String>, file: &str) {
    add!(cmd, "-protocol_whitelist", "file,pipe", "-i", file);
}

fn concat(mut cmd: Vec<String>, run: &str, manifest: &str, target: String) -> Vec<String> {
    add!(
        cmd,
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        "concat",
        "-safe",
        "1",
        "-i",
        path(run, manifest),
        "-c",
        "copy",
        target
    );
    cmd
}

fn join(cmd: Vec<String>, inputs: &[String], run: &str, output: &str) -> Plan {
    let mut commands = vec![];
    let mut playlist = String::new();
    for (i, source) in inputs.iter().enumerate() {
        let segment = path(run, &format!("normalized{i}.mkv"));
        let part = format!("part{i}.mkv");
        let mut normalize = cmd.clone();
        input(&mut normalize, source);
        // Keep a stereo track even when a clip has no audio or ends early.
        add!(
            normalize,
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-map",
            "0:V:0",
            "-map",
            "0:a:0?",
            "-map",
            "1:a",
            "-vf",
            "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p",
            "-af",
            "aresample=48000,apad",
            "-ac",
            "2",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-c:a",
            "aac",
            segment
        );
        commands.push(normalize);
        let mut select = cmd.clone();
        input(&mut select, &segment);
        add!(
            select,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            path(run, &part)
        );
        commands.push(select);
        playlist.push_str(&format!("file {part}\n"));
    }
    let file = "inputs.ffconcat";
    commands.push(concat(cmd, run, file, path(output, "joined.mp4")));
    (commands, Some((file.to_owned(), playlist)))
}

fn cut(
    cmd: Vec<String>,
    source: &str,
    run: &str,
    output: &str,
    opts: &Bound<'_, PyDict>,
) -> PyResult<Plan> {
    let segments = cut_ranges(opts.as_any().get_item("ranges")?.extract()?)?;
    let exact = opts
        .get_item("accurate")?
        .map(|v| v.is_truthy())
        .transpose()?
        .unwrap_or(true);
    let result = path(output, if exact { "clips.mp4" } else { "clips.mkv" });
    let mut commands = vec![];
    let mut playlist = String::new();
    let stamp = |ms: u64| format!("{}.{:03}", ms / 1000, ms % 1000);
    for (i, (start, end)) in segments.iter().enumerate() {
        let part = format!("clip{i}.mkv");
        let mut args = cmd.clone();
        add!(args, "-ss", stamp(*start));
        input(&mut args, source);
        if let Some(end) = end {
            add!(args, "-t", stamp(end - start));
        }
        add!(args, "-map", "0:V:0?", "-map", "0:a:0?");
        if exact {
            add!(
                args, "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"
            );
        } else {
            add!(args, "-c", "copy");
        }
        args.push(if segments.len() == 1 {
            result.clone()
        } else {
            path(run, &part)
        });
        commands.push(args);
        playlist.push_str(&format!("file {part}\n"));
    }
    if segments.len() == 1 {
        return Ok((commands, None));
    }
    let file = "clips.ffconcat";
    commands.push(concat(cmd, run, file, result));
    Ok((commands, Some((file.to_owned(), playlist))))
}

#[pyfunction]
pub fn track_commands(
    ffmpeg: &str,
    inputs: Vec<String>,
    run: &str,
    output: &str,
    opts: &Bound<'_, PyDict>,
    ext: &str,
) -> PyResult<Plan> {
    let mode = opts.as_any().get_item("operation")?.extract::<String>()?;
    let mode = mode.as_str();
    let value = |k: &str, default: &str| -> PyResult<String> {
        match opts.get_item(k)?.filter(|v| !v.is_none()) {
            Some(v) => Ok(v.str()?.to_str()?.to_owned()),
            None => Ok(default.to_owned()),
        }
    };
    let Some(source) = inputs.first() else {
        return Err(PyValueError::new_err("input count"));
    };
    let mut cmd = vec![];
    if mode == "probe" {
        let probe =
            Path::new(ffmpeg).with_file_name(if ffmpeg.to_ascii_lowercase().ends_with(".exe") {
                "ffprobe.exe"
            } else {
                "ffprobe"
            });
        add!(cmd, probe.display(), "-v", "error");
        input(&mut cmd, source);
        add!(
            cmd,
            "-show_entries",
            "format=format_name,duration,size,bit_rate:stream=codec_name,codec_type,width,height,sample_rate,channels,avg_frame_rate,r_frame_rate,bit_rate:stream_tags=language",
            "-of",
            "json",
            "-o",
            path(output, "info.json")
        );
        return Ok((vec![cmd], None));
    }
    add!(
        cmd,
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y"
    );
    if mode == "join" {
        return Ok(join(cmd, &inputs, run, output));
    }
    if mode == "cut" {
        return cut(cmd, source, run, output, opts);
    }
    let second = || {
        inputs
            .get(1)
            .ok_or_else(|| PyValueError::new_err("input count"))
    };
    let language = value("track_language", "")?;
    let start = value("start", "")?.replace('-', ":");
    let length = value("length", "")?.replace('-', ":");
    if mode == "frame_png" {
        add!(cmd, "-ss", value("frame_time", "0")?);
    } else if !matches!(mode, "mux_subs" | "burn_subs") && !start.is_empty() {
        add!(cmd, "-ss", start);
    }
    input(&mut cmd, source);
    match mode {
        "frame_png" => add!(
            cmd,
            "-map",
            "0:V:0",
            "-frames:v",
            "1",
            "-update",
            "1",
            path(output, "frame.png")
        ),
        "mux_subs" => {
            input(&mut cmd, second()?);
            let lang = if language.is_empty() {
                "und"
            } else {
                &language
            };
            add!(
                cmd,
                "-map",
                "0:V:0",
                "-map",
                "0:a?",
                "-map",
                "1:s:0",
                "-c",
                "copy",
                "-c:s",
                if ext == ".ass" { "ass" } else { "srt" },
                "-metadata:s:s:0",
                format!("language={lang}"),
                path(output, "subtitles.mkv")
            );
        }
        "burn_subs" => add!(
            cmd,
            "-vf",
            format!("subtitles=captions{ext}"),
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            path(output, "subtitles.mp4")
        ),
        "gif" | "webm" | "wav_16k_mono" => {
            if !length.is_empty() {
                add!(cmd, "-t", length);
            }
            match mode {
                "gif" => add!(
                    cmd,
                    "-vf",
                    "fps=12,scale='min(720,iw)':-2:flags=lanczos",
                    "-an",
                    "-loop",
                    "0",
                    path(output, "loop.gif")
                ),
                "webm" => add!(
                    cmd,
                    "-c:v",
                    "libvpx-vp9",
                    "-crf",
                    "32",
                    "-b:v",
                    "0",
                    "-c:a",
                    "libopus",
                    path(output, "video.webm")
                ),
                _ => add!(
                    cmd,
                    "-vn",
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    path(output, "speech.wav")
                ),
            }
        }
        "clip" | "mix" | "add" | "replace" => {
            if mode == "clip" {
                add!(
                    cmd, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset",
                    "veryfast"
                );
            } else {
                input(&mut cmd, second()?);
                add!(cmd, "-map", "0:v:0", "-c:v", "copy");
                let speed = value("track_speed", "1")?;
                let effect = format!("atempo={speed}");
                if mode == "mix" {
                    let volume = value("original_volume", "0.3")?;
                    add!(
                        cmd,
                        "-filter_complex",
                        format!(
                            "[1:a:0]{effect}[dub];[0:a:0][dub]amix=inputs=2:duration=first:weights={volume} 1[out]"
                        ),
                        "-map",
                        "[out]"
                    );
                } else {
                    if mode == "add" {
                        add!(cmd, "-map", "0:a:0?");
                    }
                    add!(
                        cmd,
                        "-filter_complex",
                        format!("[1:a:0]{effect},apad[dub]"),
                        "-map",
                        "[dub]",
                        "-shortest"
                    );
                }
                if !language.is_empty() {
                    add!(
                        cmd,
                        if mode == "add" {
                            "-metadata:s:a:1"
                        } else {
                            "-metadata:s:a:0"
                        },
                        format!("language={language}")
                    );
                }
            }
            if !length.is_empty() {
                add!(cmd, "-t", length);
            }
            add!(cmd, "-c:a", "aac", path(output, "video.mp4"));
        }
        _ => return Err(PyValueError::new_err("operation")),
    }
    Ok((vec![cmd], None))
}
