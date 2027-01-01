//! Изображения в памяти. Pillow декодирует и кодирует, здесь управляются
//! пределы, порядок операций и время жизни открытого растра.
use crate::{
    binary::base64_data,
    bounded_body::picture_encoded,
    gallery_flow::photo_variants,
    gallery_replay::{gallery_row, photo_text_view},
    gallery_state::gallery_mcp_query,
    gallery_tasks::photo_result,
    page_images::scan_photo_status,
    picture_pipeline::{
        picture_brush, picture_mask, picture_merge, picture_normalize, picture_result,
        picture_thumbnail, picture_upscale,
    },
    scan_images::{
        scan_empty, scan_estimate, scan_heading_image, scan_straighten, scan_thumbnail,
        scan_variant,
    },
    scan_review::scan_rgb,
    sqlite::{Db, Obj as V},
};
use pyo3::exceptions::{PyEOFError, PyOSError, PySyntaxError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type D<'py> = Bound<'py, PyDict>;
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

pub(super) fn with_image<'py, T>(
    data: &V<'py>,
    formats: Option<&[&str]>,
    read: impl FnOnce(&V<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = data.py();
    let options = PyDict::new(py);
    if let Some(formats) = formats {
        options.set_item("formats", PyTuple::new(py, formats)?)?;
    }
    let input = py.import("io")?.call_method1("BytesIO", (data,))?;
    let image = py
        .import("PIL.Image")?
        .call_method("open", (input,), Some(&options))?;
    let result = read(&image);
    // __exit__ закрывает дескриптор, сохраняя загруженные пиксели.
    image.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    result
}

pub(super) fn bomb(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
    let image = py.import("PIL.Image")?;
    Ok(e.is_instance(py, &image.getattr("DecompressionBombError")?)
        || e.is_instance(py, &image.getattr("DecompressionBombWarning")?))
}

fn png<'py>(image: &V<'py>) -> PyResult<V<'py>> {
    picture_encoded(image, "PNG", &PyDict::new(image.py()))
}

#[pyfunction]
pub(super) fn photo_upload<'py>(
    data: &V<'py>,
    limit: u64,
    fit: bool,
    normal: u64,
    transpose: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    with_image(data, None, |image| {
        picture_normalize(image, limit, fit, normal, transpose)?
            .as_ref()
            .map(png)
            .transpose()
    })
}

#[pyfunction]
pub(super) fn photo_upload_mask<'py>(
    data: &V<'py>,
    source: &V<'py>,
    size: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    with_image(data, None, |image| {
        let (mask, reason) = picture_mask(image, source, size)?;
        match mask {
            Some(mask) => png(&mask),
            None => Err(PyErr::from_value(error.call1((reason,))?)),
        }
    })
}

/// Preserve decoded source pixels wherever the selection is black.
#[pyfunction]
pub(super) fn photo_merge_mask<'py>(
    source: &V<'py>,
    edited: &V<'py>,
    mask: &V<'py>,
) -> PyResult<V<'py>> {
    let image = source.py().import("PIL.Image")?;
    with_image(source, None, |a| {
        with_image(edited, None, |b| {
            with_image(mask, None, |c| {
                png(&picture_merge(
                    a,
                    b,
                    c,
                    &image.getattr("Resampling")?.getattr("LANCZOS")?,
                    &image.getattr("composite")?,
                )?)
            })
        })
    })
}

#[pyfunction]
fn photo_fit_mask<'py>(
    mask: &V<'py>,
    image: &V<'py>,
    size: &V<'py>,
    limit: u64,
) -> PyResult<V<'py>> {
    if image.is_none() {
        return Ok(mask.clone());
    }
    let py = mask.py();
    let target = size.call1((image,))?.extract()?;
    let nearest = py
        .import("PIL.Image")?
        .getattr("Resampling")?
        .getattr("NEAREST")?;
    match with_image(mask, None, |p| picture_brush(p, target, limit, &nearest)) {
        Ok(Some(fitted)) => png(&fitted),
        Ok(None) => Ok(mask.clone()),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || bomb(py, &e)? =>
        {
            Ok(mask.clone())
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn photo_upscale_size(data: &V<'_>, body: &V<'_>, error: &V<'_>) -> PyResult<String> {
    let (size, orientation) = with_image(data, None, |image| {
        Ok((
            image.getattr("size")?.extract()?,
            image.call_method0("getexif")?.call_method1("get", (274,))?,
        ))
    })?;
    match picture_upscale(
        size,
        &orientation,
        body.getattr("scale")?.extract()?,
        body.getattr("mode")?.eq("fast")?,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(data.py()) => Err(PyErr::from_value(
            error.call1((e.value(data.py()).str()?,))?,
        )),
        other => other,
    }
}

#[pyfunction]
fn photo_decode_reply<'py>(
    body: &V<'py>,
    external: bool,
    error: &V<'py>,
) -> PyResult<(V<'py>, Option<V<'py>>)> {
    let py = body.py();
    let (url, data, seed) = photo_result(body)?;
    if external && url {
        return Err(PyErr::from_value(
            error.call1(("url", "сервис вернул ссылку, а не картинку"))?,
        ));
    }
    let value = data.unwrap_or_else(|| py.None().into_bound(py));
    match base64_data(&value) {
        Ok(bytes) => Ok((bytes.into_any(), seed)),
        Err(e)
            if e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance(py, &py.import("binascii")?.getattr("Error")?) =>
        {
            Err(PyErr::from_value(
                error.call1(("no_image", "шлюз не вернул картинку"))?,
            ))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn photo_result_mime<'py>(
    data: &V<'py>,
    types: &D<'py>,
    pixels: u64,
    limit: usize,
    error: &V<'py>,
    invalid: &str,
) -> PyResult<V<'py>> {
    let py = data.py();
    let too_big = || {
        error
            .call1((
                "too_big",
                format!(
                    "сервис вернул картинку больше предела ({} Мп, {} МиБ)",
                    pixels / 1_000_000,
                    limit >> 20
                ),
            ))
            .map(PyErr::from_value)
    };
    if data.len()? > limit {
        return Err(too_big()?);
    }
    // Не меняем фильтры предупреждений при одновременной обработке разных ответов.
    match with_image(data, None, |image| picture_result(image, types, pixels)) {
        Ok((_, true)) => return Err(too_big()?),
        Ok((Some(mime), false)) => return Ok(mime),
        Err(e) if bomb(py, &e)? => return Err(too_big()?),
        Err(e)
            if !(e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PySyntaxError>(py)
                || e.is_instance_of::<PyEOFError>(py)) =>
        {
            return Err(e);
        }
        _ => (),
    }
    Err(PyErr::from_value(error.call1(("not_image", invalid))?))
}

#[pyfunction]
fn photo_preview_webp<'py>(data: &V<'py>, side: u32) -> PyResult<Option<V<'py>>> {
    let py = data.py();
    match with_image(data, None, |image| {
        picture_encoded(
            &picture_thumbnail(image, side)?,
            "WEBP",
            &obj!(py,"quality"=>80),
        )
    }) {
        Ok(value) => Ok(Some(value)),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance(
                    py,
                    &py.import("PIL.Image")?.getattr("DecompressionBombError")?,
                ) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn scan_photo_header(
    data: &V<'_>,
    formats: Vec<String>,
    limit: u64,
    error: &V<'_>,
    invalid: &str,
    too_big: &str,
) -> PyResult<String> {
    let py = data.py();
    let status = match with_image(data, None, |image| {
        Ok((
            image.getattr("format")?.extract::<Option<String>>()?,
            image.getattr("size")?.extract()?,
        ))
    }) {
        Ok((fmt, size)) => match scan_photo_status(fmt.as_deref(), size, formats, limit) {
            Some(status) => status,
            None => return Ok(fmt.unwrap_or_default()),
        },
        Err(e) if bomb(py, &e)? => 413,
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => 415,
        Err(e) => return Err(e),
    };
    Err(PyErr::from_value(error.call1((
        if status == 415 { invalid } else { too_big },
        status,
    ))?))
}

#[pyfunction]
fn scan_photo_png<'py>(
    data: &V<'py>,
    side: usize,
    error: &V<'py>,
    invalid: &str,
) -> PyResult<V<'py>> {
    let py = data.py();
    match with_image(data, None, |image| scan_rgb(image, Some(side))) {
        Ok(image) => scan_thumbnail(&image, side),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || bomb(py, &e)? =>
        {
            Err(PyErr::from_value(error.call1((invalid, 415))?))
        }
        Err(e) => Err(e),
    }
}

fn gray<'py>(data: &V<'py>) -> PyResult<V<'py>> {
    with_image(data, None, |image| image.call_method1("convert", ("L",)))
}

#[pyfunction]
fn scan_png_blank(data: &V<'_>, threshold: f64) -> PyResult<bool> {
    scan_empty(&gray(data)?, threshold)
}

#[pyfunction]
fn scan_png_glyphs(data: &V<'_>) -> PyResult<usize> {
    scan_estimate(&gray(data)?)
}

#[pyfunction]
fn scan_png_contrast<'py>(data: &V<'py>) -> PyResult<Option<V<'py>>> {
    scan_variant(&gray(data)?)
}

#[pyfunction]
fn scan_png_heading<'py>(data: &V<'py>, side: f64) -> PyResult<Option<V<'py>>> {
    with_image(data, None, |image| scan_heading_image(image, side))
}

#[pyfunction]
fn scan_png_deskew<'py>(data: &V<'py>, side: usize) -> PyResult<V<'py>> {
    with_image(data, None, |image| scan_straighten(image, data, side))
}

#[pyfunction]
fn gallery_owned<'py>(
    db: &V<'py>,
    uid: i64,
    id: V<'py>,
    video: bool,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let (sql, args) = gallery_row(uid, id, video);
    let row = db.one(&sql, args)?;
    if row.is_none() {
        let message = if video {
            "такого ролика нет"
        } else {
            "такой картинки нет"
        };
        return Err(PyErr::from_value(
            error.call1((404, obj!(db.py(),"code"=>"gone","message"=>message)))?,
        ));
    }
    Ok(row)
}

#[pyfunction]
fn gallery_remote<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    id: &V<'py>,
    video: bool,
    status: bool,
    base: &str,
) -> PyResult<V<'py>> {
    let (sql, args) = gallery_mcp_query(uid, id, video, status)?;
    db.one(&(base.to_owned() + &sql), args)
}

#[pyfunction]
pub(super) fn gallery_variants<'py>(
    db: &V<'py>,
    uid: i64,
    id: &V<'py>,
    row: &V<'py>,
    remote: bool,
    limit: usize,
    out: &V<'py>,
) -> PyResult<D<'py>> {
    let py = db.py();
    let flags = obj!(py,"with_chain"=>false);
    let made_from = |source: V<'py>| -> PyResult<Bound<'py, PyList>> {
        let rows = PyList::empty(py);
        if !source.is_none() {
            let query = photo_variants(uid, &source, id, limit)?;
            let result = db.call_method1("execute", query.cast::<PyTuple>()?)?;
            for row in result.try_iter()? {
                rows.append(out.call((row?,), Some(&flags))?)?;
            }
        }
        Ok(rows)
    };
    let siblings = if remote {
        PyList::empty(py)
    } else {
        made_from(row.get_item("source_media_id")?)?
    };
    Ok(obj!(py,"siblings"=>siblings,"children"=>made_from(row.get_item("media_id")?)?))
}

#[pyfunction]
pub(super) fn gallery_text_status<'py>(
    job: &V<'py>,
    uid: &V<'py>,
    kind: &V<'py>,
    now: &V<'py>,
    words: &V<'py>,
    replies: Triple<'py>,
) -> PyResult<V<'py>> {
    let (error, status, response) = replies;
    let (available, result) = photo_text_view(job, uid, kind, now, words)?;
    if !available {
        return Err(PyErr::from_value(error.call1((404, result))?));
    }
    if let Some(result) = result {
        let headers = obj!(job.py(),"Cache-Control"=>"no-store");
        return response.call((result,), Some(&obj!(job.py(),"headers"=>headers)));
    }
    status.call1((job,))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_upload, m)?)?;
    m.add_function(wrap_pyfunction!(photo_upload_mask, m)?)?;
    m.add_function(wrap_pyfunction!(photo_merge_mask, m)?)?;
    m.add_function(wrap_pyfunction!(photo_fit_mask, m)?)?;
    m.add_function(wrap_pyfunction!(photo_upscale_size, m)?)?;
    m.add_function(wrap_pyfunction!(photo_decode_reply, m)?)?;
    m.add_function(wrap_pyfunction!(photo_result_mime, m)?)?;
    m.add_function(wrap_pyfunction!(photo_preview_webp, m)?)?;
    m.add_function(wrap_pyfunction!(scan_photo_header, m)?)?;
    m.add_function(wrap_pyfunction!(scan_photo_png, m)?)?;
    m.add_function(wrap_pyfunction!(scan_png_blank, m)?)?;
    m.add_function(wrap_pyfunction!(scan_png_glyphs, m)?)?;
    m.add_function(wrap_pyfunction!(scan_png_contrast, m)?)?;
    m.add_function(wrap_pyfunction!(scan_png_heading, m)?)?;
    m.add_function(wrap_pyfunction!(scan_png_deskew, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_owned, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_remote, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_variants, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_text_status, m)?)?;
    Ok(())
}
