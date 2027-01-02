//! Допустимые команды удалённого рабочего стола и пределы ввода.
//! Проверка местного разрешения и повторная проверка сеанса выполняются под блокировкой Desktop.
use super::*;
use pyo3::types::PyFloat;

pub(super) fn check_fields(op: &str, frame: &Bound<'_, PyDict>) -> PyResult<()> {
    let invalid = || refused(frame.py(), "invalid", "");
    let fields: &[&str] = match op {
        "desktop_status" | "desktop_start" => &[],
        "desktop_stop" => &["control"],
        "desktop_frame" => &["control", "monitor"],
        "desktop_input" => &["control", "events"],
        "desktop_clipboard" => &["control", "text"],
        _ => return Err(invalid()),
    };
    for key in frame.keys().iter() {
        let name = key.extract::<&str>().map_err(|_| invalid())?;
        if !matches!(name, "t" | "id" | "op" | "session" | "idle_sec" | "passive")
            && !(op == "desktop_frame" && name == "max_edge")
            && !fields.contains(&name)
        {
            return Err(invalid());
        }
    }
    for &key in fields {
        if !frame.contains(key)? {
            return Err(invalid());
        }
    }
    if fields.contains(&"control") && !identifier(&field(frame, "control")?, 32) {
        return Err(invalid());
    }
    Ok(())
}

#[pyfunction]
fn desktop_events<'py>(
    events: &Bound<'py, PyAny>,
    max_count: usize,
    max_text: usize,
    keys: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = events.py();
    let invalid = || refused(py, "invalid", "");
    let list = events.cast::<PyList>().map_err(|_| invalid())?;
    if !(1..=max_count).contains(&list.len()) {
        return Err(invalid());
    }
    let mut units = 0;
    for event in list.iter() {
        let event = event.cast::<PyDict>().map_err(|_| invalid())?;
        let kind = field(event, "type")?;
        match kind.extract::<&str>() {
            Ok("move") if event.len() == 4 => {
                let monitor = field(event, "monitor")?;
                if !integer(&monitor) || !monitor.ge(0)? || !monitor.lt(32)? {
                    return Err(invalid());
                }
                for key in ["x", "y"] {
                    let n = field(event, key)?;
                    if !(integer(&n) || n.is_exact_instance_of::<PyFloat>())
                        || !n.extract::<f64>().is_ok_and(|f| (0.0..=1.0).contains(&f))
                    {
                        return Err(invalid());
                    }
                }
            }
            Ok("key" | "button") if event.len() == 3 => {
                if !field(event, "down")?.is_exact_instance_of::<PyBool>() {
                    return Err(invalid());
                }
                if kind.eq("button")? {
                    if !matches!(
                        field(event, "button")?.extract::<&str>(),
                        Ok("left" | "right" | "middle")
                    ) {
                        return Err(invalid());
                    }
                } else {
                    let code = field(event, "code")?;
                    if !code.extract::<&str>().is_ok_and(|s| {
                        (2..=24).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_alphanumeric())
                    }) {
                        return Err(invalid());
                    }
                    if !keys.call0()?.contains(code)? {
                        return Err(refused(py, "unsupported", "Эта клавиша не поддерживается"));
                    }
                }
            }
            Ok("wheel") if event.len() == 3 => {
                for key in ["dx", "dy"] {
                    let n = field(event, key)?;
                    if !integer(&n) || !n.ge(-1200)? || !n.le(1200)? {
                        return Err(invalid());
                    }
                }
            }
            Ok("text") if event.len() == 2 => {
                let text = field(event, "text")?;
                if !text.is_instance_of::<PyString>() || !(1..=max_text).contains(&text.len()?) {
                    return Err(invalid());
                }
                let text = text.extract::<&str>().map_err(|_| invalid())?;
                if text.contains('\0') {
                    return Err(invalid());
                }
                units += text.encode_utf16().count();
                if units > max_text {
                    return Err(refused(
                        py,
                        "too_large",
                        "Текст в пакете длиннее 4096 UTF-16 единиц",
                    ));
                }
            }
            _ => return Err(invalid()),
        }
    }
    Ok(list.clone())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(desktop_events, m)?)
}
