//! Фазы использования карты. Сервер проверяет локальность роли и собирает записи очереди.
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Value<'py> = Bound<'py, PyAny>;
type Jobs<'py> = Bound<'py, PyDict>;
type Stages<'py> = (Jobs<'py>, Jobs<'py>, Jobs<'py>, Jobs<'py>);

#[pyfunction]
pub fn card_jobs<'py>(
    photos: &Jobs<'py>,
    videos: &Value<'py>,
    stages: Stages<'py>,
    chats: &Jobs<'py>,
    labels: (Value<'py>, &str, &str, &str),
    now: &Value<'py>,
    add: &Value<'py>,
) -> PyResult<()> {
    let py = photos.py();
    let (text, queued_scan, queued_translation, scanning) = labels;
    for (id, job) in photos {
        if job.getattr("finished_at")?.is_none() && job.getattr("state")?.eq("working")? {
            let kind = job.getattr("kind")?;
            let kind = if text.contains(&kind)? {
                kind.extract::<&str>()?
            } else {
                "image"
            };
            add.call1((
                "photo",
                id,
                job.getattr("conn")?,
                kind,
                job.getattr("model")?,
                "maybe",
                job.getattr("started")?,
            ))?;
        }
    }
    for item in videos.try_iter()? {
        let (row, conn): (Value, Value) = item?.extract()?;
        let phase = if row.get_item("state")?.eq("in_progress")? {
            "busy"
        } else {
            "queued"
        };
        add.call1((
            "video",
            row.get_item("id")?,
            conn,
            "video",
            row.get_item("model")?,
            phase,
            row.get_item("created")?,
        ))?;
    }
    let (transcripts, speeches, scans, translations) = stages;
    for (section, jobs) in [
        ("transcribe", transcripts),
        ("speech", speeches),
        ("ocr", scans),
        ("translate", translations),
    ] {
        for (id, job) in jobs {
            let stage = job.getattr("stage")?;
            let stage = stage.extract::<&str>()?;
            let mut connection = "conn";
            let mut role = None;
            let kind = match section {
                "transcribe" if matches!(stage, "распознаю" | "жду карту") => {
                    "transcript"
                }
                "speech" if stage.starts_with("озвучиваю") || stage.starts_with("жду карту") => {
                    "speech"
                }
                "ocr" if stage != queued_scan && stage != "готовлю страницы" => {
                    "scan"
                }
                "translate"
                    if stage != queued_translation
                        && stage != "готовлю"
                        && !stage.starts_with(scanning) =>
                {
                    if stage == "распознаю снимок" {
                        connection = "ocr_conn";
                        "scan"
                    } else {
                        role = Some(job.getattr("model")?);
                        "translate"
                    }
                }
                _ => continue,
            };
            let phase = if stage == "жду карту" || section == "speech" && stage.starts_with("жду")
            {
                "wait"
            } else {
                "busy"
            };
            add.call1((
                section,
                id,
                job.getattr(connection)?,
                kind,
                py.None(),
                phase,
                job.getattr("stage_at")?,
                role,
            ))?;
        }
    }
    let current = now.call0()?;
    for (id, stream) in chats {
        let wait = stream.getattr("card_wait")?;
        let model = stream.getattr("model")?;
        let (phase, since) = if wait.is_none() {
            ("busy", current.clone())
        } else {
            ("wait", wait.get_item(0)?)
        };
        add.call1((
            "chat",
            id,
            stream.getattr("conn")?,
            "chat",
            &model,
            phase,
            since,
            &model,
        ))?;
    }
    Ok(())
}
