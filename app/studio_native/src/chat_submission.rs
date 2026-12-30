//! Подача хода API и MCP. Проверка после ожидания, запись обоих сообщений
//! и квитанции выполняются на одном соединении в транзакции вызывающей стороны.
use crate::dialog_assets::dialog_transcript_consent;
use crate::dialog_state::dialog_last_user;
use crate::dialog_store::{
    dialog_save_turn, dialog_start_variant, dialog_stream_limit, dialog_write_user,
};
use crate::dialog_turns::turn_parameters;
use crate::sqlite::{Obj, write};
use crate::turn_acceptance::{
    accept_message, turn_current_route, turn_dialog_uploads, turn_mcp_uploads, turn_verify_request,
};
use crate::turn_preparation::turn_context_plan;
use crate::turn_start::{turn_profile_settings, turn_source_tools};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Budget = (Option<i64>, f64, i64);
type Dict<'py> = Bound<'py, PyDict>;

pub(super) fn rejected<'py>(
    app: &Obj<'py>,
    status: u16,
    code: &str,
    message: impl IntoPyObject<'py>,
) -> PyResult<PyErr> {
    let detail = obj!(app.py(),"code"=>code,"message"=>message);
    Ok(PyErr::from_value(
        app.call_method1("HTTPException", (status, detail))?,
    ))
}

fn protected(app: &Obj<'_>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(app.getattr("mcp_client")?.call_method1(
        "refused",
        (app.getattr("PROTECTED_OUT")?, "protected"),
    )?))
}

pub(super) fn streams_full(app: &Obj<'_>, limit: usize) -> PyResult<PyErr> {
    rejected(
        app,
        429,
        "streams",
        format!(
            "Сразу идёт не больше {limit} ответов в разных диалогах — дождитесь одного из них или остановите"
        ),
    )
}

#[pyfunction]
pub(super) fn chat_api_input<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Four<'py>> {
    let app = uid.py().import("chat")?;
    let conn = app.call_method1("_chat_connection", (uid, row.get_item("connection_id")?))?;
    if conn.is_none() {
        return Err(rejected(
            &app,
            409,
            "no_connection",
            "выберите подключение диалога",
        )?);
    }
    if row.get_item("protected_used")?.is_truthy()?
        && !app
            .getattr("protected_policy")?
            .call_method1("api_model_trusted", (&conn,))?
            .is_truthy()?
    {
        return Err(protected(&app)?);
    }
    let model = row.get_item("model")?;
    if !model.is_truthy()? {
        return Err(rejected(&app, 409, "no_model", "выберите модель диалога")?);
    }
    app.call_method1("_admit", (uid, &conn, &model, row.get_item("mcp_ids")?))?;
    let handlers = (
        app.getattr("_edit_target")?,
        app.getattr("_free_attachments")?,
        app.getattr("_edit_files")?,
        app.getattr("_attachments")?,
        app.getattr("_validate_turn")?,
    );
    let (edit, files) = turn_dialog_uploads(uid, row, &conn, body, handlers)?;
    Ok((conn, model, edit, files))
}

#[pyfunction]
pub(super) fn chat_api_route<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    uploads: Pair<'py>,
    target: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("chat")?;
    let (edit, files) = uploads;
    app.call_method1("_busy", (chat,))?;
    let conn = target.0.clone();
    let handlers = (
        app.getattr("_chat_row")?,
        app.getattr("_chat_pair")?,
        app.getattr("_cleaner_messages")?,
        app.getattr("cleaner")?,
        app.getattr("model_options")?.getattr("get")?,
    );
    let Some(route) = turn_current_route(uid, chat, body, &files, target, handlers)? else {
        return Err(rejected(
            &app,
            409,
            "changed",
            "Модель диалога изменилась — отправьте запрос заново",
        )?);
    };
    let (preview, model, limit, via): Four<'py> = route.extract()?;
    let scans = app.call_method1(
        "_pending_scans",
        (uid, chat, files, edit, body.getattr("edit")?),
    )?;
    if scans.is_truthy()? && via.eq("browser")? {
        return Err(rejected(&app, 409, "not_ready", app.getattr("NOT_READY")?)?);
    }
    let free = app.call_method1("_consent_free", (conn, &model))?;
    Ok((preview, model, limit, via, scans, free)
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
fn chat_mcp_input<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    previous: &Obj<'py>,
    body: &Obj<'py>,
    item: &Obj<'py>,
    tool: &Obj<'py>,
    controls: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let py = uid.py();
    let app = py.import("chat")?;
    let mcp = app.getattr("mcp_client")?;
    let chat = previous.get_item("id")?;
    let sid = previous.get_item("mcp_model_sid")?;
    let row = app.call_method1("_chat_row", (uid, &chat))?;
    if !row.get_item("mcp_model_sid")?.eq(&sid)?
        || !row.get_item("model")?.eq(previous.get_item("model")?)?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            (
                "Модель диалога изменилась — отправьте запрос заново",
                "changed",
            ),
        )?));
    }
    if row.get_item("protected_used")?.is_truthy()?
        && !app
            .getattr("protected_policy")?
            .call_method1("mcp_model_trusted", (mcp.call_method1("row", (uid, sid))?,))?
            .is_truthy()?
    {
        return Err(protected(&app)?);
    }
    let receipt = app.call_method1("_turn_receipt", (&chat, body.getattr("request_id")?, body))?;
    if receipt.is_truthy()? {
        return Ok((receipt, py.None().into_bound(py)));
    }
    app.call_method1("_busy", (&chat,))?;
    let handlers = (
        controls.clone(),
        app.getattr("web")?.getattr("tools_for")?,
        app.getattr("mcp_sources")?.getattr("dialog_servers")?,
    );
    let uploads = turn_mcp_uploads(uid, &row, body, item, tool, &app, handlers)?;
    if dialog_stream_limit(db, uid, app.getattr("USER_STREAMS")?.extract()?)? {
        return Err(rejected(
            &app,
            429,
            "streams",
            "Дождитесь завершения ответов в других диалогах",
        )?);
    }
    app.getattr("operations")?.call_method1("check", (uid,))?;
    let scans = if uploads.get_item(2)?.is_truthy()? {
        app.call_method1(
            "_pending_scans",
            (
                uid,
                &chat,
                uploads.get_item(1)?,
                uploads.get_item(0)?,
                body.getattr("edit")?,
            ),
        )?
    } else {
        PyList::empty(py).into_any()
    };
    Ok((receipt, (row, uploads, scans).into_pyobject(py)?.into_any()))
}

// Варианты разделяют запись и расчёт окна, но порядок получения согласия
// и состав параметров подключения у API и MCP различаются.
enum Route<'py> {
    Api {
        conn: Obj<'py>,
        via: Obj<'py>,
        free: bool,
    },
    Mcp {
        item: Obj<'py>,
        endpoint: Obj<'py>,
        attached: bool,
        tools: Pair<'py>,
    },
}

struct Turn<'py> {
    uid: Obj<'py>,
    row: Obj<'py>,
    model: Obj<'py>,
    edit: Obj<'py>,
    files: Obj<'py>,
    scans: Obj<'py>,
    protected: Obj<'py>,
    budget: Budget,
    route: Route<'py>,
}

impl<'py> Turn<'py> {
    fn save(
        self,
        app: &Obj<'py>,
        db: &Obj<'py>,
        body: &Obj<'py>,
        ids: Pair<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let (now, answer) = ids;
        let Self {
            uid,
            row,
            model,
            edit,
            files,
            scans,
            protected,
            budget: (limit, rate, spec),
            route,
        } = self;
        let chat = row.get_item("id")?;
        let (content, mark): Pair<'py> = app
            .getattr("chat_skills")?
            .call_method1("apply", (&uid, body, &edit))?
            .extract()?;
        app.getattr("chat_pending")?
            .call_method1("supersede", (&chat,))?;
        let (conn, via, approve, recipient, external) = match &route {
            Route::Api { conn, via, free } => (
                conn.clone(),
                via.clone(),
                (!*free, py.None().into_bound(py)),
                app.getattr("connections")?.getattr("chat_recipient")?,
                None,
            ),
            Route::Mcp {
                item,
                endpoint,
                attached,
                ..
            } => (
                py.None().into_bound(py),
                PyString::new(py, "server").into_any(),
                (*attached, endpoint.clone()),
                py.None().into_bound(py),
                Some(item),
            ),
        };
        let options = obj!(py,"user_id"=>&uid,"chat_id"=>&chat,"message_id"=>&answer,"conn"=>&conn,"model"=>&model,"limit"=>limit,"scans"=>&scans);
        let role = app.getattr("_role")?;
        let base = app.getattr("chat_system")?.getattr("base")?;
        let mut api = None;
        let mut prompt = None;
        let (kinds, sources) = if let Route::Mcp { tools, .. } = &route {
            tools.clone()
        } else {
            let profile = (
                role.clone(),
                base.clone(),
                app.getattr("profiles")?.getattr("request_params")?,
                app.getattr("reasoning_options")?,
            );
            let (system, thinking, sampling, params): Four<'py> =
                turn_profile_settings(&uid, &row, &conn, &model, profile)?.extract()?;
            prompt = Some(system);
            let tools = turn_source_tools(
                &uid,
                &row,
                &conn,
                true,
                &protected,
                &app.getattr("web")?.getattr("tools_for")?,
                &app.getattr("mcp_sources")?.getattr("dialog_servers")?,
            )?;
            let explicit = app
                .getattr("mcp_client")?
                .call_method1("present", (&uid, row.get_item("mcp_ids")?))?;
            options.set_item("mcp_explicit", explicit)?;
            options.set_item("thinking", thinking)?;
            options.set_item("sampling", sampling)?;
            options.set_item("params", params)?;
            options.set_item("ratio", rate)?;
            options.set_item("spec_size", spec)?;
            api = Some((
                app.getattr("compose")?,
                app.getattr("profiles")?.getattr("max_images")?,
                app.getattr("_known_links")?,
            ));
            tools
        };
        let write = || -> PyResult<Obj<'py>> {
            let (mid, removed) = if edit.is_none() {
                (
                    app.getattr("uuid")?.call_method0("uuid4")?.getattr("hex")?,
                    PyTuple::empty(py).into_any(),
                )
            } else {
                (
                    edit.get_item("id")?,
                    body.getattr("edit")?.getattr("remove_attachment_ids")?,
                )
            };
            let target = (mid.clone(), edit, removed);
            if !dialog_write_user(
                db,
                &chat,
                target,
                (content, mark.clone()),
                (via.clone(), model.clone()),
                &now,
                files.cast()?,
            )? {
                return Err(PyErr::from_value(
                    app.call_method1("_gone", ("вложения нет или оно уже отправлено",))?,
                ));
            }
            Ok(mid)
        };
        let variant = || -> PyResult<Obj<'py>> {
            let latest = dialog_last_user(db, &chat)?;
            match dialog_start_variant(db, &chat, &latest)? {
                Some(id) => Ok(id),
                None => Err(rejected(app, 409, "nothing", "нечего переспрашивать")?),
            }
        };
        let approval = || -> PyResult<(bool, Obj<'py>)> {
            if !approve.0 {
                return Ok((false, py.None().into_bound(py)));
            }
            let endpoint = if conn.is_none() {
                approve.1
            } else {
                recipient.call1((&conn, &model))?
            };
            let confirmed = body.getattr("external_ok")?.is_truthy()?;
            let (required, value) =
                dialog_transcript_consent(db, &chat, &endpoint, &model, confirmed)?;
            Ok((required, value.into_bound_py_any(py)?))
        };
        let Some((mid, consent)) =
            accept_message(db, &chat, body, conn.is_none(), write, variant, approval)?
        else {
            if let Some(item) = external {
                let name = item.get_item("name")?;
                return Err(rejected(
                    app,
                    409,
                    "external",
                    format!("Расшифровка уйдёт в MCP «{name}» — подтвердите"),
                )?);
            }
            return Err(PyErr::from_value(app.call_method1("_external", (&conn,))?));
        };
        let system = match prompt {
            Some(text) => text,
            None => base.call1((
                &uid,
                py.None(),
                role.call1((&uid, row.get_item("role_id")?))?,
                row.get_item("project_id")?,
            ))?,
        };
        app.call_method1(
            "_web_consent",
            (&chat, &row, body.getattr("web_ok")?, &now, &kinds, &sources),
        )?;
        let handlers = (
            app.getattr("knowledge")?,
            app.getattr("_max_images")?,
            app.getattr("_excerpt_plan")?,
            app.getattr("_can_summarize")?,
        );
        let budget = (limit, rate, spec, app.getattr("RESERVE_TOKENS")?.extract()?);
        let (cut, search, messages, known, tokens) = turn_context_plan(
            (uid.clone(), chat.clone(), mid.clone()),
            (conn, model.clone(), protected.clone()),
            (system.clone(), scans, kinds.clone()),
            budget,
            handlers,
            api,
        )?;
        if let Some(tokens) = tokens {
            if external.is_none() {
                app.getattr("log")?.call_method1(
                    "info",
                    (
                        "чат %s: ход не помещается в контекст (~%d токенов)",
                        chat.cast::<PyString>()?
                            .to_cow()?
                            .chars()
                            .take(8)
                            .collect::<String>(),
                        tokens,
                    ),
                )?;
            }
            return Err(PyErr::from_value(
                app.call_method1("_too_big", (tokens, limit))?,
            ));
        }
        if external.is_none() && via.eq("server")? {
            let maximum = app.getattr("USER_STREAMS")?.extract()?;
            if dialog_stream_limit(db, &uid, maximum)? {
                app.getattr("log")?.call_method1(
                    "info",
                    (
                        "чат %s: ход отклонён — у пользователя идёт предел ответов",
                        chat.cast::<PyString>()?
                            .to_cow()?
                            .chars()
                            .take(8)
                            .collect::<String>(),
                    ),
                )?;
                return Err(streams_full(app, maximum)?);
            }
        }
        dialog_save_turn(
            db,
            &row,
            body,
            (
                mark,
                app.getattr("TITLE_CHARS")?.extract()?,
                py.None().into_bound(py),
            ),
            (mid.clone(), answer),
            (via, model),
            (now, consent, protected),
        )?;
        options.set_item("user_message_id", mid)?;
        options.set_item("tools", kinds)?;
        options.set_item("mcp_ids", sources)?;
        options.set_item("system", system)?;
        options.set_item("cut", cut)?;
        options.set_item("search", search)?;
        options.set_item("messages", messages)?;
        options.set_item("known", known)?;
        Ok(options)
    }
}

#[pyfunction]
pub(super) fn chat_submit_api<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    target: (Obj<'py>, Obj<'py>, Obj<'py>, bool),
    input: Four<'py>,
    budget: Budget,
) -> PyResult<Dict<'py>> {
    let app = db.py().import("chat")?;
    let (conn, model, via, free) = target;
    let (files, scans, now, answer) = input;
    let fresh = app.call_method1("_chat_row", (uid, row.get_item("id")?))?;
    let checks = (
        app.getattr("_chat_connection")?,
        app.getattr("_admit")?,
        app.getattr("protected_policy")?
            .getattr("api_model_trusted")?,
        app.getattr("_free_attachments")?,
        app.getattr("_edit_target")?,
    );
    let current = turn_verify_request(uid, row, &fresh, &conn, body, &files, checks)?;
    if current.eq("changed")? {
        return Err(rejected(
            &app,
            409,
            "changed",
            "Подключение изменилось — повторите запрос",
        )?);
    }
    if current.eq("protected")? {
        return Err(protected(&app)?);
    }
    if current.eq("edit_stale")? {
        return Err(rejected(
            &app,
            409,
            "edit_stale",
            "диалог изменился — откройте сообщение заново",
        )?);
    }
    let (edit, files): Pair<'py> = current.extract()?;
    let turn = Turn {
        uid: uid.clone(),
        protected: fresh.get_item("protected_used")?,
        row: fresh,
        model,
        edit,
        files,
        scans,
        budget,
        route: Route::Api { conn, via, free },
    };
    turn.save(&app, db, body, (now, answer))
}

#[pyfunction]
fn chat_submit_mcp<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    item: &Obj<'py>,
    input: Triple<'py>,
    limit: Option<i64>,
    ids: Pair<'py>,
) -> PyResult<Dict<'py>> {
    let app = db.py().import("chat")?;
    let (row, uploads, scans) = input;
    let turn = Turn {
        uid: uid.clone(),
        model: row.get_item("model")?,
        row,
        edit: uploads.get_item(0)?,
        files: uploads.get_item(1)?,
        scans,
        protected: uploads.get_item(4)?,
        budget: (limit, app.getattr("DEFAULT_RATIO")?.extract()?, 0),
        route: Route::Mcp {
            item: item.clone(),
            endpoint: uploads.get_item(3)?,
            attached: uploads.get_item(2)?.is_truthy()?,
            tools: (uploads.get_item(5)?, uploads.get_item(6)?),
        },
    };
    turn.save(&app, db, body, ids)
}

#[pyfunction]
fn chat_mcp_stream<'py>(
    options: &Dict<'py>,
    input: Triple<'py>,
    tool: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = options.py();
    let app = py.import("chat")?;
    let (row, uploads, _) = input;
    let model = row.get_item("model")?;
    let (thinking, reasoning): Pair<'py> = app
        .call_method1("reasoning_options", (py.None(), model, &row, tool))?
        .extract()?;
    let (sampling, params) = turn_parameters(
        &PyDict::new(py),
        &row.get_item("sampling")?,
        reasoning.cast()?,
        false,
    )?;
    let explicit = app.getattr("mcp_client")?.call_method1(
        "present",
        (
            options.as_any().get_item("user_id")?,
            row.get_item("mcp_ids")?,
        ),
    )?;
    let endpoint = uploads.get_item(3)?.cast_into::<PyTuple>()?;
    options.set_item("mcp_model_sid", row.get_item("mcp_model_sid")?)?;
    options.set_item("mcp_model_target", endpoint.get_slice(2, endpoint.len()))?;
    options.set_item("mcp_model_tool", tool)?;
    options.set_item("mcp_explicit", explicit)?;
    options.set_item("thinking", thinking)?;
    options.set_item("sampling", sampling)?;
    options.set_item("params", params)?;
    if options.as_any().get_item("tools")?.is_truthy()? {
        options.set_item(
            "known",
            app.call_method1("_known_links", (row.get_item("id")?,))?,
        )?;
    }
    app.call_method("StreamTask", (), Some(options))
}

/// Повторный допуск после чтения каталога и окна MCP. Поток запускаем только после COMMIT.
#[pyfunction]
pub(super) fn chat_mcp_post<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    item: &Obj<'py>,
    tool: &Obj<'py>,
    limit: Option<i64>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let chat = py.import("chat")?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    chat.getattr("auth")?.call_method1("recheck", (request,))?;
    let controls = py.import("mcp_sections")?.getattr("chat_controls")?;
    let (receipt, input) = chat_mcp_input(db, &uid, row, body, item, tool, &controls)?;
    if !receipt.is_none() {
        let out = obj!(py, "replayed"=>true);
        out.call_method1("update", (receipt,))?;
        return Ok(out.into_any());
    }
    let prepared: Triple<'_> = input.extract()?;
    let ids = (
        chat.getattr("clock")?.call_method0("NOW")?,
        chat.getattr("uuid")?
            .call_method0("uuid4")?
            .getattr("hex")?,
    );
    let options = write(db, false, || {
        chat_submit_mcp(db, &uid, body, item, prepared.clone(), limit, ids)
    })?;
    let task = chat_mcp_stream(&options, prepared, tool)?;
    chat.call_method1(
        "_start_stream",
        (&task, task.getattr("user_message_id")?, request),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_mcp_post, m)?)?;
    m.add_function(wrap_pyfunction!(chat_api_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_api_route, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mcp_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_submit_api, m)?)?;
    m.add_function(wrap_pyfunction!(chat_submit_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mcp_stream, m)?)?;
    Ok(())
}
