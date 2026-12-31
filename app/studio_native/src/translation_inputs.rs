//! Прямые и повторные запросы перевода. Чтение файла в пуле не обращается к SQLite.
use crate::{
    document_jobs::translation_choices,
    scan_jobs::document_integer,
    scan_lifecycle::document_model,
    scan_sources::{translation_scan_ready, translation_scan_route},
    sqlite::Obj,
    translation_delivery::translation_upload_name,
    translation_intake::{
        fail, translation_is_photo, translation_layout_mime, translation_prior_input,
        translation_read_layer, translation_read_plan, translation_reader_access,
        translation_source_text,
    },
    translation_jobs::translation_name,
    translation_pieces::{translation_layout, translation_text_input},
};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Options<'py> = (Pair<'py>, Triple<'py>);
type Reader<'py> = (&'static str, String, Option<Obj<'py>>);
type Material<'py> = (Obj<'py>, String, Triple<'py>);

fn options<'py>(
    app: &Obj<'py>,
    uid: i64,
    request: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Options<'py>> {
    let py = app.py();
    let headers = request.getattr("headers")?;
    let (source, target) = if body.is_none() {
        (
            headers.call_method1("get", ("x-studio-source-lang", ""))?,
            headers.call_method1("get", ("x-studio-target-lang", ""))?,
        )
    } else {
        (body.getattr("source_lang")?, body.getattr("target_lang")?)
    };
    let settings = app.getattr("translate_text")?;
    if !translation_choices(
        &source,
        &target,
        &settings.getattr("AUTO")?,
        &settings.getattr("LANGS")?,
    )? {
        return fail(
            &app.getattr("HTTPException")?,
            422,
            "lang",
            "такого языка нет в списке",
        );
    }
    let (conn, model) = if body.is_none() {
        let header = headers.call_method1("get", ("x-studio-connection", ""))?;
        let id = document_integer(header.extract()?, 19);
        (id.into_pyobject(py)?.into_any(), document_model(&headers)?)
    } else {
        (body.getattr("connection_id")?, body.getattr("model")?)
    };
    let engine = app
        .call_method1("_source", (uid, request, conn, model))?
        .extract()?;
    Ok(((source, target), engine))
}

fn checked_text<'py>(app: &Obj<'py>, raw: &Obj<'py>, empty: &str) -> PyResult<Obj<'py>> {
    let py = app.py();
    let max = app
        .getattr("translate_text")?
        .getattr("TEXT_MAX")?
        .extract()?;
    match translation_text_input(py, raw.extract()?, max) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let code = err.value(py).str()?;
            let long = app.getattr("TOO_LONG")?;
            let message = if code == "empty" {
                empty
            } else {
                long.extract()?
            };
            fail(
                &app.getattr("HTTPException")?,
                422,
                code.extract()?,
                message,
            )
        }
        result => result,
    }
}

fn scan_route(app: &Obj<'_>, uid: i64, scan: &Obj<'_>, engine: &Triple<'_>) -> PyResult<()> {
    translation_scan_route(
        uid,
        scan,
        &engine.0,
        &engine.2,
        &app.getattr("ocr")?.getattr("_private_scan")?,
        &app.getattr("mcp_sections")?.getattr("media_source_item")?,
        &app.getattr("cleaner_route")?,
        &app.getattr("HTTPException")?,
    )
}

fn source_text<'py>(app: &Obj<'py>, source: &Obj<'py>, blocks: &Obj<'py>) -> PyResult<Obj<'py>> {
    translation_source_text(
        source,
        blocks,
        app.getattr("translate_text")?
            .getattr("TEXT_MAX")?
            .extract()?,
        &app.getattr("HTTPException")?,
        app.getattr("TOO_LONG")?.extract()?,
    )
}

#[pyfunction]
fn translation_submit<'py>(
    uid: i64,
    request: &Obj<'py>,
    body: &Obj<'py>,
    sid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("translate")?;
    let (kind, name, source, (languages, engine)) = if sid.is_none() {
        let text = checked_text(&app, &body.getattr("text")?, "введите текст")?;
        let config = options(&app, uid, request, body)?;
        let name = translation_name(text.extract()?, app.getattr("NAME_CHARS")?.extract()?);
        ("text", PyString::new(py, &name).into_any(), text, config)
    } else {
        let row = app.getattr("ocr")?.call_method1("_readable", (uid, sid))?;
        app.getattr("mcp_sections")?
            .call_method1("require_media_share", (&row,))?;
        if !row.get_item("state")?.eq("done")? {
            return fail(
                &app.getattr("HTTPException")?,
                409,
                "scan",
                "сначала завершите распознавание",
            );
        }
        let config = options(&app, uid, request, body)?;
        scan_route(&app, uid, sid, &config.1)?;
        let source = source_text(
            &app,
            &app.call_method1("_scan_source", (sid,))?,
            &py.None().into_bound(py),
        )?;
        ("file", row.get_item("name")?, source, config)
    };
    let fields = obj!(py,"kind"=>kind,"name"=>name,"source_lang"=>languages.0,
                      "target_lang"=>languages.1,"source"=>source,"scan_id"=>sid,"mcp_source"=>engine.2);
    let id = app.call_method("create", (uid, engine.0, engine.1), Some(&fields))?;
    app.call_method1("kick", (uid, kind))?;
    app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
}

#[pyfunction]
pub(super) fn translation_file_options<'py>(
    uid: i64,
    request: &Obj<'py>,
) -> PyResult<Options<'py>> {
    let py = request.py();
    options(
        py.import("translate")?.as_any(),
        uid,
        request,
        &py.None().into_bound(py),
    )
}

#[pyfunction]
fn translation_upload_plan(
    name: &Obj<'_>,
    data: &Obj<'_>,
) -> PyResult<(bool, String, String, Option<&'static str>)> {
    let py = name.py();
    let app = py.import("translate")?;
    let photo = translation_is_photo(
        data,
        &app.getattr("ocr_render")?,
        &app.getattr("HTTPException")?,
    )?;
    let suffix = if photo {
        String::new()
    } else {
        py.import("pathlib")?
            .call_method1("PurePosixPath", (name.call_method0("lower")?,))?
            .getattr("suffix")?
            .extract()?
    };
    let (stored, conversion) = translation_upload_name(name.extract()?, &suffix, photo);
    Ok((photo, stored, suffix, conversion))
}

/// Разбор файла выполняется в пуле. Выбор подключения и проверка прав до
/// и после записи файла остаются на том же потоке, что и соединение SQLite.
#[pyclass(module = "studio_native._core")]
struct TranslationUpload {
    name: String,
    #[pyo3(get)]
    stored: String,
    suffix: String,
    conversion: Option<&'static str>,
    photo: bool,
}

#[pymethods]
impl TranslationUpload {
    #[new]
    fn new(name: &Obj<'_>, data: &Obj<'_>) -> PyResult<Self> {
        let (photo, stored, suffix, conversion) = translation_upload_plan(name, data)?;
        let name = if photo {
            name.extract()?
        } else {
            stored.clone()
        };
        Ok(Self {
            name,
            stored,
            suffix,
            conversion,
            photo,
        })
    }

    #[getter]
    fn office(&self) -> Option<(&str, &'static str)> {
        self.conversion
            .filter(|&target| target == ".docx")
            .map(|target| (self.suffix.as_str(), target))
    }

    fn reader<'py>(&self, py: Python<'py>, uid: i64) -> PyResult<Reader<'py>> {
        let app = py.import("translate")?;
        if self.photo {
            return Ok((
                "photo",
                self.name.clone(),
                Some(app.call_method1("_photo_reader", (uid,))?),
            ));
        }
        let stored = PyString::new(py, &self.stored);
        translation_read_plan(
            uid,
            &stored,
            &app.getattr("documents")?.getattr("SUFFIXES")?,
            &app.getattr("sections")?.getattr("default")?,
            &app.getattr("HTTPException")?,
            app.getattr("FORMAT")?.extract()?,
        )
    }

    fn unpack<'py>(
        &self,
        data: &Obj<'py>,
        plan: (&str, &str, Obj<'py>),
        layout: bool,
    ) -> PyResult<Material<'py>> {
        let py = data.py();
        let app = py.import("translate")?;
        let (mode, name, reader) = plan;
        let none = py.None().into_bound(py);
        if self.photo {
            let render = app.getattr("ocr_render")?;
            let png = match render.call_method1("photo_png", (data,)) {
                Err(e) if e.is_instance(py, &render.getattr("ScanError")?) => {
                    let error = e.value(py);
                    return fail(
                        &app.getattr("HTTPException")?,
                        error.getattr("status")?.extract()?,
                        "format",
                        error.str()?.extract()?,
                    );
                }
                other => other?,
            };
            return Ok((png, "image/png".into(), (none.clone(), none.clone(), none)));
        }
        let bytes = if self.conversion == Some(".srt") {
            let text = app.getattr("documents")?.call_method1("_plain", (data,))?;
            app.getattr("document_layout")?
                .call_method1("from_vtt", (text,))?
                .call_method0("encode")?
        } else {
            data.clone()
        };
        let (text, pages, _) = translation_read_input(mode, name, &bytes, &reader)?;
        let (mime, source, blocks) = translation_file_body(
            &PyString::new(py, &self.stored),
            &bytes,
            &text,
            !pages.is_none(),
            layout,
        )?;
        Ok((bytes, mime, (source, pages, blocks.unwrap_or(none))))
    }

    fn before_save(
        &self,
        uid: i64,
        engine: Triple<'_>,
        reader: &Obj<'_>,
        content: Triple<'_>,
    ) -> PyResult<()> {
        translation_before_save(uid, engine, reader, self.photo || !content.1.is_none())
    }

    fn accept<'py>(
        &self,
        uid: i64,
        options: Options<'py>,
        media: &Obj<'py>,
        content: Triple<'py>,
        reader: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = media.py();
        let kind = if self.photo { "photo" } else { "file" };
        let file = (
            PyString::new(py, kind).into_any(),
            PyString::new(py, &self.name).into_any(),
            media.clone(),
        );
        translation_after_save(uid, options, file, content, reader)
    }
}

#[pyfunction]
fn translation_read_input<'py>(
    plan: &str,
    name: &str,
    data: &Obj<'py>,
    reader: &Obj<'py>,
) -> PyResult<Triple<'py>> {
    let py = data.py();
    let app = py.import("translate")?;
    let documents = app.getattr("documents")?;
    let render = app.getattr("ocr_render")?;
    let error = app.getattr("HTTPException")?;
    let none = py.None().into_bound(py);
    let read = || -> PyResult<Pair<'py>> {
        match plan {
            "scan" => {
                let pages = render.call_method1("pdf_scan_pages", (data,))?;
                app.getattr("ocr")?
                    .call_method1("plan_pages", (pages,))?
                    .extract()
            }
            "layer" => {
                let pages = render.call_method1("pdf_layer_pages", (data,))?;
                let text = translation_read_layer(
                    pages.extract()?,
                    reader,
                    &app.getattr("sections")?.getattr("unlisted")?,
                    (
                        app.getattr("chat")?.getattr("NO_OCR")?.extract()?,
                        app.getattr("SOME_SCANS")?,
                    ),
                    &error,
                )?;
                Ok((PyString::new(py, &text).into_any(), none))
            }
            _ => Ok((documents.call_method1("extract", (name, data))?, none)),
        }
    };
    let (text, pages) = match read() {
        Err(e) if e.is_instance(py, &documents.getattr("DocumentError")?) => {
            let msg = e.value(py).str()?;
            if msg.as_any().eq(documents.getattr("TOO_LONG")?)? {
                return fail(&error, 422, "too_long", app.getattr("TOO_LONG")?.extract()?);
            }
            return fail(
                &error,
                e.value(py).getattr("status")?.extract()?,
                "document",
                msg.extract()?,
            );
        }
        result => result?,
    };
    let text = if pages.is_none() {
        checked_text(&app, &text, "в файле нет текста")?
    } else {
        py.None().into_bound(py)
    };
    Ok((text, pages, reader.clone()))
}

#[pyfunction]
fn translation_file_body<'py>(
    name: &Obj<'py>,
    data: &Obj<'py>,
    text: &Obj<'py>,
    scanned: bool,
    requested: bool,
) -> PyResult<(String, Obj<'py>, Option<Obj<'py>>)> {
    let py = name.py();
    let app = py.import("translate")?;
    let ext = py
        .import("pathlib")?
        .call_method1("PurePosixPath", (name.call_method0("lower")?,))?
        .getattr("suffix")?;
    let suffix = ext.extract()?;
    let mime = translation_layout_mime(suffix, &app.getattr("chat")?.getattr("DOC_MIME")?)?;
    if !translation_layout("file", scanned, suffix, requested) {
        return Ok((mime, text.clone(), None));
    }
    let blocks = match app
        .getattr("document_layout")?
        .call_method1("layout", (suffix, data))
    {
        Err(e) if e.is_instance_of::<PyException>(py) => {
            let documents = app.getattr("documents")?;
            let message = if e.is_instance(py, &documents.getattr("DocumentError")?) {
                e.value(py).str()?.into_any()
            } else {
                documents.getattr("BROKEN")?
            };
            return fail(
                &app.getattr("HTTPException")?,
                422,
                "layout",
                message.extract()?,
            );
        }
        result => result?,
    };
    let source = source_text(&app, &py.None().into_bound(py), &blocks)?;
    Ok((mime, source, Some(blocks)))
}

fn check_reader(
    app: &Obj<'_>,
    uid: i64,
    conn: &Obj<'_>,
    reader: &Obj<'_>,
    saved: bool,
) -> PyResult<()> {
    if !conn.is_none() {
        let cleaner = app.getattr("cleaner_route")?;
        let routed = conn.getattr("routed")?.is_truthy()?
            || saved
                && cleaner
                    .call_method1("dialog_routed", (uid, conn.getattr("id")?))?
                    .is_truthy()?;
        cleaner.call_method1("refuse_ocr", (reader.get_item(0)?, routed))?;
    }
    Ok(())
}

#[pyfunction]
fn translation_before_save(
    uid: i64,
    engine: Triple<'_>,
    reader: &Obj<'_>,
    needs_ocr: bool,
) -> PyResult<()> {
    let app = reader.py().import("translate")?;
    if needs_ocr {
        check_reader(&app, uid, &engine.0, reader, false)?;
    }
    app.call_method1("_check_queue", (uid, "file"))?;
    Ok(())
}

#[pyfunction]
fn translation_after_save<'py>(
    uid: i64,
    config: Options<'py>,
    file: Triple<'py>,
    content: Triple<'py>,
    reader: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = reader.py();
    let app = py.import("translate")?;
    let ((source, target), (conn, model, mcp)) = config;
    let (kind, name, mid) = file;
    let (text, pages, blocks) = content;
    if !app
        .getattr("media")?
        .call_method1("alive", (uid, &mid))?
        .is_truthy()?
    {
        return fail(
            &app.getattr("HTTPException")?,
            409,
            "gone",
            "файл удалён во время загрузки",
        );
    }
    if !pages.is_none() || kind.eq("photo")? {
        check_reader(&app, uid, &conn, reader, true)?;
    }
    let opts = obj!(py,"name"=>name,"source_lang"=>source,"target_lang"=>target,"media_id"=>mid,
        "text"=>text,"pages"=>pages,"reader"=>reader,"kind"=>kind,"mcp_source"=>mcp,"blocks"=>blocks);
    app.call_method("_start_file", (uid, conn, model), Some(&opts))
}

fn repeat_access(app: &Obj<'_>, uid: i64, row: &Obj<'_>, engine: &Triple<'_>) -> PyResult<()> {
    app.getattr("mcp_sections")?.call_method1(
        "require_repeat_target",
        (
            uid,
            "translations",
            row.get_item("id")?,
            &engine.2,
            row.get_item("source_media_id")?,
        ),
    )?;
    scan_route(app, uid, &row.get_item("scan_id")?, engine)
}

fn require_file(app: &Obj<'_>, uid: i64, row: &Obj<'_>) -> PyResult<()> {
    let mid = row.get_item("source_media_id")?;
    if mid.is_none()
        || !app
            .getattr("media")?
            .call_method1("alive", (uid, mid))?
            .is_truthy()?
    {
        return fail(
            &app.getattr("HTTPException")?,
            409,
            "gone",
            app.getattr("FILE_GONE")?.extract()?,
        );
    }
    Ok(())
}

#[pyfunction]
pub(super) fn translation_repeat_plan<'py>(
    db: &Obj<'py>,
    uid: i64,
    row: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<(Option<Obj<'py>>, Triple<'py>)> {
    let app = db.py().import("translate")?;
    let (_, engine) = options(&app, uid, request, body)?;
    repeat_access(&app, uid, row, &engine)?;
    let sid = row.get_item("scan_id")?;
    let scanned = translation_scan_ready(db, uid, &sid, &app.getattr("_unread")?)?;
    let limits = (
        app.getattr("_scan_source")?,
        app.getattr("translate_text")?
            .getattr("TEXT_MAX")?
            .extract()?,
        app.getattr("HTTPException")?,
        app.getattr("TOO_LONG")?,
    );
    let prior = translation_prior_input(
        db,
        &row.get_item("id")?,
        row,
        body,
        &engine.2,
        scanned,
        (limits.0, limits.1, limits.2, limits.3.extract()?),
    )?;
    let new = if let Some(fields) = prior {
        let id = app.call_method("create", (uid, &engine.0, &engine.1), Some(&fields))?;
        app.call_method1(
            "kick",
            (uid, app.call_method1("lane_of", (row.get_item("kind")?,))?),
        )?;
        Some(id)
    } else {
        require_file(&app, uid, row)?;
        None
    };
    Ok((new, engine))
}

#[pyfunction]
pub(super) fn translation_repeat_file<'py>(
    uid: i64,
    row: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
    engine: Triple<'py>,
    file: Option<Triple<'py>>,
) -> PyResult<Obj<'py>> {
    let py = row.py();
    let app = py.import("translate")?;
    let kind = row.get_item("kind")?;
    let (text, pages, reader) = if kind.eq("photo")? {
        (
            py.None().into_bound(py),
            py.None().into_bound(py),
            app.call_method1("_photo_reader", (uid,))?,
        )
    } else {
        // Только чтение документа отдало управление. Доступ, маршрут и файл проверяем повторно.
        app.getattr("auth")?.call_method1("recheck", (request,))?;
        repeat_access(&app, uid, row, &engine)?;
        require_file(&app, uid, row)?;
        file.ok_or_else(|| PyValueError::new_err("missing document"))?
    };
    if !pages.is_none() || kind.eq("photo")? {
        translation_reader_access(
            uid,
            &row.get_item("id")?,
            row,
            &engine.0,
            &reader,
            &app.getattr("protected_policy")?,
            &app.getattr("cleaner_route")?,
            &app.getattr("HTTPException")?,
        )?;
    }
    let fields = obj!(py,"name"=>row.get_item("name")?,"media_id"=>row.get_item("source_media_id")?,
        "text"=>text,"pages"=>pages,"reader"=>reader,"kind"=>kind,"mcp_source"=>engine.2,
        "source_lang"=>body.getattr("source_lang")?,"target_lang"=>body.getattr("target_lang")?);
    app.call_method("_start_file", (uid, engine.0, engine.1), Some(&fields))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TranslationUpload>()?;
    m.add_function(wrap_pyfunction!(translation_submit, m)?)?;
    m.add_function(wrap_pyfunction!(translation_file_options, m)?)?;
    m.add_function(wrap_pyfunction!(translation_upload_plan, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_input, m)?)?;
    m.add_function(wrap_pyfunction!(translation_file_body, m)?)?;
    m.add_function(wrap_pyfunction!(translation_before_save, m)?)?;
    m.add_function(wrap_pyfunction!(translation_after_save, m)?)?;
    m.add_function(wrap_pyfunction!(translation_repeat_plan, m)?)?;
    m.add_function(wrap_pyfunction!(translation_repeat_file, m)?)?;
    Ok(())
}
