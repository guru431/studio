"""Параметры запроса фото и жизненный цикл задач галереи."""
import base64

from .reference_photo import photo_slots, photo_description
from .reference_gallery_tasks import photo_support


def picture_decode(format_, width, height, max_pixels, fit, normal_pixels):
    if format_ not in ("PNG", "JPEG", "WEBP", "BMP") or width * height > max_pixels:
        return None
    return fit and format_ == "JPEG" and width * height > normal_pixels


def photo_active(jobs, uid, terminal):
    return next((j for j in jobs if j.user_id == uid and j.state not in terminal), None)


def photo_busy(job):
    message = ("предыдущее задание отменяется — дождитесь освобождения карты"
               if job.state == "cancelling" else "предыдущее задание ещё выполняется")
    return {"code": "busy", "message": message, "id": job.id, "kind": job.kind}


def photo_validation(body, uploaded, limit):
    if body.series is not None and body.series.count > limit:
        return "В серии больше вариантов, чем разрешено на сервере"
    if body.series is not None and (uploaded or body.mask_media_id is not None):
        return "серия — без кисти: правка по маске — только одиночная"


def photo_model(kind, option, mask, upscale):
    if mask and not photo_support(kind, option, "mask"):
        return {"code": "brush", "message": "выбранная модель не поддерживает правку кистью"}
    if option.get("format") in ("description", *upscale):
        return {"code": "model", "message": "выбранная модель не предназначена для генерации фото"}


def photo_release(models):
    targets = [(name, slot, False) for slot, name in photo_slots(models).items()]
    targets.extend((name, "", True) for name, option in models.items() if option.get("format") == "description")
    labels = {name: models[name].get("label") or name for name, _, _ in targets}
    return targets, labels


def photo_released(status, message):
    if status == 200:
        return {"state": "released", "message": "освобождена"}
    if status == 409:
        return {"state": "busy", "message": message or "занята генерацией"}
    return {"state": "error", "message": message}


def photo_transport(payload, image, scale, mode):
    if scale is not None:
        if mode is None:
            raise ValueError("для модели не настроен режим улучшения фото")
        return "/images/upscales", {"data": {"mode": mode, "scale": str(scale)},
                                    "files": {"image": ("input", image, "application/octet-stream")}}
    if image is not None:
        return "/images/edits", {"data": payload, "files": {"image": ("input.png", image, "image/png")}}
    return "/images/generations", {"json": payload}


def photo_text_request(job, description, translation, tokens):
    image = None if job.kind == "translation" else base64.b64encode(job.image)
    return photo_description(job.gateway_model, job.prompt, image, description, translation, tokens)


def photo_begin(job, index, now, resumed, working):
    if job.state == "queued":
        job.state, job.started = "working", now
        job.detail = resumed if job.resumed else working
        return "start"
    if not index and job.state in ("working", "cancelling"):
        return "continue"
    return "skip"


def photo_stopped(job, kinds, interrupted, restarting):
    job.description = None
    if job.kind in kinds:
        job.state, job.detail = "cancelled", "отменено остановкой студии"
    else:
        job.state, job.detail = "error", interrupted if job.resumed or job.state == "cancelling" else restarting


def photo_settle(job, state, detail, seed):
    job.detail = detail
    if seed is not None:
        job.seed = seed
    job.state = state


def photo_finished(job, now):
    job.image = job.mask = None
    job.prompt = ""
    job.finished_at = now


def video_sequence(body, option):
    if body.sequence_seconds:
        body.seconds = 5
        fixed = option.get("fixed_seconds")
        if fixed and (fixed != 5 or body.sequence_seconds % 5):
            raise ValueError("Модель не поддерживает выбранную длину серии")


def video_refusal(code, message):
    if code == 429:
        message = "очередь роликов полна — дождитесь готовых: " + (message or "код 429")
    return code if code in (400, 409, 429, 503, 504) else 502, {"code": "gateway", "message": message}
