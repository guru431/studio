"""Подготовка ответа MCP без выпуска билетов на скачивание."""
import json

from .reference_mcp import blocks, clean_text, mcp_artifacts, mcp_result_text, mcp_first_text


def present_files(result, jobs, inline, allowed):
    downloads = []
    data = result.get("structuredContent")
    files = []
    for item in blocks(result):
        mime, encoded = item.get("mimeType"), item.get("data")
        if (isinstance(mime, str) and mime in inline and isinstance(encoded, str) and encoded.isascii()
                and item.get("type") in ("image", "audio")):
            files.append({"mime": mime, "base64": encoded})
    if not isinstance(data, dict):
        return mcp_first_text(result), files, downloads
    metadata = {item.get("id"): item for item in data.get("artifacts", [])[:128]
                if isinstance(item, dict) and isinstance(item.get("id"), str)} if isinstance(data.get("artifacts"), list) else {}
    for aid, mime, name in mcp_artifacts(data):
        mime = mime if mime in allowed else "application/octet-stream"
        # имя файла — для скачивания (`.srt`, `.docx`, `.md` под своим именем): только последняя часть пути
        plain = name.replace("\\", "/").rsplit("/", 1)[-1][:80]
        details = {"mime": mime, "name": name}
        downloads.append((aid, mime, plain, details))
        item = metadata[aid]
        if jobs and "expires_at" in item and isinstance(item.get("path"), str):
            expires = item["expires_at"]
            if expires is None or type(expires) in (int, float) and 0 <= expires < 4102444800:
                details.update(path=item["path"], expires_at=expires, artifact_id=aid)
    text = mcp_result_text(data)
    if data.get("truncated"):
        text = "Текст сокращён. Полный текст доступен в файле.\n" + text
    if not text and not files and not downloads:
        text = json.dumps(data, ensure_ascii=False, indent=2)
    return clean_text(text), files, downloads
