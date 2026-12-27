"""Кадры обмена с процессом конвертера и применение планов документов."""
import struct


def office_request(suffix, target, size, pairs, maximum):
    if (suffix, target) in pairs and 0 < size <= maximum:
        return struct.pack("!II", pairs.index((suffix, target)), size)


def office_header(header, count, maximum):
    if len(header) == 8:
        index, size = struct.unpack("!II", header)
        if index < count and 0 < size <= maximum:
            return index, size


def office_size(header, maximum):
    if len(header) == 4:
        size, = struct.unpack("!I", header)
        if 0 < size <= maximum:
            return size


def office_result(data, suffix, maximum):
    return 0 < len(data) <= maximum and (suffix != ".pdf" or data.startswith(b"%PDF-"))


def office_environment(path, temp):
    return {"PATH": path, "HOME": temp, "TMPDIR": temp, "OSL_SOCKET_PATH": temp, "LANG": "C.UTF-8",
            "QT_QPA_PLATFORM": "offscreen", "CALIBRE_TEMP_DIR": temp}


def document_environment(path, work, env):
    return {"PATH": path, "HOME": work, "TMPDIR": work, "STUDIO_DOCUMENT_CHILD": "1",
            **{key: env[key] for key in ("SYSTEMROOT", "TEMP", "TMP") if key in env}}


def pdf_inputs(operation, count):
    if operation == "merge":
        if count < 2:
            return "Для объединения выберите два или больше PDF"
    elif count != 1:
        return "Выберите один PDF"


def pdf_merge(writer, readers):
    for index, reader in enumerate(readers, 1):
        if reader.get_fields():
            reader.add_form_topname(f"document{index}")
        writer.append(reader)


def pdf_png_names(stem, picks):
    return [(index, f"{stem}-{index + 1:02d}.png") for index in picks]


def pdf_crops(layer, boxes):
    return [layer.get_text_bounded(*box) for box in boxes]


def sheet_chart(tab, graph, reference, placement, first_value):
    last, max_row, anchor = placement
    graph.title = str(tab.cell(1, first_value).value)
    graph.add_data(reference(tab, min_col=first_value, max_col=last, min_row=1,
                             max_row=max_row), titles_from_data=True)
    graph.set_categories(reference(tab, min_col=1, min_row=2, max_row=max_row))
    tab.add_chart(graph, anchor)


def sheet_conditions(book, settings):
    info = book.create_sheet("Условия")
    for key, value in settings:
        info.append([key, value])
    info.column_dimensions["A"].width = 20
    info.column_dimensions["B"].width = 64


def slide_content(deck, plan, inches, pt):
    is_title, title, notes, lines, picture = plan
    slide = deck.slides.add_slide(deck.slide_layouts[0 if is_title else 1])
    slide.shapes.title.text = title
    slide.shapes.title.width = inches(12)
    if notes:
        slide.notes_slide.notes_text_frame.text = notes
    area = slide.placeholders[1]
    area.width = inches(6.7 if picture else 12)
    frame = area.text_frame
    for index, (level, part) in enumerate(lines):
        paragraph = frame.add_paragraph() if index else frame.paragraphs[0]
        paragraph.text, paragraph.level = part, level
    for p in frame.paragraphs:
        p.font.size = pt(19)
    return slide
