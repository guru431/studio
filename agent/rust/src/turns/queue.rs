//! Уточнения и очередь. Оригинальный текст отделён от локальных путей для CLI.
//! Блокировка ввода, ожидание и отправка события остаются у Runner.
use super::events::ascii_size;
use super::*;
use pyo3::types::PySet;

fn ended(t: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(t.getattr("finishing")?.is_truthy()?
        || t.getattr("stopped")?.is_truthy()?
        || t.getattr("closing")?.is_truthy()?)
}

#[pyfunction]
fn check_followup(t: &Bound<'_, PyAny>, text: &Bound<'_, PyAny>, budget: usize) -> PyResult<()> {
    let py = t.py();
    if ended(t)? {
        return Err(refused(py, "idle", ""));
    }
    if t.getattr("queue_paused")?.is_truthy()? {
        return Err(refused(
            py,
            "busy",
            "Сначала завершите редактирование очереди",
        ));
    }
    if !t.getattr("accepted")?.is_truthy()? {
        return Err(refused(
            py,
            "busy",
            "Задание ещё запускается — отправьте уточнение через несколько секунд",
        ));
    }
    let items = t.getattr("followups")?;
    if items.len()? >= 20 {
        return Err(refused(
            py,
            "busy",
            "В одном ходе можно отправить до 20 уточнений",
        ));
    }
    if ascii_size(&items)? + ascii_size(text)? > budget / 4 {
        return Err(refused(
            py,
            "busy",
            "Уточнения заполнили текущий ход — дождитесь ответа",
        ));
    }
    Ok(())
}

fn public_text<'py>(
    text: &Bound<'py, PyAny>,
    images: usize,
    attachments: usize,
) -> PyResult<Bound<'py, PyAny>> {
    let mut out = text.clone();
    if images != 0 {
        out = out.add(format!("\n[Images: {images}]"))?;
    }
    if attachments != 0 {
        out = out.add(format!("\n[Attachments: {attachments}]"))?;
    }
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn followup<'py>(
    t: &Bound<'py, PyAny>,
    id: &Bound<'py, PyAny>,
    text: &Bound<'py, PyAny>,
    prompt: &Bound<'py, PyAny>,
    mode: &str,
    actor: &Bound<'py, PyAny>,
    images: usize,
    attachments: usize,
    time: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = t.py();
    if mode == "queue" {
        let suffix = slice(prompt, text.len()? as isize, isize::MAX)?;
        let meta = row!(py,"suffix"=>suffix,"version"=>1,"text"=>text,"images"=>images,"attachments"=>attachments);
        if !actor.is_none() {
            meta.set_item("actor", actor)?;
        }
        t.getattr("queue_meta")?.set_item(id, meta)?;
    }
    let item =
        row!(py,"id"=>id,"text"=>public_text(text,images,attachments)?,"mode"=>mode,"time"=>time);
    if images != 0 {
        let history = crate::values::agent_module(py, "history_images")?;
        let refs = PyList::empty(py);
        for i in 0..images {
            refs.append(history.call_method1("reference", (i,))?)?;
        }
        item.set_item("image_message_id", PyString::new(py, "followup:").add(id)?)?;
        item.set_item("images", refs)?;
    }
    let position = t.getattr("feed")?.call_method0("position")?;
    if !position.is_none() {
        item.set_item("position", position)?;
    }
    t.getattr("followups")?.cast::<PyList>()?.append(&item)?;
    let event = row!(py,"k"=>"followup");
    event.update(item.as_mapping())?;
    if mode == "queue" {
        event.set_item("version", 1)?;
        event.set_item("input_text", text)?;
    }
    Ok(event)
}

fn image_bytes(shots: &Bound<'_, PyAny>) -> PyResult<usize> {
    let mut size = 0;
    for shot in shots.try_iter()? {
        let data = shot?.get_item("data")?;
        let padding = if data.call_method1("endswith", ("==",))?.is_truthy()? {
            2
        } else if data.call_method1("endswith", ("=",))?.is_truthy()? {
            1
        } else {
            0
        };
        size += (data.len()? * 3 / 4).saturating_sub(padding);
    }
    Ok(size)
}

#[pyfunction]
fn queue_input(
    t: &Bound<'_, PyAny>,
    text: &Bound<'_, PyAny>,
    images: &Bound<'_, PyAny>,
    message_id: &Bound<'_, PyAny>,
    budget: usize,
) -> PyResult<&'static str> {
    let queued = t.getattr("queued")?.cast_into::<PyList>()?;
    let mut total = image_bytes(images)?;
    for item in queued.iter() {
        total += image_bytes(&item.get_item(2)?)?;
    }
    if total > budget {
        return Err(refused(
            t.py(),
            "too_large",
            "Вложения заполнили очередь — дождитесь выполнения заданий",
        ));
    }
    queued.append((message_id, text, images))?;
    Ok("queue")
}

#[pyfunction]
pub(super) fn queue_state<'py>(t: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let py = t.py();
    let pending = PySet::empty(py)?;
    for item in t.getattr("queued")?.try_iter()? {
        pending.add(item?.get_item(0)?)?;
    }
    let current = PyList::empty(py);
    let meta = t.getattr("queue_meta")?.cast_into::<PyDict>()?;
    for item in t.getattr("followups")?.try_iter()? {
        let item = item?.cast_into::<PyDict>()?;
        let id = field(&item, "id")?;
        if pending.contains(&id)? {
            let row = item.copy()?;
            let info = meta
                .get_item(&id)?
                .unwrap_or_else(|| PyDict::new(py).into_any());
            row.set_item("version", info.call_method1("get", ("version", 1))?)?;
            row.set_item(
                "input_text",
                info.call_method1("get", ("text", field(&item, "text")?))?,
            )?;
            current.append(row)?;
        }
    }
    Ok(current)
}

#[pyfunction]
fn queued_sent(t: &Bound<'_, PyAny>, message_id: &Bound<'_, PyAny>) -> PyResult<()> {
    let queued = PyList::empty(t.py());
    for row in t.getattr("queued")?.try_iter()? {
        let row = row?;
        if !row.get_item(0)?.eq(message_id)? {
            queued.append(row)?;
        }
    }
    t.setattr("queued", queued)?;
    t.getattr("queue_meta")?
        .call_method1("pop", (message_id, t.py().None()))?;
    for item in t.getattr("followups")?.try_iter()? {
        let item = item?;
        if item.get_item("id")?.eq(message_id)? {
            item.set_item("sent", true)?;
        }
    }
    Ok(())
}

fn count(meta: &Bound<'_, PyDict>, name: &str) -> PyResult<usize> {
    Ok(meta
        .get_item(name)?
        .map(|v| v.extract())
        .transpose()?
        .unwrap_or(0))
}

#[pyfunction]
fn edit_queue(
    t: &Bound<'_, PyAny>,
    message_id: &Bound<'_, PyAny>,
    version: &Bound<'_, PyAny>,
    text: &Bound<'_, PyAny>,
    budget: usize,
) -> PyResult<()> {
    let py = t.py();
    let gone = || {
        refused(
            py,
            "gone",
            "Сообщение уже передано помощнику или задание завершилось",
        )
    };
    if ended(t)? {
        return Err(gone());
    }
    let queued = t.getattr("queued")?.cast_into::<PyList>()?;
    let pos = queued
        .iter()
        .position(|row| {
            row.get_item(0)
                .and_then(|id| id.eq(message_id))
                .unwrap_or(false)
        })
        .ok_or_else(gone)?;
    let meta_by_id = t.getattr("queue_meta")?.cast_into::<PyDict>()?;
    let meta = match meta_by_id.get_item(message_id)? {
        Some(m) => m.cast_into::<PyDict>()?,
        None => row!(py,"version"=>1,"suffix"=>""),
    };
    if !field(&meta, "version")?.eq(version)? {
        return Err(refused(
            py,
            "conflict",
            "Очередь изменена в другом окне — обновите её",
        ));
    }
    let followups = t.getattr("followups")?.cast_into::<PyList>()?;
    let i = followups
        .iter()
        .position(|row| {
            row.get_item("id")
                .and_then(|id| id.eq(message_id))
                .unwrap_or(false)
        })
        .ok_or_else(gone)?;
    if text.is_none() {
        queued.del_item(pos)?;
        followups.del_item(i)?;
        meta_by_id.call_method1("pop", (message_id, py.None()))?;
        if queued.is_empty() {
            t.setattr("queue_paused", false)?;
        }
    } else {
        let item = followups.get_item(i)?;
        let (images, attachments) = (count(&meta, "images")?, count(&meta, "attachments")?);
        if !text.call_method0("strip")?.is_truthy()? && images + attachments == 0 {
            return Err(refused(
                py,
                "invalid",
                "Задание пустое; используйте удаление сообщения",
            ));
        }
        if ascii_size(&followups)? - ascii_size(&item.get_item("text")?)? + ascii_size(text)?
            > budget / 4
        {
            return Err(refused(
                py,
                "too_large",
                "Текст заполнил очередь — сократите сообщение",
            ));
        }
        let prompt = text.add(field(&meta, "suffix")?)?;
        queued.set_item(
            pos,
            (message_id, prompt, queued.get_item(pos)?.get_item(2)?),
        )?;
        meta.set_item("version", field(&meta, "version")?.add(1)?)?;
        meta.set_item("text", text)?;
        meta_by_id.set_item(message_id, &meta)?;
        item.set_item("text", public_text(text, images, attachments)?)?;
    }
    Ok(())
}

pub(super) fn unsent<'py>(t: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let py = t.py();
    let originals = PyDict::new(py);
    for f in t.getattr("followups")?.try_iter()? {
        let f = f?;
        originals.set_item(f.get_item("id")?, f.get_item("text")?)?;
    }
    let out = PyList::empty(py);
    let metadata = t.getattr("queue_meta")?.cast_into::<PyDict>()?;
    for queued in t.getattr("queued")?.try_iter()? {
        let q = queued?;
        let id = q.get_item(0)?;
        let item = row!(py,"id"=>&id,"text"=>originals.get_item(&id)?.unwrap_or(q.get_item(1)?));
        if let Some(meta) = metadata.get_item(&id)? {
            let meta = meta.cast::<PyDict>()?;
            if let Some(actor) = meta.get_item("actor")?.filter(|a| !a.is_none()) {
                item.set_item("actor", actor)?;
                item.set_item("version", field(meta, "version")?)?;
                item.set_item("input_text", field(meta, "text")?)?;
            }
            let n = count(meta, "images")? + count(meta, "attachments")?;
            if n > 0 {
                item.set_item("attachments", n)?;
            }
            if field(meta, "uncertain")?.is_truthy()? {
                item.set_item("uncertain", true)?;
            }
        }
        out.append(item)?;
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(check_followup, m)?)?;
    m.add_function(wrap_pyfunction!(followup, m)?)?;
    m.add_function(wrap_pyfunction!(queue_input, m)?)?;
    m.add_function(wrap_pyfunction!(queue_state, m)?)?;
    m.add_function(wrap_pyfunction!(queued_sent, m)?)?;
    m.add_function(wrap_pyfunction!(edit_queue, m)?)
}
