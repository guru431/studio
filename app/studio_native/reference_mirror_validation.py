"""Эталон проверок манифеста, конфликтов и назначения."""
from .reference_manifest import mirror_entries
from .reference_mirror_operations import mirror_transfer_policy, mirror_target_id
from .reference_mirror_transfer import mirror_destination
from .reference_mirrors import mirror_selection


def mirror_scan_result(data, missing, annotations, limits, directory, message, refuse):
    reasons, revisions = annotations
    entries = data.get("entries")
    if entries is None and missing and "entries" in data:
        return None
    try:
        entries = mirror_entries(entries, *limits, reasons, revisions)
    except ValueError:
        raise refuse(502, "bridge", "мост вернул неверный список файлов") from None
    if ".git" in entries and entries[".git"] != directory:
        raise refuse(409, "conflict", message)
    return entries


def mirror_check_exclusions(grp, agents, read, limit, names, require, errors):
    refuse, gone, invalid, words = errors
    try:
        exclude, patterns = read(grp)
    except invalid:
        raise refuse(409, "reenter", words) from None
    except LookupError:
        raise gone() from None
    try:
        return mirror_transfer_policy(agents, exclude, patterns, limit, names, require)
    except ValueError as exc:
        raise refuse(409, "patterns", str(exc)) from None


def mirror_selected_changes(plan, selected, updates, remove, refuse):
    try:
        return mirror_selection(plan["changes"], selected.keep, selected.overwrite, updates, remove)
    except ValueError as exc:
        if str(exc) == "keep":
            raise refuse(422, "invalid", "выбранный файл нельзя оставить в копии") from None
        if str(exc) == "conflict":
            raise refuse(409, "conflict", "в зеркале есть локальные изменения", local=True) from None
        if str(exc) == "empty":
            raise refuse(422, "invalid", "в плане не осталось изменений") from None
        raise


def mirror_new_destination(aid, body, refuse):
    if body.destination == aid or "/" in body.name or body.name.startswith("."):
        raise refuse(422, "invalid", "выберите другой компьютер и имя папки проекта")


def mirror_attach_target(target, body, metadata, private, refuse, bad):
    project = mirror_target_id(target)
    if project is None:
        raise refuse(502, "bridge", bad)
    try:
        folder, exists = mirror_destination(target, metadata)
    except ValueError:
        raise refuse(502, "bridge", bad) from None
    if body.existing and not exists:
        raise refuse(404, "not_found", "найденная папка больше недоступна — обновите поиск")
    private(body.destination, project)
    return project, folder


def mirror_diff_text(result, refuse):
    value = result.get("text")
    if not isinstance(value, str) or len(value) > 128 * 1024:
        raise refuse(413, "too_large", "файл слишком велик для просмотра разницы")
    return value


def mirror_diff_result(before, after, refuse):
    if before is None and after is None:
        raise refuse(404, "not_found", "файл больше не существует")
    return {"before": before or "", "after": after or ""}
