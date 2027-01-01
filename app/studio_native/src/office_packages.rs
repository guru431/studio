//! Через PyO3 проходим только по открытым книгам и архивам.
//! Генератор не материализует лист целиком и считает пропущенные строки.
use crate::document_steps::{sheet_chart, sheet_conditions, slide_content};
use crate::excel::{excel_row, write_sheet};
use crate::office::{PackageNames, slide_picture};
use crate::office_xml::{book_metadata, epub_sections, office_edit};
use crate::packages::{tar_contents, zip_entries};
use crate::translation::office_part;
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyStopIteration, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyIterator, PyList, PyString, PyTuple};
use std::collections::VecDeque;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type SheetRow = (String, usize, Vec<String>);

pub(crate) fn checked<T>(result: PyResult<T>, error: &Value<'_>) -> PyResult<T> {
    match result {
        Err(e) if e.is_instance_of::<PyValueError>(error.py()) => {
            let reason = e.value(error.py()).str()?;
            Err(PyErr::from_value(error.call1((reason,))?))
        }
        other => other,
    }
}

#[pyclass(module = "studio_native._core")]
struct WorkbookRows {
    sheets: Py<PyIterator>,
    formulas: Py<PyAny>,
    rows: Option<Py<PyIterator>>,
    formula_rows: Py<PyAny>,
    title: String,
    number: usize,
    formatted: bool,
    budget: usize,
    error: Py<PyAny>,
}

#[pymethods]
impl WorkbookRows {
    #[new]
    fn new(
        book: &Value<'_>,
        formulas: &Value<'_>,
        sheet: &Value<'_>,
        all_sheets: bool,
        formatted: bool,
        budget: usize,
        error: &Value<'_>,
    ) -> PyResult<Self> {
        let py = book.py();
        let sheets = if all_sheets {
            book.getattr("worksheets")?.try_iter()?
        } else {
            let tab = if sheet.is_truthy()? {
                book.get_item(sheet)?
            } else {
                book.getattr("worksheets")?.get_item(0)?
            };
            PyList::new(py, [tab])?.try_iter()?
        };
        Ok(Self {
            sheets: sheets.unbind(),
            formulas: formulas.clone().unbind(),
            rows: None,
            formula_rows: py.None(),
            title: String::new(),
            number: 0,
            formatted,
            budget,
            error: error.clone().unbind(),
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<SheetRow>> {
        loop {
            if let Some(item) = self.rows.as_ref().and_then(|r| r.bind(py).clone().next()) {
                let cells = item?;
                self.number += 1;
                let result = excel_row(
                    &cells,
                    self.formula_rows.bind(py),
                    &self.title,
                    self.budget,
                    self.formatted,
                );
                let (left, values) = match checked(result, self.error.bind(py)) {
                    Err(e) if e.is_instance_of::<PyStopIteration>(py) => {
                        return Err(PyRuntimeError::new_err("generator raised StopIteration"));
                    }
                    other => other?,
                };
                self.budget = left;
                if let Some(values) = values {
                    return Ok(Some((self.title.clone(), self.number, values)));
                }
                continue;
            }
            let Some(tab) = self.sheets.bind(py).clone().next() else {
                return Ok(None);
            };
            let tab = tab?;
            tab.call_method0("reset_dimensions")?;
            self.title = tab.getattr("title")?.extract()?;
            self.number = 0;
            if self.formulas.bind(py).is_truthy()? {
                let raw = self.formulas.bind(py).get_item(&self.title)?;
                raw.call_method0("reset_dimensions")?;
                self.formula_rows = raw.call_method0("iter_rows")?.unbind();
            }
            self.rows = Some(tab.call_method0("iter_rows")?.try_iter()?.unbind());
        }
    }
}

#[pyclass(module = "studio_native._core")]
struct SheetStream {
    book: Py<PyAny>,
    rows: Option<WorkbookRows>,
}

fn close_books(book: &Value<'_>, formulas: &Value<'_>) -> PyResult<()> {
    let result = book.call_method0("close");
    if formulas.is_truthy()? {
        formulas.call_method0("close")?;
    }
    result.map(drop)
}

#[pymethods]
impl SheetStream {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<SheetRow>> {
        let Some(rows) = &mut self.rows else {
            return Ok(None);
        };
        let result = rows.__next__(py);
        if !matches!(result, Ok(Some(_))) {
            self.close(py)?;
        }
        result
    }

    fn close(&mut self, py: Python<'_>) -> PyResult<()> {
        if let Some(rows) = self.rows.take() {
            close_books(self.book.bind(py), rows.formulas.bind(py))?;
        }
        Ok(())
    }
}

#[pyfunction]
fn office_sheet_stream(
    data: &Value<'_>,
    sheet: &Value<'_>,
    all_sheets: bool,
    check_formulas: bool,
    formatted: bool,
) -> PyResult<SheetStream> {
    let py = data.py();
    let app = py.import("office_tools")?;
    let budget = app.getattr("MAX_CELLS")?.extract()?;
    let error = app.getattr("documents")?.getattr("DocumentError")?;
    let load = py.import("openpyxl")?.getattr("load_workbook")?;
    let (book, formulas) = crate::document_conversion::office_sheet_books(
        &app.call_method1("workbook_data", (data,))?,
        check_formulas,
        &load,
    )?;
    match WorkbookRows::new(
        &book, &formulas, sheet, all_sheets, formatted, budget, &error,
    ) {
        Ok(rows) => Ok(SheetStream {
            book: book.unbind(),
            rows: Some(rows),
        }),
        Err(e) => {
            close_books(&book, &formulas)?;
            Err(e)
        }
    }
}

#[pyfunction]
pub(crate) fn office_sheet(
    book: &Value<'_>,
    rows: &Value<'_>,
    widths: Vec<usize>,
    chart: &Value<'_>,
    first_value: usize,
    title: &str,
    settings: &Value<'_>,
) -> PyResult<()> {
    let tab = book.getattr("active")?;
    if !title.is_empty() {
        tab.setattr("title", title)?
    }
    if let Some(placement) = write_sheet(&tab, rows, widths, chart, first_value)? {
        let types = book.py().import("openpyxl.chart")?;
        let kind = if chart.eq("pie")? {
            "PieChart"
        } else if chart.eq("line")? {
            "LineChart"
        } else {
            "BarChart"
        };
        let graph = types.getattr(kind)?.call0()?;
        sheet_chart(
            &tab,
            &graph,
            &types.getattr("Reference")?,
            placement,
            first_value,
        )?;
    }
    if settings.is_truthy()? {
        sheet_conditions(book, settings)?
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn office_archive(
    archive: &Value<'_>,
    result: &Value<'_>,
    suffix: &str,
    rich: bool,
    edit: &Value<'_>,
    namespace: &str,
) -> PyResult<()> {
    let py = archive.py();
    let xml = py.import("lxml.etree")?;
    let parser = obj!(py,"resolve_entities"=>false,"no_network"=>true);
    let encoding = obj!(py,"encoding"=>"utf-8","xml_declaration"=>true);
    let child = xml.getattr("SubElement")?;
    for p in archive.call_method0("namelist")?.try_iter()? {
        let path = p?;
        let mut raw = archive.call_method1("read", (&path,))?;
        let name = path.extract::<&str>()?;
        if office_part(suffix, name, rich) {
            let config = xml.call_method("XMLParser", (), Some(&parser))?;
            let tree = xml.call_method1("fromstring", (raw, config))?;
            office_edit(&tree, suffix, name, rich, edit, namespace, &child)?;
            raw = xml.call_method("tostring", (tree,), Some(&encoding))?;
        }
        result.call_method1("writestr", (path, raw))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn office_copy(source: &Value<'_>, target: &Value<'_>) -> PyResult<()> {
    for member in source.call_method0("infolist")?.try_iter()? {
        let member = member?;
        if !member.call_method0("is_dir")?.is_truthy()? {
            let name = member.getattr("filename")?;
            let data = source.call_method1("read", (member,))?;
            target.call_method1("writestr", (name, data))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn office_pack(
    archive: &Value<'_>,
    files: &Value<'_>,
    limit: usize,
    expanded: usize,
    error: &Value<'_>,
) -> PyResult<()> {
    office_entries(files, limit, expanded, error, |path, body| {
        archive.call_method1("writestr", (path, body))?;
        Ok(())
    })
}

pub(crate) fn office_entries(
    files: &Value<'_>,
    limit: usize,
    expanded: usize,
    error: &Value<'_>,
    mut visit: impl FnMut(String, Value<'_>) -> PyResult<()>,
) -> PyResult<()> {
    let py = files.py();
    let mut names = PackageNames::new(limit, expanded);
    for item in files.try_iter()? {
        let item = item?;
        let name = item.get_item(0)?;
        let body = item.get_item(1)?;
        let path = checked(names.add(py, name.extract()?, body.len()?), error)?;
        visit(path, body)?;
    }
    if names.count() == 0 {
        return Err(PyErr::from_value(error.call1(("в архиве нет файлов",))?));
    }
    Ok(())
}

#[pyfunction]
fn office_unpack<'py>(
    archive: &Value<'py>,
    maximum: usize,
    error: &Value<'py>,
) -> PyResult<Vec<(String, Value<'py>)>> {
    let entries = checked(
        zip_entries(&archive.call_method0("infolist")?, maximum),
        error,
    )?;
    entries
        .into_iter()
        .map(|(path, member)| Ok((path, archive.call_method1("read", (member,))?)))
        .collect()
}

#[pyfunction]
fn office_unpack_input<'py>(
    name: &str,
    data: &Value<'py>,
    package: &Value<'py>,
    limits: (usize, usize),
    error: &Value<'py>,
) -> PyResult<Vec<(String, Value<'py>)>> {
    let py = data.py();
    let (files, expanded) = limits;
    if name.to_ascii_lowercase().ends_with(".zip") {
        let archive = package.call1((data,))?;
        let result = office_unpack(&archive, files, error);
        archive.call_method0("close")?;
        return result;
    }
    let stream = py.import("io")?.call_method1("BytesIO", (data,))?;
    let archive = py.import("tarfile")?.call_method(
        "open",
        (),
        Some(&obj!(py,"fileobj"=>stream,"mode"=>"r|*")),
    )?;
    let result = tar_contents(&archive, files, expanded, py.None().bind(py));
    archive.call_method0("close")?;
    match result {
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(py) => {
            Err(PyErr::from_value(error.call1((e.value(py).str()?,))?))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn office_epub(
    archive: &Value<'_>,
    parse: &Value<'_>,
    metadata: bool,
    error: &Value<'_>,
) -> PyResult<String> {
    let read = |path: &str| parse.call1((archive.call_method1("read", (path,))?,));
    let root = read("META-INF/container.xml")?
        .call_method1("find", (".//{*}rootfile",))?
        .call_method1("get", ("full-path",))?;
    let name = root.extract::<&str>()?;
    let book = read(name)?;
    if metadata {
        return book_metadata(&book, false);
    }
    let pages = checked(epub_sections(name, &book), error)?;
    let mut out = String::new();
    let sep = PyString::new(archive.py(), " ");
    for (i, path) in pages.iter().enumerate() {
        if i > 0 {
            out.push_str("\n\n")
        }
        let text = read(path)?.call_method0("itertext")?;
        out.push_str(sep.call_method1("join", (text,))?.extract()?);
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn office_slides(
    deck: &Value<'_>,
    plan: &Value<'_>,
    available: &Dict<'_>,
    image: &Value<'_>,
    maximum: usize,
    error: &Value<'_>,
) -> PyResult<()> {
    let py = deck.py();
    let util = py.import("pptx.util")?;
    let inches = util.getattr("Inches")?;
    let pt = util.getattr("Pt")?;
    deck.setattr("slide_width", inches.call1((13. + 1. / 3.,))?)?;
    deck.setattr("slide_height", inches.call1((7.5,))?)?;
    let sizes = PyDict::new(py);
    for item in plan.try_iter()? {
        let item = item?;
        let slide = slide_content(deck, &item, &inches, &pt)?;
        let key = item.get_item(4)?;
        if key.is_truthy()? {
            let data = image.call1((available.as_any().get_item(&key)?,))?;
            let buffer = data.get_item(0)?;
            let length = buffer.call_method0("tell")?.extract()?;
            let (x, y, w, h) = checked(
                slide_picture(
                    &sizes,
                    key.extract()?,
                    length,
                    maximum,
                    data.get_item(1)?.extract()?,
                ),
                error,
            )?;
            let inch = |v: f64| inches.call1((v,));
            slide.getattr("shapes")?.call_method1(
                "add_picture",
                (buffer, inch(x)?, inch(y)?, inch(w)?, inch(h)?),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn office_slide_image<'py>(
    img: &Value<'py>,
    buffer: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let py = img.py();
    let (w, h) = img.getattr("size")?.extract::<(u64, u64)>()?;
    if w.saturating_mul(h) > 20_000_000 {
        return Ok(None);
    }
    img.call_method1("thumbnail", ((1600, 1600),))?;
    let bitmap = py
        .import("PIL.ImageOps")?
        .call_method1("exif_transpose", (img,))?;
    bitmap.call_method("save", (buffer,), Some(&obj!(py,"format"=>"PNG")))?;
    Ok(Some(bitmap.getattr("size")?))
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct OfficeCommands {
    commands: VecDeque<Vec<String>>,
    restart: i32,
    restarted: bool,
}

#[pymethods]
impl OfficeCommands {
    #[new]
    pub(crate) fn new(commands: Vec<Vec<String>>, prefix: Vec<String>, restart: i32) -> Self {
        let commands = commands
            .into_iter()
            .map(|v| prefix.iter().cloned().chain(v).collect())
            .collect();
        Self {
            commands,
            restart,
            restarted: false,
        }
    }
    fn current<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyTuple>>> {
        self.commands
            .front()
            .map(|args| PyTuple::new(py, args))
            .transpose()
    }
    fn complete(&mut self, code: i32) -> PyResult<bool> {
        if code == self.restart && !self.restarted {
            self.restarted = true;
        } else if code != 0 {
            return Ok(false);
        } else if self.commands.pop_front().is_none() {
            return Err(PyIndexError::new_err("pop from empty list"));
        }
        Ok(true)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(office_sheet, m)?)?;
    m.add_function(wrap_pyfunction!(office_archive, m)?)?;
    m.add_function(wrap_pyfunction!(office_copy, m)?)?;
    m.add_function(wrap_pyfunction!(office_pack, m)?)?;
    m.add_function(wrap_pyfunction!(office_unpack, m)?)?;
    m.add_function(wrap_pyfunction!(office_unpack_input, m)?)?;
    m.add_function(wrap_pyfunction!(office_epub, m)?)?;
    m.add_function(wrap_pyfunction!(office_slides, m)?)?;
    m.add_function(wrap_pyfunction!(office_slide_image, m)?)?;
    m.add_class::<WorkbookRows>()?;
    m.add_function(wrap_pyfunction!(office_sheet_stream, m)?)?;
    m.add_class::<OfficeCommands>()?;
    Ok(())
}
