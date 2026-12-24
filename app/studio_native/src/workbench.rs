//! Настройки штатных обработчиков медиа. Экранирование shell, запись INI и ключи остаются у воркера.
use crate::progress::{DONE, START, STEP};
use crate::schema::{at, string};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;

pub(super) fn seconds(value: &str) -> PyResult<f64> {
    let mut fields = value.split('-');
    let mut number = || {
        fields
            .next()
            .and_then(|v| v.parse::<f64>().ok())
            .ok_or_else(|| PyValueError::new_err("trim"))
    };
    Ok(number()? * 3600.0 + number()? * 60.0 + number()?)
}

#[pyfunction]
pub fn download_ranges(
    playlist: &str,
    first: Option<u32>,
    last: Option<u32>,
    start: Option<&str>,
    end: Option<&str>,
) -> PyResult<()> {
    let invalid = || PyValueError::new_err("playlist");
    if !playlist.is_empty() {
        if first.is_some() || last.is_some() {
            return Err(invalid());
        }
        let index = |s: &str| {
            s.parse::<u32>()
                .ok()
                .filter(|v| (1..=100000).contains(v) && s.len() <= 6 && !s.starts_with(['0', '+']))
                .ok_or_else(invalid)
        };
        for part in playlist.split(',') {
            let (a, b) = part.split_once('-').unwrap_or((part, part));
            if index(a)? > index(b)? {
                return Err(invalid());
            }
        }
    }
    if last.is_some_and(|v| v < first.unwrap_or(1)) {
        return Err(invalid());
    }
    if let Some(end) = end {
        if seconds(end)? <= seconds(start.unwrap_or("00-00-00"))? {
            return Err(PyValueError::new_err("trim"));
        }
    }
    Ok(())
}

#[pyfunction]
pub fn progress_args(merge: &str) -> Vec<String> {
    vec![
        "--no-simulate".into(),
        "--progress".into(),
        "--newline".into(),
        "--no-color".into(),
        "--print".into(),
        format!("before_dl:{START}%(duration|0)s %(requested_formats.1.format_id|-)s %(title)j"),
        "--progress-template".into(),
        format!(
            "download:{STEP}%(info.vcodec|-)s %(info.acodec|-)s %(progress.status)s %(progress._percent_str)s"
        ),
        "--print".into(),
        format!("after_move:{DONE}%(filepath)j\t%(extractor_key|)j\t%(id|)j"),
        "--no-quiet".into(),
        "--postprocessor-args".into(),
        format!("Merger+ffmpeg_o:-progress \"{merge}\""),
    ]
}

fn flag(opts: &Dict<'_>, k: &str) -> PyResult<bool> {
    opts.get_item(k)?.map_or(Ok(false), |v| v.is_truthy())
}

type Download<'py> = (Dict<'py>, Vec<String>, Vec<String>, bool, bool);

#[pyfunction]
pub fn download_config<'py>(
    opts: &Dict<'py>,
    proxy: &str,
    available: u64,
    output: &str,
    cookies: &str,
    merge: &str,
) -> PyResult<Download<'py>> {
    let py = opts.py();
    let get = |k: &str| opts.as_any().get_item(k);
    let quality = get("quality")?.extract::<String>()?;
    let subtitles = quality.starts_with("subs_");
    let translate = flag(opts, "translate")? && !subtitles;
    let audio = get("audio_format")?.extract::<String>()?;
    let preset = get("format_preset")?.extract::<String>()?;
    let start = at(opts, &["trim_start"]).and_then(string);
    let end = at(opts, &["trim_end"]).and_then(string);
    let fractional = [&start, &end]
        .into_iter()
        .flatten()
        .any(|s| s.contains('.'));
    let trim = |s: &Option<String>, fallback: &str| match s {
        Some(v) if !fractional => format!("+{}", v.replace('-', ":")),
        _ => fallback.to_owned(),
    };
    let config = obj!(py,
        "proxy"=>obj!(py,"url"=>proxy),
        "output"=>obj!(py,"base_dir"=>output,
            "template"=>"%(uploader,channel|Video)s/%(upload_date)s - %(title).100U.%(ext)s",
            "playlist_template"=>"%(uploader,channel|Video)s/%(playlist,playlist_title|Playlist)s/%(playlist_index)03d - %(title).100U.%(ext)s"),
        "network"=>obj!(py,"speed_profile"=>"careful"),
        "download"=>obj!(py,"default_quality"=>if subtitles {"1080"}else{&quality},
            "format_preset"=>&preset,"audio_format"=>if audio=="wav" {"best"}else{&audio},
            "sponsorblock"=>get("sponsorblock")?,"use_archive"=>"false"),
        "subtitles"=>obj!(py,"lang"=>if quality=="subs_en" {"en"}else{"ru"},"download_with_video"=>get("subtitles")?),
        "cookies"=>obj!(py,"method"=>if flag(opts,"cookies")? {"file"}else{"none"},"file"=>cookies),
        "translation"=>obj!(py,"enabled"=>translate.to_string(),"target_lang"=>get("target_lang")?,
            "voice_style"=>get("voice")?,"mode"=>get("translation_mode")?),
        "trim"=>obj!(py,"start"=>trim(&start,"-00:00:00"),"end"=>trim(&end,"-00:01:00"),
            "force_keyframes"=>flag(opts,"exact")?.to_string())
    );
    let mut args = vec![
        "--ignore-config".into(),
        "--proxy".into(),
        proxy.into(),
        "--http-chunk-size".into(),
        "8M".into(),
        "--max-filesize".into(),
        available.to_string(),
    ];
    args.extend(progress_args(merge));
    args.push("--continue".into());
    if flag(opts, "recorded_only")? {
        let short = if let Some(end) = end.as_deref() {
            seconds(end)? - seconds(start.as_deref().unwrap_or("00-00-00"))? <= 600.0
        } else {
            false
        };
        let query = if short {
            "!is_live"
        } else {
            "!is_live & duration <= 600"
        };
        args.extend([
            "--match-filter".into(),
            query.into(),
            "--no-playlist".into(),
        ]);
    }
    if preset == "auto" && !subtitles {
        args.push("--check-formats".into());
    }
    for key in ["playlist_items", "playlist_start", "playlist_end"] {
        if flag(opts, key)? {
            args.extend([
                format!("--{}", key.replace('_', "-")),
                get(key)?.str()?.to_str()?.to_owned(),
            ]);
        }
    }
    // Эти аргументы должны идти после аргументов сценария, чтобы переопределить его пресет.
    let mut tail = vec![];
    if flag(opts, "max_height")? && quality != "audio" && !subtitles {
        let h = get("max_height")?;
        tail.extend(["-f".into(), format!("bv*[height<={h}]+ba/b[height<={h}]")]);
    }
    if quality == "audio" && audio == "wav" {
        tail.extend(["-x".into(), "--audio-format".into(), "wav".into()]);
    }
    if flag(opts, "full_playlist")? {
        tail.push("--yes-playlist".into());
    }
    if fractional {
        let a = start.as_deref().unwrap_or("00-00-00").replace('-', ":");
        let b = end.as_deref().unwrap_or("inf").replace('-', ":");
        tail.extend(["--download-sections".into(), format!("*{a}-{b}")]);
    }
    Ok((config, args, tail, subtitles, translate))
}

#[pyfunction]
pub fn edit_config<'py>(
    opts: &Dict<'py>,
    inputs: &str,
    output: &str,
    log: &str,
) -> PyResult<Dict<'py>> {
    let py = opts.py();
    let get = |k: &str| opts.as_any().get_item(k);
    let yes = |k: &str| flag(opts, k).map(|v| if v { "yes" } else { "no" });
    let optional = |k: &str| -> PyResult<String> {
        let v = get(k)?;
        Ok(if v.is_none() {
            "-".to_owned()
        } else {
            format!("+{}", v.str()?)
        })
    };
    let options = PyDict::new(py);
    for k in [
        "audio_only",
        "merge_files",
        "create_frame",
        "copy_codecs",
        "extract_audio_copy",
        "overwrite_existing",
    ] {
        options.set_item(k, yes(k)?)?;
    }
    let audio = PyDict::new(py);
    let video = PyDict::new(py);
    for (group, prefix, keys) in [
        (
            &audio,
            "audio",
            &["codec", "channels", "bitrate", "sampling_rate", "normalize"][..],
        ),
        (
            &video,
            "video",
            &[
                "codec",
                "resolution",
                "bitrate",
                "framerate",
                "rotation",
                "subtitles",
                "quality",
                "container",
            ][..],
        ),
    ] {
        for &key in keys {
            let name = match key {
                "codec" | "channels" | "bitrate" => format!("{prefix}_{key}"),
                _ => key.to_owned(),
            };
            group.set_item(key, optional(&name)?)?;
        }
    }
    video.set_item(
        "keep_aspect_ratio",
        format!("+{}", yes("keep_aspect_ratio")?),
    )?;
    let threads = if flag(opts, "threads")? {
        optional("threads")?
    } else {
        "+4".to_owned()
    };
    let asr = flag(opts, "asr")?;
    let speakers = get("speakers")?.extract::<Option<u32>>()?;
    let recognition = obj!(py,"enabled"=>yes("asr")?,"endpoint"=>"${ASR_URL}","api_key"=>"${ASR_API_KEY}",
        "pinned_pubkey"=>"${ASR_PIN}","language"=>get("asr_lang")?,"diarize"=>yes("diarize")?);
    if let Some(n) = speakers {
        recognition.set_item("num_speakers", n)?;
    } else {
        recognition.set_item("num_speakers", "")?;
    }
    Ok(obj!(py,
        "folders"=>obj!(py,"source"=>inputs,"destination"=>output),
        "options"=>options,"audio"=>audio,"video"=>video,
        "performance"=>obj!(py,"threads"=>threads,"parallel_files"=>"-2"),
        "gpu"=>obj!(py,"hw_accel"=>optional("hw_accel")?,"preset"=>optional("gpu_preset")?,
            "tune"=>optional("gpu_tune")?,"rc"=>optional("gpu_rc")?),
        "speed"=>obj!(py,"playback_speed"=>optional("speed")?),
        "split"=>obj!(py,"start"=>optional("start")?,"length"=>optional("length")?,
            "split_by_silence"=>yes("split_by_silence")?,"silence_duration"=>get("silence_duration")?,
            "silence_threshold"=>get("silence_threshold")?),
        "other"=>obj!(py,"save_old_extension"=>yes("save_old_extension")?,"format_files_in"=>get("format_files_in")?,
            "subtitles_style"=>get("subtitles_style")?,"dry_run"=>yes("dry_run")?,"enable_log"=>yes("enable_log")?,
            "log_file"=>log),
        "remote"=>obj!(py,"enabled"=>if asr{"no"}else{yes("remote")?},"endpoint"=>"${TRANSCODE_URL}",
            "api_key"=>"${TRANSCODE_API_KEY}","prefer"=>get("remote_prefer")?,"wait_timeout"=>get("remote_wait")?),
        "asr"=>recognition
    ))
}
