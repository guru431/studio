"""Эталон страниц каталога MCP и инструментов хода."""
from .reference_catalog import NAME, catalog_prompt, tool_name


def mcp_page(result, kind, seen, room, limits):
    title, description, arguments, uri = limits
    batch = result.get(kind)
    if not isinstance(batch, list):
        return "list", [], None, False
    if kind == "tools":
        page = batch
    elif kind == "prompts":
        page = [p for item in batch if (p := catalog_prompt(item, title, description, arguments)) is not None]
    else:
        page = [item for item in batch if isinstance(item, dict) and isinstance(item.get("uri"), str)
                and 0 < len(item["uri"]) <= uri]
    cursor = result.get("nextCursor")
    if len(page) >= room or not cursor:
        return None, page[:room], None, len(page) > room or bool(cursor)
    if not isinstance(cursor, str) or len(cursor) > 8192 or cursor in seen or not batch:
        return "cursor", [], None, False
    return None, page, cursor, False


def mcp_tool_valid(tool, schema):
    return bool(isinstance(tool, dict) and isinstance(tool.get("name"), str) and NAME.fullmatch(tool["name"])
                and (not schema or isinstance(tool.get("inputSchema"), dict)))


def prompt_valid(name, args, count, limit):
    return bool(isinstance(name, str) and NAME.fullmatch(name) and isinstance(args, dict)
                and len(args) <= count and all(isinstance(k, str) and NAME.fullmatch(k) and isinstance(v, str)
                                               and len(v) <= limit for k, v in args.items()))


def mcp_prompt_text(result, limit):
    messages = result.get("messages")
    texts = [m["content"]["text"] for m in messages if isinstance(m, dict)
             and m.get("role") == "user" and isinstance(m.get("content"), dict)
             and m["content"].get("type") == "text" and isinstance(m["content"].get("text"), str)
             ] if isinstance(messages, list) else []
    return "\n\n".join(texts)[:limit]


def mcp_resource_text(result, limit):
    contents = result.get("contents")
    text = "".join(part["text"] for part in contents if isinstance(part, dict) and isinstance(part.get("text"), str)
                   ) if isinstance(contents, list) else ""
    return text if len(text.encode("utf-8", "replace")) <= limit else None


def mcp_suggestions(servers, found):
    return [{"title": p["title"] or p["name"], "text": p["description"], "source": "mcp", "server": item["name"],
             "prompt": {"sid": item["id"], "name": p["name"], "arguments": p["arguments"]}}
            for item, prompts in zip(servers, found) for p in prompts]


def mcp_offers(server, candidates, taken, limits):
    cap, described, part, maximum = limits
    names, entries = set(taken), []
    trimmed = False
    for tool, web, automatic in candidates:
        if len(names) >= cap:
            trimmed = True
            continue
        name = tool_name(server, tool["name"], names, part, maximum)
        names.add(name)
        spec = {"type": "function", "function": {"name": name,
                "description": (f"{server}: {tool['name']}. " + str(tool.get("description", "")))[:described],
                "parameters": tool["inputSchema"]}}
        meta = tool.get("_meta")
        search = (automatic and web and tool["name"] == "web_search_ddgs"
                  and isinstance(meta, dict) and meta.get("studio/web-search") == "ddgs")
        entries.append((name, tool, spec, web, search))
    return entries, trimmed


def mcp_candidates(attachments, media, refused, limit):
    files = []
    for row in attachments:
        if row["message_id"] in refused:
            continue
        files.append({"table": "mcp_uploads", "key": "attachment_id", "id": row["id"], "name": row["name"],
                      "media_id": row["media_id"], "mime": row["mime"], "size": row["size"]})
        if len(files) >= limit:
            break
    for row in media:
        files.append({"table": "mcp_media_uploads", "key": "chat_media_id", "id": row["id"], "name": row["name"],
                      "media_id": row["media_id"], "mime": row["mime"], "size": row["size"]})
    return files


def mcp_accepts_name(tools, name):
    upload = next((t for t in tools if isinstance(t, dict) and t.get("name") == name), None)
    schema = upload.get("inputSchema") if upload else None
    return isinstance(schema, dict) and isinstance(schema.get("properties"), dict) and "name" in schema["properties"]


def mcp_defaults(explicit, servers, off, limit):
    defaults = [item["id"] for item in servers
                if item["user_id"] is None and item["dialog_default"] and item["id"] not in off
                and item["id"] not in explicit]
    return (explicit + defaults)[:limit]
