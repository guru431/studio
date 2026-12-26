//! Ответы шлюзов, признаки повторяемых отказов и паспорт подключения.
use crate::schema::{at, string};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PySlice};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn gateway_message<'py>(body: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let error = at(body, &["error"]);
    let text = match error {
        Some(ref dict) if dict.is_instance_of::<PyDict>() => at(dict, &["message"]),
        other => other,
    };
    for v in [
        text,
        at(body, &["detail", "message"]),
        at(body, &["detail", "error"]),
        at(body, &["detail"]),
    ]
    .into_iter()
    .flatten()
    {
        if v.is_truthy()? {
            return Ok(Some(v.str()?.get_item(PySlice::new(
                body.py(),
                0,
                300,
                1,
            ))?));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn deployment_failure(body: &Value<'_>) -> PyResult<bool> {
    let Some(error) = at(body, &["error"]).filter(|v| v.is_instance_of::<PyDict>()) else {
        return Ok(false);
    };
    let mut failed = false;
    for key in ["type", "code"] {
        if let Some(label) = at(&error, &[key]).and_then(string) {
            match label.to_lowercase().as_str() {
                "slot_busy" | "queue_full" | "gpu_busy" => return Ok(false),
                "internal_server_error"
                | "apiconnectionerror"
                | "api_connection_error"
                | "all_deployments_in_cooldown" => failed = true,
                _ => {}
            }
        }
    }
    let reason = gateway_message(body)?
        .and_then(string)
        .unwrap_or_default()
        .to_lowercase();
    Ok((failed || reason.contains("litellm.apiconnectionerror"))
        && ![
            "slot busy",
            "slot is busy",
            "gpu busy",
            "gpu is busy",
            "queue full",
            "карта занята",
            "слот занят",
            "очередь заполнена",
        ]
        .iter()
        .any(|s| reason.contains(s)))
}

#[pyfunction]
pub fn gateway_words(
    code: i32,
    body: &Value<'_>,
    conn: &Value<'_>,
    key_place: &str,
    down: &str,
) -> PyResult<String> {
    let shared = conn.getattr("shared")?.is_truthy()? && !conn.getattr("user_id")?.is_none();
    let failure = matches!(code, 429 | 503) && deployment_failure(body)?;
    if shared {
        let prefix = if failure {
            format!("{down} ({code})")
        } else {
            format!(
                "общее подключение «{}» ответило HTTP {code}",
                conn.getattr("name")?
            )
        };
        return Ok(format!("{prefix} — обратитесь к администратору"));
    }
    let message = gateway_message(body)?.map(|s| s.to_string());
    let reason = message
        .clone()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| format!("код {code}"));
    if failure {
        return Ok(format!("{down} ({code}): {reason}"));
    }
    let name = || conn.getattr("name");
    Ok(match code {
        401 => format!(
            "ключ подключения «{}» не принят (401) — замените его: {key_place}",
            name()?
        ),
        429 => format!(
            "«{}»: слишком много запросов или исчерпан лимит (429) — {reason}",
            name()?
        ),
        402 => format!(
            "«{}»: закончились средства или лимит оплаты (402) — {reason}",
            name()?
        ),
        _ if !conn.getattr("kind")?.eq("srvllm")? && !conn.getattr("s06")?.is_truthy()? => {
            let name = name()?;
            match code {
                403 => format!("сервис «{name}» отказал ключу в доступе (403): {reason}"),
                400 => format!("сервис «{name}» отклонил запрос: {reason}"),
                404 => format!("сервис «{name}» не нашёл адрес или модель (404): {reason}"),
                502..=504 => format!("сервис «{name}» временно недоступен ({code}): {reason}"),
                _ => format!("сервис «{name}» ответил {code}: {reason}"),
            }
        }
        403 => "ключу закрыт этот маршрут шлюза".into(),
        400 => format!("шлюз отклонил запрос: {reason}"),
        409 => message
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "карта занята генерацией".into()),
        503 => format!("карта занята или недоступна: {reason}"),
        502 | 504 => format!("шлюз не дождался службы: {reason}"),
        _ => format!("шлюз ответил {code}: {reason}"),
    })
}

#[pyfunction]
pub fn cleaner_refusal(body: &Value<'_>) -> Option<(String, String)> {
    let message = at(body, &["error", "message"]).and_then(string)?;
    if !message.starts_with("Cleaner") {
        return None;
    }
    let code = at(body, &["error", "code"])
        .and_then(string)
        .unwrap_or_default();
    Some((
        code,
        trim(message.strip_prefix("Cleaner:").unwrap_or(&message))
            .chars()
            .take(300)
            .collect(),
    ))
}

#[pyfunction]
pub fn cleaner_words(
    status: i32,
    body: &Value<'_>,
    role: &str,
    key_refused: &str,
) -> PyResult<String> {
    let (code, message) = match cleaner_refusal(body) {
        Some(pair) => pair,
        None => (
            String::new(),
            gateway_message(body)?
                .map(|s| s.to_string())
                .unwrap_or_default(),
        ),
    };
    Ok(match (status,code.as_str()){
        (400,"upstream")=>"Cleaner ходит только на публичные https-адреса; локальную модель администратор может добавить в список разрешённых".into(),
        (400,"hold_tools")=>"Cleaner не принял список веб-инструментов хода — обратитесь к администратору".into(),
        (401,"client_login")=>"Cleaner не принял ключи запроса: ключ подключения пустой или начинается с ck_, либо служебный ключ не тот — проверьте ключ подключения или обратитесь к администратору".into(),
        (403,"client_role")=>role.into(),
        (401|403,_)=>key_refused.into(),
        (404,"chat")=>"Cleaner не нашёл контекст диалога — отправьте запрос ещё раз".into(),
        (429,_) | (503,"busy")=>"Cleaner занят — повторите запрос через минуту".into(),
        (503,_)=>"Cleaner: слой очистки недоступен — данные не отправлены, повторите позже".into(),
        _=>{
            let heading=if matches!(status,502|504){"Cleaner не дождался провайдера"}else{"Cleaner отклонил запрос"};
            let mut words=format!("{heading} ({status})");
            if !message.is_empty(){words.push_str(": ");words.push_str(&message);}
            words
        }
    })
}

#[pyfunction]
pub fn key_state<'py>(
    code: i32,
    body: &Value<'py>,
    labels: &Dict<'py>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let py = body.py();
    let (state, words) = match code {
        200 => ("accepted", "принят".to_owned()),
        401 | 403 => (
            if code == 401 { "refused" } else { "limited" },
            labels.as_any().get_item(code)?.extract()?,
        ),
        _ => {
            let mut words = format!("неясно: сервис ответил {code}");
            if let Some(message) = gateway_message(body)? {
                words.push_str(" — ");
                words.push_str(&message.to_string());
            }
            ("unknown", words.chars().take(limit).collect())
        }
    };
    Ok(obj!(py,"state"=>state,"code"=>code,"words"=>words))
}

#[pyfunction]
pub fn cleaner_layers(body: &Value<'_>) -> PyResult<Option<String>> {
    let no = PyBool::new(body.py(), false);
    let mut names = Vec::new();
    if let Some(checks) = at(body, &["checks"]) {
        if checks.is_truthy()? {
            for c in checks.try_iter()? {
                let c = c?;
                if at(&c, &["ok"]).is_some_and(|v| v.is(no)) {
                    names.push(
                        at(&c, &["name"])
                            .map(|v| v.to_string())
                            .unwrap_or_else(|| "None".into())
                            .chars()
                            .take(32)
                            .collect::<String>(),
                    );
                    if names.len() == 8 {
                        break;
                    }
                }
            }
        }
    }
    if names.is_empty() && !at(body, &["ok"]).is_some_and(|v| v.is(no)) {
        return Ok(None);
    }
    let words = names.join(", ");
    Ok(Some(format!(
        "Cleaner: не пройдено — {}",
        if words.is_empty() { "?" } else { &words }
    )))
}

#[pyfunction]
pub fn route_outcome(routes: &Value<'_>) -> PyResult<&'static str> {
    let mut refused = false;
    for row in routes.try_iter()? {
        let row = row?;
        if !row.get_item("reach")?.get_item("ok")?.is_truthy()? {
            return Ok("нет-ответа");
        }
        refused |= at(&row, &["key", "state"]).is_some_and(|s| s.eq("refused").unwrap_or(false));
    }
    Ok(if refused {
        "ключ-не-принят"
    } else {
        "ok"
    })
}
