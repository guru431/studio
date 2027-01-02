//! Допуск просьбы к машине. Доступ участника не создаёт и не продлевает PIN-сессию.
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
use std::collections::{HashMap, HashSet};

pub(crate) fn hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

#[pyclass]
pub struct Sessions {
    seen: HashMap<String, f64>,
}

#[pymethods]
impl Sessions {
    #[new]
    fn new() -> Self {
        Self {
            seen: HashMap::new(),
        }
    }

    fn __len__(&self) -> usize {
        self.seen.len()
    }

    fn open(&mut self, session: String, now: f64) {
        self.seen.insert(session, now);
    }

    fn check(&mut self, session: &str, now: f64, idle_sec: u32, touch: bool) -> bool {
        let Some(seen) = self.seen.get_mut(session) else {
            return false;
        };
        if now - *seen > f64::from(idle_sec) {
            self.close(session);
            return false;
        }
        if touch {
            *seen = now;
        }
        true
    }

    fn close(&mut self, session: &str) {
        self.seen.remove(session);
    }

    fn clear(&mut self) {
        self.seen.clear();
    }
}

#[pyfunction]
pub fn derive_pin<'py>(
    py: Python<'py>,
    value: String,
    salt: &[u8],
) -> PyResult<Bound<'py, pyo3::types::PyBytes>> {
    use pyo3::exceptions::PyValueError;
    let params = scrypt::Params::new(14, 8, 1, 32).map_err(|_| PyValueError::new_err("scrypt"))?;
    let mut hash = [0; 32];
    py.detach(|| scrypt::scrypt(value.as_bytes(), salt, &params, &mut hash))
        .map_err(|_| PyValueError::new_err("scrypt"))?;
    Ok(pyo3::types::PyBytes::new(py, &hash))
}

// Схема операций общая с адаптерами SDK. Неизвестная операция по умолчанию закрыта
// для участника и удерживает перезапуск, пока обрабатывается.
#[pyclass(frozen)]
pub struct Policy {
    fields: HashMap<String, Vec<String>>,
    shared: HashSet<String>,
    readonly: HashSet<String>,
    safe: HashSet<String>,
    idle: u32,
}

fn string(value: &Bound<'_, PyAny>) -> Option<String> {
    value.cast::<PyString>().ok()?.extract().ok()
}

fn flag(frame: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<bool>> {
    Ok(match frame.get_item(key)? {
        None => Some(false),
        Some(v) if v.is_instance_of::<PyBool>() => Some(v.is_truthy()?),
        _ => None,
    })
}

#[pymethods]
impl Policy {
    #[new]
    fn new(
        fields: HashMap<String, Vec<String>>,
        shared: HashSet<String>,
        readonly: HashSet<String>,
        safe: HashSet<String>,
        idle: u32,
    ) -> Self {
        Self {
            fields,
            shared,
            readonly,
            safe,
            idle,
        }
    }

    fn classify(&self, frame: &Bound<'_, PyDict>) -> PyResult<(String, bool, bool, bool)> {
        let op = frame
            .get_item("op")?
            .as_ref()
            .and_then(string)
            .filter(|s| s == "open" || self.fields.contains_key(s))
            .unwrap_or_else(|| "?".into());
        let safe = self.safe.contains(&op);
        let tracked = self.fields.contains_key(&op) && !op.starts_with("software_");
        let blocking = op != "?" && !safe;
        Ok((op, tracked, blocking, safe))
    }

    /// Проверки в порядке протокола. Код отказа возвращается без текста или полей просьбы.
    fn admit(
        &self,
        frame: &Bound<'_, PyDict>,
        op: &str,
        sessions: &mut Sessions,
        now: f64,
        exiting: bool,
        restarting: bool,
    ) -> PyResult<&'static str> {
        let id = frame
            .get_item("id")?
            .as_ref()
            .and_then(string)
            .unwrap_or_default();
        let session = frame
            .get_item("session")?
            .as_ref()
            .and_then(string)
            .unwrap_or_default();
        if !hex(&id, 16) || !hex(&session, 32) {
            return Ok("invalid");
        }
        let idle = match frame.get_item("idle_sec")? {
            None => self.idle,
            Some(i) if i.is_exact_instance_of::<PyInt>() => i.extract::<u32>().unwrap_or_default(),
            _ => return Ok("invalid"),
        };
        if !(60..=604800).contains(&idle) || flag(frame, "passive")?.is_none() {
            return Ok("invalid");
        }
        let scope = frame.get_item("shared_projects")?.filter(|v| !v.is_none());
        if let Some(value) = &scope {
            let Ok(list) = value.cast::<PyList>() else {
                return Ok("invalid");
            };
            if !(1..=1000).contains(&list.len()) {
                return Ok("invalid");
            }
            let project = frame.get_item("project")?.as_ref().and_then(string);
            let mut found = false;
            for item in list.iter() {
                let Some(pid) = string(&item).filter(|s| hex(s, 16)) else {
                    return Ok("invalid");
                };
                found |= Some(&pid) == project.as_ref();
            }
            if !self.shared.contains(op)
                || (!matches!(op, "projects" | "activity")
                    && (!found
                        || !self
                            .fields
                            .get(op)
                            .is_some_and(|fields| fields.iter().any(|f| f == "project"))))
            {
                return Ok("closed");
            }
        }
        match flag(frame, "shared_readonly")? {
            None => return Ok("invalid"),
            Some(true) if scope.is_none() || !self.readonly.contains(op) => return Ok("closed"),
            _ => {}
        }
        if exiting
            && !self.safe.contains(op)
            && !matches!(op, "mirror_chunk" | "mirror_apply" | "mirror_abort")
        {
            return Ok("exiting");
        }
        if restarting && !matches!(op, "agent_update_status" | "agent_update_cancel") {
            return Ok("restarting");
        }
        if op == "open" {
            return Ok("");
        }
        if scope.is_none() && !sessions.check(&session, now, idle, false) {
            return Ok("closed");
        }
        if !self.fields.contains_key(op) {
            return Ok("invalid");
        }
        Ok("")
    }

    fn busy(
        &self,
        op: &str,
        software_busy: bool,
        updating: bool,
        bridge_busy: bool,
    ) -> &'static str {
        if software_busy
            && (matches!(
                op,
                "turn" | "chat_fork" | "message_delete" | "agent_update" | "mirror_begin"
            ) || updating
                && !matches!(
                    op,
                    "computer_info"
                        | "terminal_info"
                        | "self_check"
                        | "agent_log"
                        | "software_versions"
                        | "software_update"
                        | "software_update_cancel"
                        | "agent_update_status"
                        | "agent_update_cancel"
                )
                && !op.starts_with("desktop_"))
        {
            return "software";
        }
        if bridge_busy
            && matches!(
                op,
                "turn"
                    | "save"
                    | "file_operation"
                    | "file_upload"
                    | "worktree_create"
                    | "project_create"
                    | "chat_fork"
                    | "desktop_start"
                    | "terminal_io"
                    | "mcp_save"
                    | "usage_reset"
                    | "mirror_begin"
                    | "studio_install"
                    | "message_delete"
            )
        {
            return "restarting";
        }
        ""
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn idle_and_reconnect() {
        let mut s = Sessions::new();
        s.open("a".into(), 1.);
        assert!(s.check("a", 61., 60, false));
        assert!(!s.check("a", 62., 60, true));
        assert!(!s.check("a", 63., 3600, true));
        s.open("a".into(), 100.);
        assert!(s.check("a", 160., 60, true));
        assert!(s.check("a", 220., 60, false));
        s.clear();
        assert!(!s.check("a", 221., 60, true));
    }

    #[test]
    fn strict_ids() {
        assert!(hex("abcdef0123456789", 16));
        for id in ["ABCDEF0123456789", "abcdef0123456789\n", "a", ""] {
            assert!(!hex(id, 16));
        }
    }
}
