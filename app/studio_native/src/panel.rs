//! Строки панели «В работе». Доступ и выбор записей остаются на сервере.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn history_job<'py>(
    section: &str,
    row: &Value<'py>,
    detail: &Value<'py>,
    states: &Dict<'py>,
    cancel: &str,
    models: &Dict<'py>,
    speech: &str,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let id = row.get_item("id")?;
    let finished = row.get_item("finished")?;
    let state = if finished.is_none() {
        None
    } else {
        states.get_item(row.get_item("state")?)?
    };
    let title = match section {
        "photo" => {
            let kind = if row.get_item("kind")?.eq("edit")? {
                "Правка"
            } else {
                "Картинка"
            };
            let model = row.get_item("model")?;
            format!("{kind} · {}", models.get_item(&model)?.unwrap_or(model))
        }
        "video" => format!("Ролик · {} с", row.get_item("seconds")?),
        "transcribe" | "translate" | "ocr" => {
            let kind = match section {
                "transcribe" => "Расшифровка",
                "translate" => "Перевод",
                _ if row.get_item("layer_prior")?.is_truthy()? => "PDF со слоем",
                _ => "Распознавание",
            };
            format!("{kind} «{}»", row.get_item("name")?)
        }
        "speech" => format!("Озвучка · {speech}"),
        _ => return Err(PyValueError::new_err("section")),
    };
    let out = obj!(py, "section" => section, "id" => &id,
        "state" => state.unwrap_or("running".into_pyobject(py)?.into_any()),
        "title" => title, "detail" => detail, "started" => row.get_item("created")?,
        "finished" => &finished, "href" => format!("{section}?id={id}"));
    if finished.is_none() {
        if section == "speech" && row.get_item("chat_id")?.is_truthy()? {
            out.set_item(
                "cancel",
                format!("/api/speeches/chats/{}/cancel", row.get_item("chat_id")?),
            )?;
        } else {
            out.set_item("cancel", cancel.replace("{}", &id.to_string()))?;
        }
    }
    if section == "video" {
        out.set_item("progress", row.get_item("progress")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn chat_job<'py>(row: &Value<'py>, answer: &Value<'py>, writing: bool) -> PyResult<Dict<'py>> {
    let py = row.py();
    let title = row.get_item("title")?;
    let title = if title.is_truthy()? {
        title.to_string()
    } else {
        "новый диалог".into()
    };
    let out = obj!(py, "section" => "chat", "id" => row.get_item("id")?,
        "title" => format!("Ответ · {title}"), "started" => row.get_item("created")?);
    if answer.is_none() {
        let cid = row.get_item("chat_id")?;
        out.set_item("state", "running")?;
        out.set_item("finished", py.None())?;
        out.set_item(
            "detail",
            if writing {
                "пишет ответ"
            } else {
                "жду ответ модели"
            },
        )?;
        out.set_item("href", format!("chat/{cid}"))?;
        out.set_item("cancel", format!("/api/chats/{cid}/stop"))?;
    } else {
        out.set_item("state", answer.get_item(3)?)?;
        out.set_item("finished", answer.get_item(2)?)?;
        out.set_item("detail", "")?;
        out.set_item("href", format!("chat/{}", answer.get_item(1)?))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn media_job<'py>(
    id: &str,
    job: &Value<'py>,
    info: &Dict<'py>,
    finished: &Value<'py>,
    states: &Dict<'py>,
    ttl: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = job.py();
    let kind = job.get_item("kind")?;
    let kind = kind.extract::<&str>()?;
    let kind = kind.strip_prefix("doctor-").unwrap_or(kind);
    let state = states.get_item(info.as_any().get_item("state")?)?;
    let out = obj!(py, "section" => "media", "id" => id,
        "state" => state.unwrap_or("running".into_pyobject(py)?.into_any()),
        "title" => "Медиа", "detail" => if kind=="download" {"Загрузка" } else { "Обработка" },
        "started" => job.get_item("created")?, "finished" => finished,
        "href" => format!("media/{kind}?id={id}"), "progress" => info.get_item("progress")?);
    if finished.is_truthy()? {
        out.set_item("expires", finished.add(ttl)?)?;
    } else {
        out.set_item("cancel", format!("/api/media-workbench/jobs/{id}"))?;
    }
    Ok(out)
}
