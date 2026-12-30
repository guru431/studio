//! Проверка пакета PDF, редактирование документа и отделение сторон разворота.
use crate::binary::base64_text;
use crate::document_steps::pdf_merge;
use crate::pdf::pdf_info;
use crate::pdf_layers::pdf_rotation;
use crate::pdf_render::{pdf_compress, pdf_details, spread_boxes, spread_crop};
use crate::scan_images::scan_png;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Rect = (f64, f64, f64, f64);

pub(crate) fn pdf_readers<'py>(
    files: &Value<'py>,
    error: &Value<'py>,
    password: &str,
    broken: &str,
) -> PyResult<(List<'py>, Vec<usize>, String)> {
    let py = files.py();
    let reader = py.import("pypdf")?.getattr("PdfReader")?;
    let stream = py.import("io")?.getattr("BytesIO")?;
    let readers = PyList::empty(py);
    let mut counts = vec![];
    for file in files.try_iter()? {
        let data = file?.get_item(1)?.cast_into::<PyBytes>()?;
        let bytes = data.as_bytes();
        if !bytes[..1024.min(bytes.len())]
            .windows(5)
            .any(|s| s == b"%PDF-")
        {
            return Err(PyErr::from_value(error.call1(("Выберите файл PDF", 415))?));
        }
        let doc = reader.call1((stream.call1((data,))?,))?;
        if doc.getattr("is_encrypted")?.is_truthy()? {
            return Err(PyErr::from_value(error.call1((password,))?));
        }
        let n = doc.getattr("pages")?.len()?;
        if n == 0 {
            return Err(PyErr::from_value(error.call1((broken,))?));
        }
        counts.push(n);
        readers.append(doc)?;
    }
    let path = py
        .import("pathlib")?
        .call_method1("PurePosixPath", (files.get_item(0)?.get_item(0)?,))?;
    let base = path.getattr("stem")?;
    let stem = base.extract::<&str>()?.trim_end_matches(['.', ' ']);
    Ok((
        readers,
        counts,
        if stem.is_empty() { "document" } else { stem }.to_string(),
    ))
}

#[pyfunction]
pub(super) fn pdf_describe<'py>(
    reader: &Value<'py>,
    layer: Vec<(Bound<'py, PyString>, bool)>,
    size: usize,
    details: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let result = pdf_info(reader.py(), layer, size)?;
    if details {
        let crop = reader.getattr("pages")?.get_item(0)?.getattr("cropbox")?;
        let fields = pdf_details(
            crop.getattr("width")?.extract()?,
            crop.getattr("height")?.extract()?,
            &reader.getattr("metadata")?,
        )?;
        result.call_method1("update", (fields,))?;
    }
    Ok(result)
}

pub(crate) fn pdf_selection<'py>(
    reader: &Value<'py>,
    indices: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = reader.py();
    let writer = py.import("pypdf")?.call_method0("PdfWriter")?;
    writer.call_method("append", (reader,), Some(&obj!(py, "pages"=>indices)))?;
    Ok(writer)
}

#[pyfunction]
pub(super) fn pdf_edit<'py>(
    operation: &str,
    readers: &List<'py>,
    plan: &Value<'py>,
    angle: i32,
    quality: &str,
    original: &Value<'py>,
    write: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = readers.py();
    let writer = py.import("pypdf")?.getattr("PdfWriter")?;
    let reader = readers.get_item(0)?;
    match operation {
        "merge" => {
            let out = writer.call0()?;
            pdf_merge(&out, readers)?;
            write.call1((out,))
        }
        "delete" => write.call1((pdf_selection(&reader, &plan.get_item("picks")?)?,)),
        _ => {
            let out = writer.call((), Some(&obj!(py, "clone_from"=>reader)))?;
            if operation == "rotate" {
                pdf_rotation(&out, &plan.get_item("rotated")?, angle)?;
                return write.call1((out,));
            }
            let filter = py
                .import("PIL.Image")?
                .getattr("Resampling")?
                .getattr("LANCZOS")?;
            pdf_compress(&out.getattr("pages")?, quality, &filter)?;
            out.call_method0("compress_identical_objects")?;
            let packed = write.call1((out,))?;
            Ok(if packed.len()? < original.len()? {
                packed
            } else {
                original.clone()
            })
        }
    }
}

#[pyfunction]
pub(super) fn pdf_upright<'py>(
    source: &Value<'py>,
    write: &Value<'py>,
) -> PyResult<(Value<'py>, (f64, f64), [Rect; 2])> {
    let writer = source.py().import("pypdf")?.call_method0("PdfWriter")?;
    let page = writer.call_method1("add_page", (source,))?;
    if page.getattr("rotation")?.is_truthy()? {
        page.call_method0("transfer_rotation_to_content")?;
    }
    let data = write.call1((writer,))?;
    let crop = page.getattr("cropbox")?;
    let point = |i: usize| crop.get_item(i)?.extract::<f64>();
    let (size, boxes) = spread_boxes((point(0)?, point(1)?, point(2)?, point(3)?));
    Ok((data, size, boxes))
}

fn side<'py>(image: &Value<'py>, right: bool) -> PyResult<Value<'py>> {
    let size = image.getattr("size")?.extract()?;
    image.call_method1("crop", (spread_crop(size, right),))
}

#[pyfunction]
pub(super) fn pdf_thumbnail(image: &Value<'_>, right: Option<bool>) -> PyResult<String> {
    let image = match right {
        Some(right) => side(image, right)?,
        None => image.clone(),
    };
    image.call_method1("thumbnail", ((180, 180),))?;
    base64_text(&scan_png(&image)?)
}

// В итоговый PDF попадают только пиксели и строки этой стороны, без ресурсов соседней.
#[pyfunction]
pub(super) fn pdf_halves<'py>(
    image: &Value<'py>,
    texts: &Value<'py>,
    right_first: bool,
) -> PyResult<Vec<(Value<'py>, Value<'py>)>> {
    [right_first, !right_first]
        .into_iter()
        .map(|right| {
            let picture = scan_png(&side(image, right)?)?;
            Ok((picture, texts.get_item(usize::from(right))?))
        })
        .collect()
}

#[pyfunction]
pub(super) fn pdf_photo<'py>(
    img: &Value<'py>,
    out: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = img.py();
    let (width, height) = img.getattr("size")?.extract::<(u64, u64)>()?;
    if width.saturating_mul(height) > 20_000_000 {
        return Err(PyErr::from_value(
            error.call1(("Уменьшите картинку до 20 мегапикселей",))?,
        ));
    }
    let image = py
        .import("PIL.ImageOps")?
        .call_method1("exif_transpose", (img,))?
        .call_method1("convert", ("RGBA",))?;
    let canvas = py
        .import("PIL.Image")?
        .call_method1("new", ("RGB", image.getattr("size")?, "white"))?;
    let mask = image.call_method1("getchannel", ("A",))?;
    canvas.call_method("paste", (image,), Some(&obj!(py,"mask"=>mask)))?;
    canvas.call_method("save", (out, "PDF"), Some(&obj!(py,"resolution"=>150)))?;
    out.call_method0("getvalue")
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pdf_describe, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_edit, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_upright, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_thumbnail, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_halves, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_photo, m)?)?;
    Ok(())
}
