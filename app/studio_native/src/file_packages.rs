//! Пакеты офисных файлов и подготовка формы. Список для загрузки проверяем без упаковки и распаковки ZIP.
use crate::analysis::table_entries;
use crate::document_exports::pack_zip;
use crate::document_formats::office_preview_stage;
use crate::document_steps::office_environment;
use crate::file_api::file_collection;
use crate::file_outputs::file_sheets;
use crate::office_packages::{
    OfficeCommands, checked, office_archive, office_copy, office_entries, office_pack,
};
use crate::office_pipeline::office_commands;
use crate::templates::template_values;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Preview<'py> = (String, Option<String>, OfficeCommands, Dict<'py>);

#[pyfunction]
fn office_checked_collection<'py>(
    files: &Value<'py>,
    text: &str,
    limits: (usize, usize, usize),
    error: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let (count, expanded, maximum) = limits;
    office_entries(files, count, expanded, error, |path, _| {
        if path.len() > u16::MAX as usize {
            // Сохраняем тип и текст ошибки поля длины имени в zipfile.
            files
                .py()
                .import("struct")?
                .call_method1("pack", ("<H", path.len()))?;
        }
        Ok(())
    })?;
    checked(file_collection(files, text, maximum), error)
}

#[pyfunction]
pub(super) fn office_zip<'py>(
    files: &Value<'py>,
    limit: usize,
    maximum: usize,
    error: &Value<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    pack_zip(files.py(), |target| {
        office_pack(target, files, limit, maximum, error)
    })
}

#[pyfunction]
pub(super) fn office_zip_copy<'py>(source: &Value<'py>) -> PyResult<Bound<'py, PyBytes>> {
    pack_zip(source.py(), |target| office_copy(source, target))
}

#[pyfunction]
pub(super) fn office_zip_edit<'py>(
    source: &Value<'py>,
    suffix: &str,
    rich: bool,
    edit: &Value<'py>,
    namespace: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    pack_zip(source.py(), |target| {
        office_archive(source, target, suffix, rich, edit, namespace)
    })
}

#[pyfunction]
pub(super) fn office_tab_names<'py>(
    suffix: &str,
    data: &Value<'py>,
    prepare: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    if matches!(suffix, ".csv" | ".tsv") {
        return Ok(obj!(py,"sheets"=>vec![suffix[1..].to_ascii_uppercase()]));
    }
    let stream = py
        .import("io")?
        .call_method1("BytesIO", (prepare.call1((data,))?,))?;
    let options = obj!(py, "read_only"=>true, "keep_links"=>false);
    let book = py
        .import("openpyxl")?
        .call_method("load_workbook", (stream,), Some(&options))?;
    let result = file_sheets(&book);
    book.call_method0("close")?;
    result
}

#[pyfunction]
fn office_table_entries<'py>(
    source: &Value<'py>,
    maximum: usize,
    error: &Value<'py>,
) -> PyResult<(Vec<String>, List<'py>)> {
    let rows = PyList::empty(source.py());
    for record in source.try_iter()? {
        rows.append(record?.get_item(2)?)?;
    }
    checked(table_entries(&rows, maximum), error)
}

#[pyfunction]
pub(super) fn file_template<'py>(
    template: &Value<'py>,
    text: &str,
    options: &Dict<'py>,
    fill: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = options.py();
    let required = fill.call((template, PyDict::new(py)), Some(&obj!(py,"preview"=>true)))?;
    let preview = options.call_method1("get", ("preview",))?.is_truthy()?;
    let values = checked(
        template_values(py, text, required.extract()?, preview),
        error,
    )?;
    if preview {
        Ok(values.into_any())
    } else {
        fill.call1((template, values))
    }
}

#[pyfunction]
pub(super) fn file_comparison<'py>(
    before: &Value<'py>,
    after: &Value<'py>,
    options: &Dict<'py>,
    redline: &Value<'py>,
    report: &Value<'py>,
) -> PyResult<Value<'py>> {
    let result = redline.call1((before, after))?;
    let body = result.get_item(0)?;
    if options.call_method1("get", ("summary",))?.is_truthy()? {
        let summary = report.call1((PyList::new(options.py(), [("changes.docx", body)])?,))?;
        summary.set_item("changes", result.get_item(1)?)?;
        summary.set_item("pairs", result.get_item(2)?)?;
        Ok(summary)
    } else {
        Ok(body)
    }
}

#[pyfunction]
pub(super) fn file_searchable(
    suffix: &str,
    data: &Value<'_>,
    page_count: &Value<'_>,
    maximum: usize,
    error: &Value<'_>,
) -> PyResult<()> {
    if suffix != ".pdf" {
        return Err(PyErr::from_value(error.call1(("выберите PDF",))?));
    }
    let pages = page_count.call1((data,))?;
    if pages.lt(1)? || pages.gt(maximum)? {
        return Err(PyErr::from_value(
            error.call1(("выберите до 50 страниц PDF",))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn office_preview_plan<'py>(
    directory: &Value<'py>,
    data: &Value<'py>,
    suffix: &str,
    target: &str,
    binary: String,
    sandbox: (String, String, usize, i32),
    configuration: (Vec<String>, Dict<'py>, &str, &str),
) -> PyResult<Preview<'py>> {
    let py = directory.py();
    let (books, langs, profile, path) = configuration;
    let (file, home) = office_preview_stage(directory, data, suffix, profile)?;
    let temp = directory.str()?;
    let paths = (
        binary,
        home.call_method0("as_uri")?.extract()?,
        file.str()?.extract()?,
        temp.extract()?,
    );
    let (rename, output, dest, steps) =
        office_execution(suffix, target, books, &langs, paths, sandbox)?;
    if let Some(name) = rename.filter(|name| !name.is_empty()) {
        file.call_method1("rename", (directory.call_method1("joinpath", (name,))?,))?;
    }
    let empty_djvu = (suffix == ".djvu" && output == ".txt").then_some(dest);
    Ok((
        output,
        empty_djvu,
        steps,
        office_environment(py, path, temp.extract()?)?,
    ))
}

#[pyfunction]
fn office_execution(
    suffix: &str,
    target: &str,
    books: Vec<String>,
    ocr: &Dict<'_>,
    paths: (String, String, String, String),
    sandbox: (String, String, usize, i32),
) -> PyResult<(Option<String>, String, String, OfficeCommands)> {
    let (python, wrapper, limit, restart) = sandbox;
    let prefix = vec![
        python,
        wrapper,
        paths.3.clone(),
        "--document".into(),
        "/usr/bin/prlimit".into(),
        format!("--fsize={limit}"),
        "--".into(),
    ];
    let dest = format!("source{target}");
    let (rename, output, commands) = office_commands(suffix, target, books, ocr, paths)?;
    Ok((
        rename,
        output,
        dest,
        OfficeCommands::new(commands, prefix, restart),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(office_checked_collection, m)?)?;
    m.add_function(wrap_pyfunction!(office_zip, m)?)?;
    m.add_function(wrap_pyfunction!(office_zip_copy, m)?)?;
    m.add_function(wrap_pyfunction!(office_zip_edit, m)?)?;
    m.add_function(wrap_pyfunction!(office_tab_names, m)?)?;
    m.add_function(wrap_pyfunction!(office_table_entries, m)?)?;
    m.add_function(wrap_pyfunction!(file_template, m)?)?;
    m.add_function(wrap_pyfunction!(file_comparison, m)?)?;
    m.add_function(wrap_pyfunction!(file_searchable, m)?)?;
    m.add_function(wrap_pyfunction!(office_execution, m)?)?;
    m.add_function(wrap_pyfunction!(office_preview_plan, m)?)?;
    Ok(())
}
