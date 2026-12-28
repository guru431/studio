"""Невидимый слой PDF по страницам источника и снимкам."""
from pypdf import PageObject
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject,
                           NumberObject)


def _write_fonts(writer, refs, fonts, glyph_size):
    glyph = DecodedStreamObject()
    glyph.set_data(f"{glyph_size} 0 d0".encode("ascii"))
    glyph_ref = writer._add_object(glyph)
    for k, ref in enumerate(refs):
        last, data = fonts.cmap(k)
        cmap = DecodedStreamObject()
        cmap.set_data(data)
        font = ref.get_object()
        font.update({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type3"),
            NameObject("/FontBBox"): ArrayObject(NumberObject(v) for v in (0, -200, glyph_size, 800)),
            NameObject("/FontMatrix"): ArrayObject(FloatObject(v) for v in (0.001, 0, 0, 0.001, 0, 0)),
            NameObject("/CharProcs"): DictionaryObject({NameObject("/g"): glyph_ref}),
            NameObject("/Encoding"): DictionaryObject({
                NameObject("/Type"): NameObject("/Encoding"),
                NameObject("/Differences"): ArrayObject([NumberObject(0)] + [NameObject("/g")] * (last + 1))}),
            NameObject("/FirstChar"): NumberObject(0), NameObject("/LastChar"): NumberObject(last),
            NameObject("/Widths"): ArrayObject([NumberObject(glyph_size)] * (last + 1)),
            NameObject("/Resources"): DictionaryObject(),
            NameObject("/ToUnicode"): writer._add_object(cmap),
        })


def pdf_overlay(writer, reader, pages, output, raster, settings):
    from .reference import PdfFonts, pdf_picture, pdf_picture_mode
    side, scale, baseline, glyph = settings
    fonts = PdfFonts()

    def text(lines, box):
        return fonts.text(lines, box, scale, baseline, glyph)

    texts = []                                       # (страница writer, операторы) — шрифты известны в конце
    compressed = 0
    for page in pages:
        mode = pdf_picture_mode(page.index is not None, page.image is not None, bool(page.size))
        if mode == "source":
            out = writer.add_page(reader.pages[page.index])
            if out.get("/Rotate"):
                out.transfer_rotation_to_content()
            crop = out.cropbox
            texts.append((out, text(page.lines, (float(crop.left), float(crop.bottom), float(crop.right),
                                                  float(crop.top))), None))
            continue
        if mode == "blank":
            writer.add_blank_page(595, side)
            continue
        data, w, h = raster(page.image, mode == "flate")
        width, height, draw = pdf_picture(w, h, side, page.size or None)
        out = writer.add_blank_page(width, height)
        picture = DecodedStreamObject()
        picture._data = data
        picture.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
                        NameObject("/Width"): NumberObject(w), NameObject("/Height"): NumberObject(h),
                        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                        NameObject("/BitsPerComponent"): NumberObject(8),
                         **({} if mode == "flate" else {NameObject("/Filter"): NameObject("/DCTDecode")})})
        if mode == "flate":
            picture = picture.flate_encode()
        if output is not None:
            compressed += len(picture._data)
            output.check_size(compressed)
        texts.append((out, draw + text(page.lines, (0, 0, width, height)), writer._add_object(picture)))
    refs = [writer._add_object(DictionaryObject()) for _ in range(fonts.count())]
    _write_fonts(writer, refs, fonts, glyph)
    for out, ops, picture in texts:
        if not ops:
            continue
        resources = DictionaryObject({NameObject("/Font"): DictionaryObject(
            {NameObject(f"/StudioOcr{k}"): ref for k, ref in enumerate(refs)})})
        if picture is not None:
            resources[NameObject("/XObject")] = DictionaryObject({NameObject("/StudioPage"): picture})
        stream = DecodedStreamObject()
        stream.set_data(ops.encode("ascii"))
        if picture is not None:
            out[NameObject("/Resources")] = resources
            out[NameObject("/Contents")] = writer._add_object(stream)
            continue
        overlay = PageObject.create_blank_page(writer, 1, 1)     # слой поверх страницы исходника
        overlay[NameObject("/Resources")] = resources
        overlay[NameObject("/Contents")] = writer._add_object(stream)
        out.merge_page(overlay)


def pdf_bitmap(pdf, index, dpi, maximum):
    from .reference_page_images import scan_scale
    if not 0 <= index < len(pdf):
        return None
    page = pdf[index]
    try:
        scale = scan_scale(page.get_size(), dpi, maximum)
        bitmap = page.render(scale=scale, draw_annots=True, force_halftone=True)
        try:
            return bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
    finally:
        page.close()


def pdf_layout_pages(doc, editor, canvas, image_reader, string_width):
    from .reference_pdf_render import pdf_translation_scale
    pixels = 0
    for page in doc:
        try:
            w, h = page.get_size()
            scale, pixels = pdf_translation_scale((w, h), pixels)
            if canvas is not None:
                canvas.setPageSize((w, h))
                canvas.drawImage(image_reader(page.render(scale=scale).to_pil()), 0, 0, w, h)
            layer = page.get_textpage()
            try:
                editor.page(layer, canvas, string_width)
            finally:
                layer.close()
        finally:
            page.close()
        if canvas is not None:
            canvas.showPage()
    if canvas is not None:
        canvas.save()


def pdf_rotation(writer, rotated, angle):
    for index in rotated:
        writer.pages[index].rotate(angle)


def pdf_combine(files, convert, maximum):
    merged = [(name, convert(data)) for name, data in files]
    return merged if sum(len(data) for _, data in merged) <= maximum else None


def pdf_archive(archive, entries, render, png):
    if png:
        for index, name in entries:
            archive.writestr(name, render(index))
    else:
        for name, refs in entries:
            archive.writestr(name, render([n for _, n in refs]))


def pdf_table_parts(catalog):
    return [grid for grid, _, _ in catalog], [(page, caption) for _, page, caption in catalog]
