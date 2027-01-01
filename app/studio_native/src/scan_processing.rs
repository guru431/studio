//! Ввод документов, очередь страниц OCR и безопасная запись результатов после ожидания.
use crate::{
    document_batches::{document_list_filter, scan_saved_boxes},
    document_dispatch::{scan_complete_page, scan_line_pages},
    scan_history::scan_edit_page,
    scan_intake::{document_stem, scan_selection, scan_tiff_input},
    scan_jobs::scan_input,
    scan_lifecycle::file_pages,
    scan_pipeline::{scan_edited, scan_progress},
    scan_review::ScanReview,
    scan_sources::scan_page_access,
    scan_updates::{
        scan_attach_page, scan_fail_publication, scan_first_page, scan_job_detail,
        scan_save_coordinates, scan_update_name, scan_waiting_pages,
    },
    sqlite::{Obj, write},
    translation_intake::fail,
    translation_pieces::translation_preview_ids,
};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Page<'py> = (Obj<'py>, String);
type Plan<'py> = (String, Vec<Page<'py>>, Option<ScanReview>);
type ResultPage<'py> = (Option<String>, Obj<'py>, Option<String>);

#[pyfunction]
fn scan_inspect<'py>(
    files: &Bound<'py, PyList>,
    bounds: (Option<usize>, Option<usize>, &str),
) -> PyResult<(Obj<'py>, Vec<String>)> {
    let py = files.py();
    let app = py.import("ocr")?;
    let render = app.getattr("ocr_render")?;
    let kind = scan_input(files.extract()?);
    let many = app.getattr("TOO_MANY_PAGES")?;
    let messages = (many.extract()?, app.getattr("BAD_RANGE")?);
    let error = app.getattr("_Range")?;
    if kind == "tiff" {
        let bytes = app.getattr("documents")?.getattr("DOC_MAX")?.extract()?;
        let (pages, formats) = scan_tiff_input(files, bounds, &render, bytes, &error, messages)?;
        return Ok((pages, formats.into_iter().map(str::to_owned).collect()));
    }
    file_pages(
        kind,
        files,
        |total| {
            let values = scan_selection(
                total.extract()?,
                bounds,
                false,
                render.getattr("PAGES_MAX")?.extract()?,
                &error,
                messages,
            )?;
            Ok(PyList::new(py, values)?.into_any())
        },
        &render.getattr("pdf_page_count")?,
        &render.getattr("check_photo")?,
        &render.getattr("ScanError")?,
        (
            app.getattr("FORMAT")?.extract()?,
            render.getattr("BROKEN")?.extract()?,
        ),
    )
}

fn read_error<'py>(app: &Obj<'py>, error: PyErr, translation: bool) -> PyResult<Obj<'py>> {
    let py = app.py();
    let http = app.getattr("HTTPException")?;
    let missing = if error.is_instance(py, &http) {
        let exc = error.value(py);
        if !exc.getattr("status_code")?.eq(404)? {
            if translation {
                return Err(error);
            }
            return Err(PyErr::from_value(app.call_method1(
                "OcrError",
                (exc.getattr("detail")?.get_item("message")?,),
            )?));
        }
        true
    } else if error.is_instance_of::<PyOSError>(py) {
        error.is_instance_of::<PyFileNotFoundError>(py)
    } else {
        return Err(error);
    };
    match (translation, missing) {
        (true, true) => fail(&http, 409, "gone", app.getattr("FILE_GONE")?.extract()?),
        (true, false) => fail(&http, 503, "storage", "хранилище недоступно"),
        (false, true) => Err(PyErr::from_value(
            app.call_method1("_Missing", ("файл документа удалён",))?,
        )),
        (false, false) => Err(PyErr::from_value(
            app.call_method1("OcrError", ("хранилище недоступно",))?,
        )),
    }
}

// Права и поиск строки — на соединении цикла событий. Физическое чтение происходит в пуле.
#[pyfunction]
pub(super) fn document_media_path<'py>(
    uid: i64,
    file: &Obj<'py>,
    translation: bool,
) -> PyResult<Obj<'py>> {
    let app = file
        .py()
        .import(if translation { "translate" } else { "ocr" })?;
    app.getattr("media")?
        .call_method1("path", (uid, file))
        .or_else(|e| read_error(&app, e, translation))
}

#[pyfunction]
fn document_media_bytes<'py>(file: &Obj<'py>, translation: bool) -> PyResult<Obj<'py>> {
    file.call_method0("read_bytes").or_else(|e| {
        let app = file
            .py()
            .import(if translation { "translate" } else { "ocr" })?;
        read_error(&app, e, translation)
    })
}

#[pyfunction]
fn scan_render_input<'py>(data: &Obj<'py>, index: Option<usize>) -> PyResult<Option<Obj<'py>>> {
    let py = data.py();
    let render = py.import("ocr_render")?;
    let result = if let Some(page) = index {
        render.call_method1("render_page", (data, page))
    } else {
        render.call_method1("photo_png", (data,))
    };
    match result {
        Err(err) if err.is_instance(py, &render.getattr("ScanError")?) => Ok(None),
        other => other.map(Some),
    }
}

#[pyfunction]
pub(super) fn scan_retain_page<'py>(
    db: &Obj<'py>,
    job: &Obj<'py>,
    page: &Obj<'py>,
    media: &Obj<'py>,
    linked: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    scan_attach_page(db, media, &job.getattr("id")?, &page.get_item("n")?)?;
    let old = page.get_item("media_id")?;
    Ok(
        (old.is_truthy()? && !linked.call1((job.getattr("user_id")?, &old))?.is_truthy()?)
            .then_some(old),
    )
}

#[pyfunction]
pub(super) fn scan_page_plan<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    layer: bool,
) -> PyResult<Plan<'py>> {
    let py = db.py();
    let id = row.get_item("id")?;
    let name = row.get_item("name")?.extract::<String>()?;
    let mut tasks = Vec::new();
    if layer {
        let app = py.import("ocr")?;
        let pages = scan_line_pages(db, &id, app.getattr("LINES_WANTED")?.extract()?)?;
        let total = pages.len()?;
        let label = app.getattr("LINES")?;
        for (index, page) in pages.try_iter()?.enumerate() {
            tasks.push((page?, format!("{label} · стр. {} из {total}", index + 1)));
        }
        return Ok((document_stem(&name).to_owned(), tasks, None));
    }
    let pages = scan_waiting_pages(db, &id)?;
    let first = scan_first_page(db, &id)?;
    let total = row.get_item("pages")?;
    let (stem, retries) = scan_progress(&name, pages.len()?);
    let quality = py.import("ocr_quality")?;
    let review = ScanReview::new(
        retries,
        quality.getattr("MIN_GLYPHS")?.extract()?,
        (
            quality.getattr("TRUNCATED")?.extract()?,
            quality.getattr("SHORT")?.extract()?,
        ),
    );
    // Диапазон PDF может начинаться не с первой страницы. В ленте нужна позиция в документе.
    for page in pages.try_iter()? {
        let page = page?;
        let index = page.get_item("n")?.sub(&first)?.add(1)?;
        tasks.push((page, format!("распознаю · стр. {index} из {total}")));
    }
    Ok((stem.to_owned(), tasks, Some(review)))
}

#[pyfunction]
fn scan_page_raster<'py>(png: &Obj<'py>, render: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if render.call_method1("is_blank", (png,))?.is_truthy()? {
        return Ok(None);
    }
    // Для распознавания исправляем наклон, в предпросмотре и выгрузке оставляем исходный растр.
    render.call_method1("deskew", (png,)).map(Some)
}

#[pyfunction]
pub(super) fn scan_page_stage(db: &Obj<'_>, job: &Obj<'_>, stage: &Obj<'_>) -> PyResult<()> {
    job.setattr("stage", stage)?;
    scan_job_detail(db, stage, &job.getattr("id")?)
}

#[pyfunction]
pub(super) fn scan_record_answer(
    db: &Obj<'_>,
    job: &Obj<'_>,
    n: i64,
    mut review: PyRefMut<'_, ScanReview>,
    failure: &Obj<'_>,
    reply: Option<ResultPage<'_>>,
) -> PyResult<()> {
    let py = db.py();
    let none = py.None().into_bound(py);
    let (state, text, reason, original) = if let Some((text, reason, corrected)) = reply {
        let (state, text, original) = review.page(n, text, &reason, corrected)?;
        (state, text, reason, original)
    } else if failure.is_none() {
        ("blank", None, none.clone(), None)
    } else {
        ("failed", None, failure.clone(), None)
    };
    let value = |text: Option<String>| {
        text.map_or_else(|| none.clone(), |s| PyString::new(py, &s).into_any())
    };
    scan_complete_page(
        db,
        &job.getattr("id")?,
        n,
        state,
        &value(text),
        &reason,
        &value(original),
    )
}

#[pyfunction]
pub(super) fn scan_record_lines(
    db: &Obj<'_>,
    job: &Obj<'_>,
    page: &Obj<'_>,
    content: &str,
    scale: u32,
) -> PyResult<()> {
    let boxes = scan_saved_boxes(db.py(), content, scale)?;
    scan_save_coordinates(db, &boxes, &job.getattr("id")?, &page.get_item("n")?)
}

#[pyfunction]
pub(super) fn scan_publish(
    db: &Obj<'_>,
    job: &Obj<'_>,
    outcome: (Obj<'_>, Obj<'_>, Obj<'_>),
) -> PyResult<()> {
    let py = db.py();
    let app = py.import("ocr")?;
    let id = job.getattr("id")?;
    let finish = app.call_method1("_finish", (&id, outcome.0, outcome.1, outcome.2));
    let result = match finish {
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyException>(py) => (|| -> PyResult<()> {
            let code = id.extract::<String>()?.chars().take(8).collect::<String>();
            app.getattr("log")?.call_method1(
                "error",
                (
                    "распознавание %s: итог не записан (%s)",
                    code,
                    e.get_type(py).getattr("__name__")?,
                ),
            )?;
            let message = app.getattr("SAVE_FAILED")?;
            let failed = scan_fail_publication(
                db,
                &message,
                &app.getattr("clock")?.call_method0("NOW")?,
                &id,
            )?;
            if failed.is_truthy()? {
                app.call_method1(
                    "_attachment",
                    (
                        failed.get_item("attachment_id")?,
                        app.call_method1("attachment_marker", (message,))?,
                    ),
                )?;
            }
            Ok(())
        })(),
        other => other.map(|_| ()),
    };
    app.getattr("JOBS")?.call_method1("pop", (&id, py.None()))?;
    result
}

#[pyfunction]
pub(super) fn scan_change_name<'py>(
    db: &Obj<'py>,
    uid: i64,
    sid: &Obj<'py>,
    raw: &Obj<'py>,
) -> PyResult<()> {
    let py = db.py();
    let app = py.import("ocr")?;
    let docs = app.getattr("documents")?;
    let row = app.call_method1("_row", (uid, sid))?;
    let name = match docs.call_method1(
        "rename",
        (raw, row.get_item("name")?, docs.getattr("NAME_MAX")?),
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return fail(
                &app.getattr("HTTPException")?,
                422,
                "input",
                e.value(py).str()?.extract()?,
            );
        }
        other => other?,
    };
    scan_update_name(db, &name, sid)
}

#[pyfunction]
fn scan_change_text(uid: i64, sid: &Obj<'_>, n: i64, raw: &Obj<'_>) -> PyResult<()> {
    let py = sid.py();
    let app = py.import("ocr")?;
    let db = app.getattr("state")?.getattr("DB")?;
    let row = app.call_method1("_row", (uid, sid))?;
    let number = n.into_pyobject(py)?;
    scan_page_access(
        &db,
        &row,
        sid,
        &number,
        &app.getattr("TERMINAL")?,
        &app.getattr("HTTPException")?,
    )?;
    let docs = app.getattr("documents")?;
    let value = if raw.is_none() {
        py.None().into_bound(py)
    } else {
        let normalized = docs.call_method1("nfc", (raw,))?;
        let text = match scan_edited(
            normalized.extract()?,
            app.getattr("PAGE_TEXT_MAX")?.extract()?,
        ) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return fail(
                    &app.getattr("HTTPException")?,
                    422,
                    "input",
                    e.value(py).str()?.extract()?,
                );
            }
            other => other?,
        };
        PyString::new(py, text).into_any()
    };
    let quality = app.getattr("ocr_quality")?;
    // Страница, запись для поиска и ещё не отправленное вложение обновляются вместе.
    write(&db, false, || {
        scan_edit_page(
            &db,
            &row,
            &number,
            &value,
            (
                quality.getattr("INCOMPLETE")?,
                quality.getattr("CHECK_TEXT")?.extract()?,
            ),
            docs.getattr("TEXT_MAX_CHARS")?.extract()?,
        )
    })
}

#[pyfunction]
fn document_history_page<'py>(
    db: &Obj<'py>,
    uid: i64,
    translation: bool,
    cursor: Pair<'py>,
    limit: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let py = db.py();
    let (module, table, filter) = if translation {
        ("translate", "translations", "hidden_translations")
    } else {
        ("ocr", "scans", "hidden_scans")
    };
    let app = py.import(module)?;
    let policy = app.getattr("lock_policy")?;
    let restricted = policy.getattr("RESTRICTED")?.call_method0("get")?;
    let (hidden, args): Pair = policy.call_method1(filter, (uid, restricted))?.extract()?;
    let clause = document_list_filter(hidden.extract()?);
    let page = app.getattr("db")?.call_method1(
        "page",
        (
            db,
            table,
            uid,
            cursor.0,
            cursor.1,
            limit,
            app.getattr("COLUMNS")?,
            clause,
            args,
        ),
    )?;
    let items = PyList::empty(py);
    if translation {
        let rows = page.call_method0("fetchall")?;
        let previews = app.call_method1("_photo_previews", (translation_preview_ids(&rows)?,))?;
        for row in rows.try_iter()? {
            items.append(app.call_method1("_out", (row?, &previews))?)?;
        }
    } else {
        for row in page.try_iter()? {
            items.append(app.call_method1("_out", (row?,))?)?;
        }
    }
    Ok(obj!(py,"items"=>items))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_inspect, m)?)?;
    m.add_function(wrap_pyfunction!(document_media_path, m)?)?;
    m.add_function(wrap_pyfunction!(document_media_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(scan_render_input, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retain_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_plan, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_raster, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_stage, m)?)?;
    m.add_function(wrap_pyfunction!(scan_record_answer, m)?)?;
    m.add_function(wrap_pyfunction!(scan_record_lines, m)?)?;
    m.add_function(wrap_pyfunction!(scan_publish, m)?)?;
    m.add_function(wrap_pyfunction!(scan_change_name, m)?)?;
    m.add_function(wrap_pyfunction!(scan_change_text, m)?)?;
    m.add_function(wrap_pyfunction!(document_history_page, m)?)?;
    Ok(())
}
