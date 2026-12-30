//! Состояние запущенного документа. Раннер и ожидание сетевых операций остаются в asyncio.
use crate::{
    document_queues::{scan_retry_plan, translation_resume_plan},
    scan_history::{scan_create, scan_requeue},
    scan_intake::{scan_admit, scan_track},
    scan_pipeline::document_stage,
    sqlite::{Obj, write},
    translation_delivery::TranslationBuffer,
    translation_history::{translation_create, translation_requeue},
    translation_intake::{translation_lane, translation_track},
};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::prelude::*;
use pyo3::types::{PyString, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Engine<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Fields<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn identity<'py>(app: &Obj<'py>, uid: i64) -> PyResult<Fields<'py>> {
    let py = app.py();
    let id = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    let now = app.getattr("clock")?.call_method0("NOW")?;
    Ok((
        id,
        uid.into_pyobject(py)?.into_any(),
        app.getattr("QUEUED")?,
        now,
    ))
}

fn detail(stage: &str, since: f64, now: &Obj<'_>) -> PyResult<String> {
    let elapsed = if stage == "жду карту" {
        now.call0()?.extract::<f64>()? - since
    } else {
        0.0
    };
    Ok(document_stage(stage, elapsed))
}

fn check(py: Python<'_>, cancel: bool, module: &str) -> PyResult<()> {
    if cancel {
        return Err(PyErr::from_value(
            py.import(module)?.call_method0("_Cancelled")?,
        ));
    }
    Ok(())
}

#[pyclass(module = "studio_native._core", get_all, set_all)]
struct ScanJob {
    id: String,
    user_id: i64,
    conn: Py<PyAny>,
    mcp_source: Py<PyAny>,
    stage: String,
    stage_at: f64,
    cancel: bool,
    stopped: bool,
    called: bool,
    epoch: Py<PyAny>,
}

#[pymethods]
impl ScanJob {
    // Задание становится видимым раннеру только после фиксации всех страниц.
    #[staticmethod]
    fn submit<'py>(
        db: &Obj<'py>,
        uid: i64,
        engine: Engine<'py>,
        document: Fields<'py>,
        pages: &Obj<'py>,
        handwriting: bool,
    ) -> PyResult<Obj<'py>> {
        let py = db.py();
        let app = py.import("ocr")?;
        let operations = app.getattr("operations")?;
        scan_admit(
            uid,
            &engine.0,
            &engine.2,
            &document.3,
            &operations,
            &app.getattr("cleaner_route")?,
            &app.getattr("_check_queue")?,
        )?;
        let fields = identity(&app, uid)?;
        write(db, false, || {
            scan_create(
                db,
                fields.clone(),
                engine.clone(),
                document,
                pages,
                handwriting,
            )
        })?;
        scan_track(
            &app.getattr("JOBS")?,
            &py.get_type::<Self>(),
            &fields.0,
            uid,
            (engine.0, engine.2),
            &fields.3,
            &operations.getattr("capture")?,
        )?;
        Ok(fields.0)
    }

    #[staticmethod]
    fn retry<'py>(
        db: &Obj<'py>,
        uid: &Obj<'py>,
        sid: &Obj<'py>,
        page: &Obj<'py>,
    ) -> PyResult<usize> {
        let py = db.py();
        let app = py.import("ocr")?;
        let operations = app.getattr("operations")?;
        let (row, pages, conn, source) = scan_retry_plan(
            db,
            uid,
            sid,
            page,
            &app.getattr("TERMINAL")?,
            (
                app.getattr("_saved_source")?,
                app.getattr("_private_scan")?,
                app.getattr("cleaner_route")?.getattr("refuse_ocr")?,
            ),
            (operations.getattr("check")?, app.getattr("_check_queue")?),
            &app.getattr("HTTPException")?,
        )?;
        write(db, false, || {
            scan_requeue(db, sid, &pages, &row, app.getattr("QUEUED")?.extract()?)
        })?;
        scan_track(
            &app.getattr("JOBS")?,
            &py.get_type::<Self>(),
            sid,
            uid.extract()?,
            (conn, source),
            &app.getattr("clock")?.call_method0("NOW")?,
            &operations.getattr("capture")?,
        )?;
        pages.len()
    }

    #[new]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (id, user_id, conn, mcp_source=None, stage="в очереди", stage_at=0.0, cancel=false,
                        stopped=false, called=false, epoch=None))]
    fn new(
        py: Python<'_>,
        id: String,
        user_id: i64,
        conn: Py<PyAny>,
        mcp_source: Option<Py<PyAny>>,
        stage: &str,
        stage_at: f64,
        cancel: bool,
        stopped: bool,
        called: bool,
        epoch: Option<Py<PyAny>>,
    ) -> Self {
        Self {
            id,
            user_id,
            conn,
            mcp_source: mcp_source.unwrap_or_else(|| py.None()),
            stage: stage.into(),
            stage_at,
            cancel,
            stopped,
            called,
            epoch: epoch.unwrap_or_else(|| py.None()),
        }
    }

    fn detail(&self, now: &Obj<'_>) -> PyResult<String> {
        detail(&self.stage, self.stage_at, now)
    }

    fn check(&self, py: Python<'_>) -> PyResult<()> {
        check(py, self.cancel, "ocr")
    }

    fn first_request(&mut self) -> bool {
        !std::mem::replace(&mut self.called, true)
    }

    fn lease(&self, leased: &Obj<'_>) -> PyResult<()> {
        self.check(leased.py())?;
        let conn = self.conn.bind(leased.py());
        leased.set_item(conn.getattr("base_url")?, conn)
    }
}

#[pyclass(module = "studio_native._core", get_all, set_all)]
struct TranslationJob {
    id: String,
    user_id: i64,
    conn: Py<PyAny>,
    model: Py<PyAny>,
    ocr_conn: Py<PyAny>,
    ocr_model: Py<PyAny>,
    stage: String,
    stage_at: f64,
    output: Py<TranslationBuffer>,
    cancel: bool,
    stopped: bool,
    freed: bool,
    request: Py<PyAny>,
    glossary: Py<PyAny>,
    tone: String,
    subtitle: bool,
    mcp_source: Py<PyAny>,
}

#[pymethods]
impl TranslationJob {
    #[staticmethod]
    fn submit<'py>(
        db: &Obj<'py>,
        uid: i64,
        engine: Engine<'py>,
        document: Fields<'py>,
        languages: Pair<'py>,
        material: Pair<'py>,
        reader: Pair<'py>,
    ) -> PyResult<(Obj<'py>, usize)> {
        let py = db.py();
        let app = py.import("translate")?;
        app.getattr("operations")?.call_method1("check", (uid,))?;
        app.call_method1(
            "_check_queue",
            (uid, translation_lane(document.0.extract()?)),
        )?;
        let fields = identity(&app, uid)?;
        let limit = app
            .getattr("translate_text")?
            .getattr("CHUNK_CHARS")?
            .extract()?;
        let count = write(db, false, || {
            translation_create(
                db,
                fields.clone(),
                engine.clone(),
                document,
                languages,
                material,
                limit,
            )
        })?;
        translation_track(
            &app.getattr("JOBS")?,
            &py.get_type::<Self>(),
            &fields.0,
            uid,
            engine,
            reader,
            &fields.3,
        )?;
        Ok((fields.0, count))
    }

    #[staticmethod]
    fn resume<'py>(db: &Obj<'py>, uid: i64, tid: &Obj<'py>) -> PyResult<&'static str> {
        let py = db.py();
        let app = py.import("translate")?;
        let (engine, lane) = translation_resume_plan(
            uid,
            tid,
            (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("_row")?,
                app.getattr("_can_continue")?,
                app.getattr("_saved_source")?,
            ),
            &app.getattr("_check_queue")?,
            &app.getattr("HTTPException")?,
        )?;
        write(db, false, || {
            translation_requeue(db, tid, app.getattr("QUEUED")?.extract()?)
        })?;
        let none = py.None().into_bound(py);
        translation_track(
            &app.getattr("JOBS")?,
            &py.get_type::<Self>(),
            tid,
            uid,
            engine.extract()?,
            (none.clone(), none),
            &app.getattr("clock")?.call_method0("NOW")?,
        )?;
        Ok(lane)
    }

    #[new]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (id, user_id, conn, model, ocr_conn=None, ocr_model=None, stage="в очереди",
        stage_at=0.0, output=None, cancel=false, stopped=false, freed=false, request=None,
        glossary=None, tone="", subtitle=false, mcp_source=None))]
    fn new(
        py: Python<'_>,
        id: String,
        user_id: i64,
        conn: Py<PyAny>,
        model: Py<PyAny>,
        ocr_conn: Option<Py<PyAny>>,
        ocr_model: Option<Py<PyAny>>,
        stage: &str,
        stage_at: f64,
        output: Option<Py<TranslationBuffer>>,
        cancel: bool,
        stopped: bool,
        freed: bool,
        request: Option<Py<PyAny>>,
        glossary: Option<Py<PyAny>>,
        tone: &str,
        subtitle: bool,
        mcp_source: Option<Py<PyAny>>,
    ) -> PyResult<Self> {
        let none = || py.None();
        let output = match output {
            Some(output) => output,
            None => Py::new(py, TranslationBuffer::default())?,
        };
        Ok(Self {
            id,
            user_id,
            conn,
            model,
            ocr_conn: ocr_conn.unwrap_or_else(none),
            ocr_model: ocr_model.unwrap_or_else(none),
            stage: stage.into(),
            stage_at,
            output,
            cancel,
            stopped,
            freed,
            request: request.unwrap_or_else(none),
            glossary: glossary.unwrap_or_else(|| PyTuple::empty(py).into_any().unbind()),
            tone: tone.into(),
            subtitle,
            mcp_source: mcp_source.unwrap_or_else(none),
        })
    }

    fn detail(&self, now: &Obj<'_>) -> PyResult<String> {
        detail(&self.stage, self.stage_at, now)
    }

    fn check(&self, py: Python<'_>) -> PyResult<()> {
        check(py, self.cancel, "translate")
    }

    #[getter]
    fn live<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        self.output.try_borrow(py)?.text(py)
    }

    fn on_delta(&self, py: Python<'_>, piece: Py<PyString>) -> PyResult<()> {
        self.check(py)?;
        self.output.try_borrow_mut(py)?.append(piece);
        Ok(())
    }

    fn on_text(&self, py: Python<'_>, value: Py<PyString>) -> PyResult<()> {
        self.check(py)?;
        self.output.try_borrow_mut(py)?.replace(value);
        Ok(())
    }

    fn check_reader(&self, cleaner: &Obj<'_>) -> PyResult<()> {
        let conn = self.conn.bind(cleaner.py());
        let protected = !conn.is_none()
            && (conn.getattr("routed")?.is_truthy()?
                || cleaner
                    .call_method1("dialog_routed", (self.user_id, conn.getattr("id")?))?
                    .is_truthy()?);
        cleaner.call_method1("refuse_ocr", (&self.ocr_conn, protected))?;
        Ok(())
    }

    // У повторного перевода исходник уже есть. Локальной модели всё ещё
    // нужно дождаться освобождения карты завершившимся распознаванием.
    fn preparation<'py>(
        slf: PyRef<'py, Self>,
        row: &Obj<'py>,
        local: &Obj<'py>,
        readers: (Obj<'py>, Obj<'py>, Obj<'py>),
    ) -> PyResult<(Option<Obj<'py>>, bool)> {
        let (scan, photo, idle) = readers;
        let from_scan = !row.get_item("scan_id")?.is_none();
        if row.get_item("source")?.is_none() {
            let reader = if from_scan { scan } else { photo };
            return Ok((Some(reader.call1((slf, row))?), true));
        }
        let conn = slf.conn.bind(row.py());
        if from_scan
            && !conn.is_none()
            && local.call1((conn, &slf.model, "translate"))?.is_truthy()?
        {
            return Ok((Some(idle.call1((slf,))?), false));
        }
        Ok((None, false))
    }

    fn release_needed(&mut self, local: &Obj<'_>) -> PyResult<bool> {
        let conn = self.conn.bind(local.py());
        if conn.is_none()
            || !conn.getattr("kind")?.eq("srvllm")?
            || !local.call1((conn, &self.model, "translate"))?.is_truthy()?
        {
            return Ok(false);
        }
        Ok(!std::mem::replace(&mut self.freed, true))
    }

    // Активный запрос хранит обратную ссылку через обработчик дельт. После
    // отмены и на обычном выходе _abortable снимает её в finally.
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.request)?;
        visit.call(&self.conn)?;
        visit.call(&self.model)?;
        visit.call(&self.ocr_conn)?;
        visit.call(&self.ocr_model)?;
        visit.call(&self.mcp_source)?;
        visit.call(&self.glossary)?;
        visit.call(&self.output)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ScanJob>()?;
    m.add_class::<TranslationJob>()
}
