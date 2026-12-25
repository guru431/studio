//! Параметры серий, описание движения и граф обработки двух изображений.
use crate::{
    schema::at,
    text::{space, trim},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};
use regex::Regex;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn series_seeds(
    seed: Option<u32>,
    count: usize,
    vary: &str,
    random: &Value<'_>,
) -> PyResult<Vec<u32>> {
    let draw = || random.call1((1u64 << 32,))?.extract::<u32>();
    if vary != "seed" {
        let one = match seed {
            Some(value) => value,
            None => draw()?,
        };
        return Ok(vec![one; count]);
    }
    if let Some(first) = seed {
        return Ok((0..count).map(|i| first.wrapping_add(i as u32)).collect());
    }
    let mut seeds = Vec::new();
    while seeds.len() < count {
        let value = draw()?;
        if !seeds.contains(&value) {
            seeds.push(value);
        }
    }
    Ok(seeds)
}

#[pyfunction]
pub fn motion_prompt(
    prompt: &str,
    width: u32,
    height: u32,
    light: u8,
    seconds: u32,
    render: &Value<'_>,
) -> PyResult<String> {
    let mood = if light < 80 {
        "low-key"
    } else if light > 175 {
        "bright"
    } else {
        "balanced"
    };
    let framing = match width.cmp(&height) {
        std::cmp::Ordering::Greater => "wide",
        std::cmp::Ordering::Less => "vertical",
        _ => "square",
    };
    let kw = obj!(render.py(), "framing" => framing, "light" => mood, "seconds" => seconds);
    let extra=render.call(("video_prompt",),Some(&kw))?.extract::<Option<String>>()?.unwrap_or_else(||
        format!("Keep the reference composition in a {framing} frame with consistent {mood} lighting. Use continuous motion over {seconds} seconds, stable perspective and natural acceleration."));
    let out = format!("{}\n{extra}", trim(prompt));
    let out = trim(&out);
    if out.chars().count() > 4000 {
        return Err(PyValueError::new_err(
            "Сократите описание движения перед дополнением",
        ));
    }
    Ok(out.into())
}

#[pyfunction]
pub fn face_graph<'py>(
    source: &Value<'py>,
    target: &Value<'py>,
    opts: &Value<'py>,
    prefix: &str,
    restoration: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    static INDICES: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[0-9]{1,2}(,[0-9]{1,2}){0,9}$").unwrap());
    let py = source.py();
    let bad = || PyValueError::new_err("Проверьте номера лиц и способ восстановления");
    let restore = match at(opts, &["restore"]) {
        Some(v) => v.extract::<String>().map_err(|_| bad())?,
        None => "none".into(),
    };
    let model = restoration.get_item(restore)?.ok_or_else(bad)?;
    let face = match at(opts, &["face_index"]) {
        Some(v) => v
            .is_exact_instance_of::<PyInt>()
            .then(|| v.extract::<u8>().ok())
            .flatten()
            .filter(|n| *n <= 20)
            .ok_or_else(bad)?,
        None => 0,
    };
    let indices = match at(opts, &["target_indices"]).filter(|v| v.is_truthy().unwrap_or(false)) {
        Some(v) => v.extract::<&str>().map_err(|_| bad())?.replace(space, ""),
        None => "0".into(),
    };
    if !INDICES.is_match(&indices) {
        return Err(bad());
    }
    let edge = |node: &str| -> PyResult<_> {
        let list = PyList::empty(py);
        list.append(node)?;
        list.append(0)?;
        Ok(list)
    };
    let swap = obj!(py, "input_image" => edge("1")?, "source_image" => edge("2")?, "enabled" => true,
        "source_faces_index" => face.to_string(),
        "input_faces_index" => indices, "detect_gender_input" => "no", "detect_gender_source" => "no",
        "facedetection" => "retinaface_resnet50",
        "swap_model" => "inswapper_128.onnx", "face_restore_model" => model,
        "codeformer_weight" => 0.5, "face_restore_visibility" => 1.0, "console_log_level" => 0);
    let node = |kind: &str, inputs: Dict<'py>| -> PyResult<_> {
        Ok(obj!(py, "class_type" => kind, "inputs" => inputs))
    };
    Ok(
        obj!(py, "1" => node("LoadImage", obj!(py, "image" => target))?,
            "2" => node("LoadImage", obj!(py, "image" => source))?,
        "3" => node("ReActorFaceSwap", swap)?, "4" => node("SaveImage", obj!(py,
            "images" => edge("3")?, "filename_prefix" => prefix))?),
    )
}
