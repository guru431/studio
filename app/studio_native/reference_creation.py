"""Параметры серии изображений, кадра ролика и графа обработки."""
import re


def series_seeds(seed, count, vary, random):
    """seed, seed+1, … (по модулю 2³²) серии по seed; пусто — случайные разные. Серия по силе — один seed."""
    if vary != "seed":
        one = seed if seed is not None else random(2**32)
        return [one] * count
    if seed is not None:
        return [(seed + i) % 2**32 for i in range(count)]
    out: list[int] = []
    while len(out) < count:
        if (s := random(2**32)) not in out:
            out.append(s)
    return out


def motion_prompt(prompt, width, height, light, seconds, render):
    mood = "low-key" if light < 80 else "bright" if light > 175 else "balanced"
    framing = "wide" if width > height else "vertical" if height > width else "square"
    extra = render("video_prompt", framing=framing, light=mood, seconds=seconds)
    if extra is None:
        extra = (f"Keep the reference composition in a {framing} frame with consistent {mood} lighting. "
                 f"Use continuous motion over {seconds} seconds, stable perspective and natural acceleration.")
    prompt = (prompt.strip() + "\n" + extra).strip()
    if len(prompt) > 4000:
        raise ValueError("Сократите описание движения перед дополнением")
    return prompt


def face_graph(source, target, opts, prefix, restoration):
    restore = opts.get("restore", "none")
    face = opts.get("face_index", 0)
    indices = re.sub(r"\s+", "", opts.get("target_indices") or "0")
    if (restore not in restoration or type(face) is not int or not 0 <= face <= 20 or
            not re.fullmatch(r"[0-9]{1,2}(,[0-9]{1,2}){0,9}", indices)):
        raise ValueError("Проверьте номера лиц и способ восстановления")
    swap = {"input_image": ["1", 0], "source_image": ["2", 0], "enabled": True,
            "source_faces_index": str(face), "input_faces_index": indices, "detect_gender_input": "no",
            "detect_gender_source": "no", "facedetection": "retinaface_resnet50", "swap_model": "inswapper_128.onnx",
            "face_restore_model": restoration[restore], "codeformer_weight": 0.5,
            "face_restore_visibility": 1.0, "console_log_level": 0}
    return {"1": {"class_type": "LoadImage", "inputs": {"image": target}},
            "2": {"class_type": "LoadImage", "inputs": {"image": source}},
            "3": {"class_type": "ReActorFaceSwap", "inputs": swap},
            "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": prefix}}}
