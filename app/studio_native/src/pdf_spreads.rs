//! Выдача страниц разворота по одной. В памяти остаётся только вторая половина
//! текущей картинки, исходную страницу без разреза передаём по номеру.
use crate::{
    document_formats::{pdf_crop_text, pdf_spread_images, pdf_thumbnail_data},
    pdf::preview_with,
    pdf_operations::pdf_upright,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::HashSet;

#[pyclass(module = "studio_native._core")]
struct PdfSpreads {
    pages: Py<PyAny>,
    cuts: HashSet<usize>,
    right_first: bool,
    write: Py<PyAny>,
    index: usize,
    pending: Option<Py<PyAny>>,
}

#[pymethods]
impl PdfSpreads {
    #[new]
    fn new(pages: Py<PyAny>, picks: Vec<usize>, right_first: bool, write: Py<PyAny>) -> Self {
        Self {
            pages,
            cuts: picks.into_iter().collect(),
            right_first,
            write,
            index: 0,
            pending: None,
        }
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Obj<'py>>> {
        if let Some(next) = self.pending.take() {
            return Ok(Some(next.into_bound(py)));
        }
        let index = self.index;
        let pages = self.pages.bind(py);
        if index >= pages.len()? {
            return Ok(None);
        }
        self.index += 1;
        let pdf = py.import("ocr_pdf")?;
        let page = pdf.getattr("Page")?;
        if !self.cuts.contains(&index) {
            return page.call((), Some(&obj!(py, "index"=>index))).map(Some);
        }
        let (data, size, boxes) = pdf_upright(&pages.get_item(index)?, self.write.bind(py))?;
        let render = py.import("ocr_render")?;
        let lock = render.getattr("PDFIUM")?;
        let open = render.getattr("_open")?;
        lock.call_method0("acquire")?;
        let texts = pdf_crop_text(&data, boxes.into(), &open);
        lock.call_method0("release")?;
        // render_page берёт тот же замок самостоятельно.
        let lines = PyList::new(py, texts?)?;
        let png = render.call_method1("render_page", (data, 0))?;
        let mut halves = pdf_spread_images(
            &png,
            &lines,
            self.right_first,
            size.into_pyobject(py)?.as_any(),
            &page,
            &pdf.getattr("flow")?,
        )?
        .into_iter();
        let first = halves.next();
        self.pending = halves.next().map(Bound::unbind);
        Ok(first)
    }
}

#[pyfunction]
fn pdf_render_preview<'py>(
    operation: &str,
    files: &Obj<'py>,
    plan: &Obj<'py>,
    right_first: bool,
    angle: i64,
) -> PyResult<Bound<'py, PyDict>> {
    let py = files.py();
    let render = py.import("ocr_render")?.getattr("render_page")?;
    let mut last: Option<((usize, usize), Obj<'py>)> = None;
    preview_with(operation, plan, right_first, angle, |(file, page), side| {
        // Для левой и правой миниатюр PDFium растеризует страницу один раз.
        let (_, png) = match &last {
            Some(cached) if cached.0 == (file, page) => cached,
            _ => {
                let raw = files.get_item(file)?.get_item(1)?;
                last.insert(((file, page), render.call1((raw, page))?))
            }
        };
        Ok(PyString::new(py, &pdf_thumbnail_data(png, side)?).into_any())
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PdfSpreads>()?;
    m.add_function(wrap_pyfunction!(pdf_render_preview, m)?)?;
    Ok(())
}
