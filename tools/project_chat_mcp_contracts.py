"""Provider-level contract probes for independently registered MCP endpoints."""


def discovery(adapter, link, cell, directory, record):
    checks = {"negotiated-version": bool(adapter.protocol_version)}
    for capability, method, field, key in (
        ("resources", "resources/list", "resources", "uri"),
        ("prompts", "prompts/list", "prompts", "name"),
    ):
        if capability not in adapter.capabilities:
            continue
        cursor = None
        cursors, identifiers = set(), set()
        valid = True
        while True:
            page = adapter.rpc(method, {"cursor": cursor} if cursor else {})
            items = page.get(field)
            if not isinstance(items, list):
                valid = False
                break
            for item in items:
                value = item.get(key) if isinstance(item, dict) else None
                if not isinstance(value, str) or not value or value in identifiers:
                    valid = False
                    break
                identifiers.add(value)
            cursor = page.get("nextCursor")
            if not valid or not cursor:
                break
            if cursor in cursors:
                valid = False
                break
            cursors.add(cursor)
        checks[method] = valid
        record("listed", operation=method, count=len(identifiers))
    for name, tool in adapter.tools.items():
        schema = tool.get("inputSchema")
        checks["input-schema/" + name] = isinstance(schema, dict) and schema.get("type") == "object"
    return checks


def model_catalog(adapter, link, cell, directory, record):
    if "models_list" not in adapter.tools:
        return {"offers-models_list": False}
    entries = adapter.models()
    ids = [row.get("id") for row in entries if isinstance(row, dict)] if isinstance(entries, list) else []
    valid = bool(ids) and all(isinstance(item, str) and item for item in ids)
    record("listed", operation="models_list", count=len(ids))
    return {
        "model-ids": valid and len(ids) == len(entries),
        "unique-model-ids": valid and len(ids) == len(set(ids)),
    }


def service_catalog(adapter, link, cell, directory, record):
    if "services_list" not in adapter.tools:
        return {"offers-services_list": False}
    value = adapter.call("services_list", {})
    services = value.get("services") if isinstance(value, dict) else None
    valid = isinstance(services, (list, dict))
    record("listed", operation="services_list", count=len(services) if valid else 0)
    return {"service-catalog": valid}


CASES = {"mcp-discovery": discovery, "model-catalog": model_catalog, "service-catalog": service_catalog}
