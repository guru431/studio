"""Проверка состава распаковываемых архивов до чтения файлов."""


def check_package(entries, maximum):
    if (len(entries) > 4000 or sum(f.file_size for f in entries) > maximum
            or len({f.filename for f in entries}) != len(entries)):
        raise ValueError("слишком большой объём распакованных данных")


def fb2_entry(entries, maximum):
    books = [entry for entry in entries if entry.filename.lower().endswith(".fb2")]
    if len(books) != 1 or books[0].file_size > maximum:
        raise ValueError("ожидается один файл FB2 до 20 МиБ")
    return books[0]


def zip_entries(members, limit):
    entries = [f for f in members if not f.is_dir()]
    if len(entries) > limit:
        raise ValueError("архив превышает лимит")
    return [(f.filename.replace("\\", "/"), f) for f in entries]


def tar_contents(archive, limit, maximum, read):
    result = []
    size = 0
    for i, item in enumerate(archive):
        size += item.size
        if i >= limit or size > maximum or item.size < 0:
            raise OverflowError("архив превышает лимит")
        if item.isfile():
            result.append((item.name.removeprefix("./"), read(item)))
        elif not item.isdir():
            raise OverflowError("архив содержит ссылки или специальные файлы")
    return result
