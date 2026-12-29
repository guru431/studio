"""Обработка заданий галереи и проверка прав на исходные кадры."""
from .reference_gallery import mcp_video_view
from .reference_gallery_dispatch import gallery_chain_live
from .reference_gallery_state import video_mcp_chain
from .reference_gallery_tasks import video_arguments
from .reference_history_sources import chain_source_image, chain_visible_server
from .reference_media_gateway import video_identifier
from .reference_media_inspection import video_prepare_frame
from .reference_photo import photo_series
from .reference_photo_delivery import photo_busy, photo_model, photo_released, video_sequence


class GallerySources:
    def __init__(self, db, uid, of_image):
        self.db, self.uid, self.of_image = db, uid, of_image

    def local(self, mid):
        row = chain_source_image(self.db, self.uid, mid)
        return self.of_image(self.uid, row) if row is not None else None

    def remote(self, mid):
        import images
        row = images._mcp_photo_row(self.uid, mid)
        if row and chain_visible_server(self.db, row["server_id"]):
            return images._mcp_photo_out(row)

    def live(self, kind, ident):
        if kind == "mcp":
            import images
            return images._mcp_photo_row(self.uid, ident) is not None
        return gallery_chain_live(self.db, kind, ident, self.uid)


def photo_guard(uid, check, prune, active, error):
    check(uid)
    prune()
    current = active(uid)
    if current is not None:
        raise error(409, photo_busy(current))


def photo_series_request(uid, body, inputs, services, upscale, error, refuse):
    resolve, policy, options = services
    image, mask = inputs
    conn, model = resolve(uid, "photo", body.connection_id, body.model)
    policy.require_media(uid, policy.api_model_trusted(conn), body.source_media_id, body.mask_media_id)
    option = options(conn, "photo", model)
    if failure := photo_model(conn.kind, option, mask is not None, upscale):
        raise error(422, failure)
    try:
        series = photo_series(body.series, body.strength, image is not None, conn.kind, option)
    except ValueError as exc:
        raise refuse(str(exc)) from None
    return conn, model, option, series


def photo_series_input(body, image, count, vary, seeds, image_size, sizes):
    values = seeds(body.seed, count, vary)
    size = "{}x{}".format(*image_size(image)) if body.size == "original" else sizes[body.size]
    return values, values[0], size, body.source_media_id, body.mask_media_id


def photo_live_files(uid, saved, ids, idle, media, error):
    if saved:
        idle(uid)
    if any(mid is not None and not media.alive(uid, mid) for mid in ids):
        raise error(404, media.GONE)


def photo_upscale_job(uid, engine, source, scale, ids, chain, insert):
    conn, model = engine
    source_id, image, size = source
    job, new_id, now = ids
    item = job(id=new_id().hex, user_id=uid, conn=conn, model=model, prompt="", size=size, seed=0,
               started=now(), kind="edit", image=image, source_media_id=source_id, upscale_scale=scale)
    insert(item, chain(uid, source_id), None, item.options.get("label"), False)
    return item


def photo_text_job(uid, engine, prompt, picture, jobs, ids):
    conn, model = engine
    job, new_id, now = ids
    fields = dict(id=new_id().hex, user_id=uid, conn=conn, model=model, prompt=prompt, size="", seed=0, started=now())
    if picture is not None:
        image, upload, fields_in = picture
        fields.update(kind="description", image=image, detail="жду карту или описываю фото",
                      source_media_id=fields_in.get("source_media_id") if upload is None else None)
    else:
        fields.update(kind="translation", detail="жду карту или перевожу")
    item = job(**fields)
    jobs[item.id] = item
    return item


def photo_release_result(reply, conn, upstream):
    message = None
    if reply.status_code == 409:
        message = upstream.message(reply)
    elif reply.status_code != 200:
        message = upstream.gateway_error(reply, conn)
    return photo_released(reply.status_code, message)


def video_remote_view(row, with_chain, active, now, chains):
    uid = row["user_id"]
    source = chains.of_source(uid, row["source_media_id"])
    out = mcp_video_view(row, len(source) + 1, now(), active, with_chain)
    if with_chain:
        video_mcp_chain(out, chains.annotate(uid, source))
    return out


def video_connection(row, gate, get, error):
    try:
        return get(row["user_id"], row["connection_id"], gate=gate)
    except error:
        return None


def video_gateway_list(reply, decode):
    data = decode(reply).get("data") if reply.is_success else None
    return data if isinstance(data, list) else None


def video_input_frame(data, body, render, error):
    from io import BytesIO
    from PIL import Image, ImageFilter, ImageOps

    with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as img:
        source = img.convert("RGB")
    return video_prepare_frame(data, source, body, ImageOps, ImageFilter.GaussianBlur, render, error)


def video_model_request(uid, body, resolve, options, profile, error):
    conn, body.model = resolve(uid, "video", body.connection_id, body.model)
    if body.sequence_seconds:
        try:
            video_sequence(body, options(conn, "video", body.model))
        except ValueError as exc:
            raise error(str(exc)) from None
    profile(conn, body)
    return conn


def video_edit_frame(uid, source, body, protected, error):
    orient = body.orientation != "source"
    if source and orient and protected(uid, source):
        raise error("Нельзя менять ориентацию защищённого источника")
    return orient or body.refine_motion


def video_submit_reply(reply, conn, decode, refusal, error):
    answer = decode(reply)
    if not reply.is_success:
        return answer, refusal(reply, conn), reply.status_code in (502, 504)
    if not video_identifier(answer.get("id")):
        return answer, error(502, {"code": "gateway", "message": "шлюз вернул ролик без id"}), False
    return answer, None, False


def video_repeat_request(row, repeat, sections, output, error):
    source = sections.FileIn(media_id=row["source_media_id"]) if row["source_media_id"] else repeat.source
    if row["status"] in sections.GALLERY_ACTIVE or source is None:
        raise error(409, {"code": "source", "message": "Для повтора выберите исходное фото"})
    seconds = None if row["video"] else output(row, with_chain=False)["seconds"]
    return sections.RunIn(tool=row["tool"], arguments=video_arguments(row, seconds), record=True,
                          files={"artifact_id": source})


def video_followup(uid, row, conn, combined, active, services, policy):
    get, check, resolve, form = services
    live = get(uid, row["id"])
    if live["state"] not in active or live["media_id"] != combined:
        return None
    check(uid)
    current = resolve(uid, row["connection_id"], row["model"])
    if current.base_url != conn.base_url:
        raise ValueError()
    policy.require_media(uid, policy.api_model_trusted(current), row["source_media_id"])
    return current, form(live, current)


def video_start_tasks(groups, watching, schedule, poll):
    started = []
    for conn_id, group in groups:
        task = watching[conn_id] = schedule(poll(group))
        task.add_done_callback(lambda t, key=conn_id: watching.pop(key) if watching.get(key) is t else None)
        started.append(task)
    return started
