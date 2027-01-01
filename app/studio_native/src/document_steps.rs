//! Протокол обработчика Office и применение планов к открытым объектам pypdf, openpyxl и pptx.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn office_request(
    suffix: &str,
    target: &str,
    size: usize,
    pairs: Vec<(String, String)>,
    maximum: usize,
) -> Option<Vec<u8>> {
    if !(1..=maximum).contains(&size) {
        return None;
    }
    let index = pairs.iter().position(|(a, b)| a == suffix && b == target)?;
    let index = u32::try_from(index).ok()?;
    let size = u32::try_from(size).ok()?;
    Some([index.to_be_bytes(), size.to_be_bytes()].concat())
}

#[pyfunction]
pub(super) fn office_header(header: &[u8], count: usize, maximum: usize) -> Option<(usize, usize)> {
    if header.len() != 8 {
        return None;
    }
    let index = u32::from_be_bytes(header[..4].try_into().ok()?) as usize;
    let size = office_size(&header[4..], maximum)?;
    (index < count).then_some((index, size))
}

#[pyfunction]
pub(super) fn office_size(header: &[u8], maximum: usize) -> Option<usize> {
    let size = u32::from_be_bytes(header.try_into().ok()?) as usize;
    (1..=maximum).contains(&size).then_some(size)
}

#[pyfunction]
pub(super) fn office_result(data: &[u8], suffix: &str, maximum: usize) -> bool {
    (1..=maximum).contains(&data.len()) && (suffix != ".pdf" || data.starts_with(b"%PDF-"))
}

#[pyfunction]
pub(super) fn office_environment<'py>(
    py: Python<'py>,
    path: &str,
    temp: &str,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(py,"PATH"=>path, "HOME"=>temp, "TMPDIR"=>temp, "OSL_SOCKET_PATH"=>temp, "LANG"=>"C.UTF-8",
            "QT_QPA_PLATFORM"=>"offscreen", "CALIBRE_TEMP_DIR"=>temp),
    )
}

#[pyfunction]
pub(super) fn document_environment<'py>(
    path: &str,
    work: &str,
    env: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(env.py(),"PATH"=>path,"HOME"=>work,"TMPDIR"=>work,"STUDIO_DOCUMENT_CHILD"=>"1");
    for key in ["SYSTEMROOT", "TEMP", "TMP"] {
        if env.contains(key)? {
            out.set_item(key, env.get_item(key)?)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn pdf_inputs(operation: &str, count: usize) -> Option<&'static str> {
    match (operation, count) {
        ("merge", 0 | 1) => Some("Для объединения выберите два или больше PDF"),
        ("merge", _) | (_, 1) => None,
        _ => Some("Выберите один PDF"),
    }
}

#[pyfunction]
pub(crate) fn pdf_merge(writer: &Value<'_>, readers: &Bound<'_, PyList>) -> PyResult<()> {
    for (i, reader) in readers.iter().enumerate() {
        if reader.call_method0("get_fields")?.is_truthy()? {
            reader.call_method1("add_form_topname", (format!("document{}", i + 1),))?;
        }
        writer.call_method1("append", (reader,))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn pdf_png_names(stem: &str, picks: Vec<usize>) -> Vec<(usize, String)> {
    picks
        .into_iter()
        .map(|n| (n, format!("{stem}-{:02}.png", n + 1)))
        .collect()
}

#[pyfunction]
pub(super) fn pdf_crops<'py>(
    layer: &Value<'py>,
    boxes: Vec<(f64, f64, f64, f64)>,
) -> PyResult<Vec<Value<'py>>> {
    boxes
        .into_iter()
        .map(|rect| layer.call_method1("get_text_bounded", rect))
        .collect()
}

#[pyfunction]
pub(crate) fn sheet_chart(
    tab: &Value<'_>,
    graph: &Value<'_>,
    reference: &Value<'_>,
    placement: (usize, usize, String),
    first_value: usize,
) -> PyResult<()> {
    let py = tab.py();
    let (last, max_row, anchor) = placement;
    graph.setattr(
        "title",
        tab.call_method1("cell", (1, first_value))?
            .getattr("value")?
            .str()?,
    )?;
    let data = obj!(py,"min_col"=>first_value,"max_col"=>last,"min_row"=>1,"max_row"=>max_row);
    let series = reference.call((tab,), Some(&data))?;
    let titles = obj!(py,"titles_from_data"=>true);
    graph.call_method("add_data", (series,), Some(&titles))?;
    let labels = obj!(py,"min_col"=>1,"min_row"=>2,"max_row"=>max_row);
    graph.call_method1("set_categories", (reference.call((tab,), Some(&labels))?,))?;
    tab.call_method1("add_chart", (graph, anchor))?;
    Ok(())
}

#[pyfunction]
pub(crate) fn sheet_conditions(book: &Value<'_>, settings: &Value<'_>) -> PyResult<()> {
    let info = book.call_method1("create_sheet", ("Условия",))?;
    for row in settings.try_iter()? {
        let (key, value): (Value<'_>, Value<'_>) = row?.extract()?;
        info.call_method1("append", (PyList::new(book.py(), [key, value])?,))?;
    }
    let columns = info.getattr("column_dimensions")?;
    columns.get_item("A")?.setattr("width", 20)?;
    columns.get_item("B")?.setattr("width", 64)?;
    Ok(())
}

#[pyfunction]
pub(crate) fn slide_content<'py>(
    deck: &Value<'py>,
    plan: &Value<'py>,
    inches: &Value<'py>,
    pt: &Value<'py>,
) -> PyResult<Value<'py>> {
    let layout = usize::from(!plan.get_item(0)?.is_truthy()?);
    let template = deck.getattr("slide_layouts")?.get_item(layout)?;
    let slide = deck
        .getattr("slides")?
        .call_method1("add_slide", (template,))?;
    let title = slide.getattr("shapes")?.getattr("title")?;
    title.setattr("text", plan.get_item(1)?)?;
    title.setattr("width", inches.call1((12,))?)?;
    let notes = plan.get_item(2)?;
    if notes.is_truthy()? {
        slide
            .getattr("notes_slide")?
            .getattr("notes_text_frame")?
            .setattr("text", notes)?;
    }
    let area = slide.getattr("placeholders")?.get_item(1)?;
    let width = if plan.get_item(4)?.is_truthy()? {
        6.7
    } else {
        12.0
    };
    area.setattr("width", inches.call1((width,))?)?;
    let frame = area.getattr("text_frame")?;
    for (i, line) in plan.get_item(3)?.try_iter()?.enumerate() {
        let line = line?;
        let paragraph = if i == 0 {
            frame.getattr("paragraphs")?.get_item(0)?
        } else {
            frame.call_method0("add_paragraph")?
        };
        paragraph.setattr("text", line.get_item(1)?)?;
        paragraph.setattr("level", line.get_item(0)?)?;
    }
    let size = pt.call1((19,))?;
    for p in frame.getattr("paragraphs")?.try_iter()? {
        p?.getattr("font")?.setattr("size", &size)?;
    }
    Ok(slide)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(office_request, m)?)?;
    m.add_function(wrap_pyfunction!(office_header, m)?)?;
    m.add_function(wrap_pyfunction!(office_size, m)?)?;
    m.add_function(wrap_pyfunction!(office_result, m)?)?;
    m.add_function(wrap_pyfunction!(office_environment, m)?)?;
    m.add_function(wrap_pyfunction!(document_environment, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_inputs, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_merge, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_png_names, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_crops, m)?)?;
    m.add_function(wrap_pyfunction!(sheet_chart, m)?)?;
    m.add_function(wrap_pyfunction!(sheet_conditions, m)?)?;
    m.add_function(wrap_pyfunction!(slide_content, m)?)?;
    Ok(())
}
