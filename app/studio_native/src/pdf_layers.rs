//! Слой OCR. Сначала формируем операторы всех страниц, затем шрифты
//! и ссылки на ресурсы. PDFium работает только под замком вызывающей стороны.
use crate::layout::PdfFonts;
use crate::page_images::{pdf_picture, pdf_picture_mode, scan_scale};
use crate::pdf_render::pdf_translation_scale;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Page<'py> = (Value<'py>, String, Option<Value<'py>>);

struct Objects<'py> {
    writer: Value<'py>,
    names: Value<'py>,
    numbers: Value<'py>,
    floats: Value<'py>,
    dicts: Value<'py>,
    arrays: Value<'py>,
    streams: Value<'py>,
}

impl<'py> Objects<'py> {
    fn new(writer: &Value<'py>) -> PyResult<Self> {
        let module = writer.py().import("pypdf.generic")?;
        Ok(Self {
            writer: writer.clone(),
            names: module.getattr("NameObject")?,
            numbers: module.getattr("NumberObject")?,
            floats: module.getattr("FloatObject")?,
            dicts: module.getattr("DictionaryObject")?,
            arrays: module.getattr("ArrayObject")?,
            streams: module.getattr("DecodedStreamObject")?,
        })
    }
    fn name(&self, s: &str) -> PyResult<Value<'py>> {
        self.names.call1((s,))
    }
    fn num(&self, n: i64) -> PyResult<Value<'py>> {
        self.numbers.call1((n,))
    }
    fn dict(&self) -> PyResult<Value<'py>> {
        self.dicts.call0()
    }
    fn add(&self, v: &Value<'py>) -> PyResult<Value<'py>> {
        self.writer.call_method1("_add_object", (v,))
    }
    fn stream(&self, bytes: &[u8]) -> PyResult<Value<'py>> {
        let obj = self.streams.call0()?;
        obj.call_method1("set_data", (PyBytes::new(self.writer.py(), bytes),))?;
        self.add(&obj)
    }
    fn fonts(&self, codes: &PdfFonts, glyph: i64) -> PyResult<Vec<Value<'py>>> {
        let py = self.writer.py();
        let refs = (0..codes.count())
            .map(|_| self.add(&self.dict()?))
            .collect::<PyResult<Vec<_>>>()?;
        let char_proc = self.stream(format!("{glyph} 0 d0").as_bytes())?;
        let g = self.name("/g")?;
        for (i, r) in refs.iter().enumerate() {
            let (last, data) = codes.cmap(i)?;
            let font = r.call_method0("get_object")?;
            font.set_item(self.name("/Type")?, self.name("/Font")?)?;
            font.set_item(self.name("/Subtype")?, self.name("/Type3")?)?;
            let bbox = [0, -200, glyph, 800]
                .into_iter()
                .map(|n| self.num(n))
                .collect::<PyResult<Vec<_>>>()?;
            let matrix = [0.001, 0., 0., 0.001, 0., 0.]
                .into_iter()
                .map(|v| self.floats.call1((v,)))
                .collect::<PyResult<Vec<_>>>()?;
            font.set_item(self.name("/FontBBox")?, self.arrays.call1((bbox,))?)?;
            font.set_item(self.name("/FontMatrix")?, self.arrays.call1((matrix,))?)?;
            let glyphs = self.dict()?;
            glyphs.set_item(&g, &char_proc)?;
            font.set_item(self.name("/CharProcs")?, glyphs)?;
            let encoding = self.dict()?;
            encoding.set_item(self.name("/Type")?, self.name("/Encoding")?)?;
            let names = PyList::new(py, std::iter::repeat_n(&g, last + 1))?;
            names.insert(0, self.num(0)?)?;
            encoding.set_item(self.name("/Differences")?, self.arrays.call1((names,))?)?;
            font.set_item(self.name("/Encoding")?, encoding)?;
            font.set_item(self.name("/FirstChar")?, self.num(0)?)?;
            font.set_item(self.name("/LastChar")?, self.num(last as i64)?)?;
            let widths = PyList::new(py, std::iter::repeat_n(self.num(glyph)?, last + 1))?;
            font.set_item(self.name("/Widths")?, self.arrays.call1((widths,))?)?;
            font.set_item(self.name("/Resources")?, self.dict()?)?;
            font.set_item(self.name("/ToUnicode")?, self.stream(&data)?)?;
        }
        Ok(refs)
    }

    fn image(&self, data: Value<'py>, w: i64, h: i64, flate: bool) -> PyResult<Value<'py>> {
        let picture = self.streams.call0()?;
        picture.setattr("_data", data)?;
        picture.set_item(self.name("/Type")?, self.name("/XObject")?)?;
        picture.set_item(self.name("/Subtype")?, self.name("/Image")?)?;
        picture.set_item(self.name("/Width")?, self.num(w)?)?;
        picture.set_item(self.name("/Height")?, self.num(h)?)?;
        picture.set_item(self.name("/ColorSpace")?, self.name("/DeviceRGB")?)?;
        picture.set_item(self.name("/BitsPerComponent")?, self.num(8)?)?;
        if flate {
            return picture.call_method0("flate_encode");
        }
        picture.set_item(self.name("/Filter")?, self.name("/DCTDecode")?)?;
        Ok(picture)
    }

    fn overlay(&self, page: Page<'py>, refs: &[Value<'py>]) -> PyResult<()> {
        let (out, ops, picture) = page;
        if ops.is_empty() {
            return Ok(());
        }
        let resources = self.dict()?;
        let fonts = self.dict()?;
        for (i, r) in refs.iter().enumerate() {
            fonts.set_item(self.name(&format!("/StudioOcr{i}"))?, r)?;
        }
        resources.set_item(self.name("/Font")?, fonts)?;
        let target = if let Some(image) = &picture {
            let images = self.dict()?;
            images.set_item(self.name("/StudioPage")?, image)?;
            resources.set_item(self.name("/XObject")?, images)?;
            out.clone()
        } else {
            out.py()
                .import("pypdf")?
                .getattr("PageObject")?
                .call_method1("create_blank_page", (&self.writer, 1, 1))?
        };
        target.set_item(self.name("/Resources")?, resources)?;
        target.set_item(self.name("/Contents")?, self.stream(ops.as_bytes())?)?;
        if picture.is_none() {
            out.call_method1("merge_page", (target,))?;
        }
        Ok(())
    }
}

#[pyfunction]
pub(crate) fn pdf_overlay(
    writer: &Value<'_>,
    reader: &Value<'_>,
    pages: &Value<'_>,
    output: &Value<'_>,
    raster: &Value<'_>,
    settings: (i64, f64, f64, i64),
) -> PyResult<()> {
    let (side, scale, baseline, glyph) = settings;
    let objects = Objects::new(writer)?;
    let mut fonts = PdfFonts::default();
    let mut texts = Vec::new();
    let mut compressed = 0usize;
    for page in pages.try_iter()? {
        let page = page?;
        let index = page.getattr("index")?;
        let image = page.getattr("image")?;
        let size = page.getattr("size")?;
        let mode = pdf_picture_mode(!index.is_none(), !image.is_none(), size.is_truthy()?);
        let mut text = |area| {
            fonts.text(
                page.getattr("lines")?.extract()?,
                area,
                scale,
                baseline,
                glyph as f64,
            )
        };
        match mode {
            "source" => {
                let src = reader.getattr("pages")?.get_item(index)?;
                let out = writer.call_method1("add_page", (src,))?;
                if out.call_method1("get", ("/Rotate",))?.is_truthy()? {
                    out.call_method0("transfer_rotation_to_content")?;
                }
                let crop = out.getattr("cropbox")?;
                let coord = |k: &str| crop.getattr(k)?.extract::<f64>();
                let ops = text((
                    coord("left")?,
                    coord("bottom")?,
                    coord("right")?,
                    coord("top")?,
                ))?;
                texts.push((out, ops, None));
            }
            "blank" => {
                writer.call_method1("add_blank_page", (595, side))?;
            }
            _ => {
                let flate = mode == "flate";
                let (data, w, h): (Value<'_>, i64, i64) =
                    raster.call1((image, flate))?.extract()?;
                let (width, height, mut draw) =
                    pdf_picture(w as f64, h as f64, side as f64, size.extract()?);
                let out = writer.call_method1("add_blank_page", (width, height))?;
                let picture = objects.image(data, w, h, flate)?;
                if !output.is_none() {
                    compressed = compressed.saturating_add(picture.getattr("_data")?.len()?);
                    output.call_method1("check_size", (compressed,))?;
                }
                draw.push_str(&text((0., 0., width, height))?);
                texts.push((out, draw, Some(objects.add(&picture)?)));
            }
        }
    }
    let refs = objects.fonts(&fonts, glyph)?;
    for page in texts {
        objects.overlay(page, &refs)?
    }
    Ok(())
}

#[pyfunction]
pub(super) fn pdf_bitmap<'py>(
    pdf: &Value<'py>,
    index: &Value<'py>,
    dpi: f64,
    maximum: f64,
) -> PyResult<Option<Value<'py>>> {
    if index.lt(0)? || index.ge(pdf.len()?)? {
        return Ok(None);
    }
    let page = pdf.get_item(index)?;
    let render = || -> PyResult<Value<'py>> {
        let scale = scan_scale(page.call_method0("get_size")?.extract()?, dpi, maximum);
        let args = obj!(pdf.py(),"scale"=>scale,"draw_annots"=>true,"force_halftone"=>true);
        let bitmap = page.call_method("render", (), Some(&args))?;
        let rgb = bitmap
            .call_method0("to_pil")
            .and_then(|v| v.call_method1("convert", ("RGB",)));
        bitmap.call_method0("close")?;
        rgb
    };
    let result = render();
    page.call_method0("close")?;
    result.map(Some)
}

#[pyfunction]
pub(super) fn pdf_layout_pages(
    doc: &Value<'_>,
    editor: &Value<'_>,
    canvas: &Value<'_>,
    image_reader: &Value<'_>,
    string_width: &Value<'_>,
) -> PyResult<()> {
    let mut pixels = 0.;
    let translate = !canvas.is_none();
    for page in doc.try_iter()? {
        let page = page?;
        let mut write = || -> PyResult<()> {
            let size = page.call_method0("get_size")?;
            let (scale, total) = pdf_translation_scale(size.extract()?, pixels)?;
            pixels = total;
            if translate {
                canvas.call_method1("setPageSize", (&size,))?;
                let args = obj!(doc.py(),"scale"=>scale);
                let bitmap = page.call_method("render", (), Some(&args))?;
                let image = image_reader.call1((bitmap.call_method0("to_pil")?,))?;
                canvas.call_method1(
                    "drawImage",
                    (image, 0, 0, size.get_item(0)?, size.get_item(1)?),
                )?;
            }
            let layer = page.call_method0("get_textpage")?;
            let result = editor.call_method1("page", (&layer, canvas, string_width));
            layer.call_method0("close")?;
            result.map(|_| ())
        };
        let result = write();
        page.call_method0("close")?;
        result?;
        if translate {
            canvas.call_method0("showPage")?;
        }
    }
    if translate {
        canvas.call_method0("save")?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn pdf_rotation(writer: &Value<'_>, rotated: &Value<'_>, angle: i32) -> PyResult<()> {
    let pages = writer.getattr("pages")?;
    for index in rotated.try_iter()? {
        pages.get_item(index?)?.call_method1("rotate", (angle,))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn pdf_combine<'py>(
    files: &Value<'py>,
    convert: &Value<'py>,
    maximum: usize,
) -> PyResult<Option<List<'py>>> {
    let merged = PyList::empty(files.py());
    let mut size = 0usize;
    for file in files.try_iter()? {
        let file = file?;
        let data = convert.call1((file.get_item(1)?,))?;
        size = size.saturating_add(data.len()?);
        merged.append((file.get_item(0)?, data))?;
    }
    Ok((size <= maximum).then_some(merged))
}

#[pyfunction]
fn pdf_archive(
    archive: &Value<'_>,
    entries: &Value<'_>,
    render: &Value<'_>,
    png: bool,
) -> PyResult<()> {
    for entry in entries.try_iter()? {
        let entry = entry?;
        let (name, arg) = if png {
            (entry.get_item(1)?, entry.get_item(0)?)
        } else {
            let indices = PyList::empty(archive.py());
            for pair in entry.get_item(1)?.try_iter()? {
                indices.append(pair?.get_item(1)?)?;
            }
            (entry.get_item(0)?, indices.into_any())
        };
        archive.call_method1("writestr", (name, render.call1((arg,))?))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn pdf_table_parts<'py>(catalog: &Value<'py>) -> PyResult<(List<'py>, List<'py>)> {
    let grids = PyList::empty(catalog.py());
    let index = PyList::empty(catalog.py());
    for item in catalog.try_iter()? {
        let item = item?;
        grids.append(item.get_item(0)?)?;
        index.append((item.get_item(1)?, item.get_item(2)?))?;
    }
    Ok((grids, index))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pdf_overlay, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_bitmap, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_layout_pages, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_rotation, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_combine, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_archive, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_table_parts, m)?)?;
    Ok(())
}
