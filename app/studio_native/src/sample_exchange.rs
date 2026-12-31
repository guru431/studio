//! Запросы локальных сервисов образцов. Изображения отправляются только после
//! проверки обоих файлов. Каждую операцию сервер допускает к сети отдельно.
use crate::{
    audio_wire::{
        sample_face_request, sample_face_saved, sample_voice_payload, sample_voice_response,
    },
    file_api::face_job,
    gallery_requests::{sample_face_download, sample_face_plan, sample_voice_fields},
    sqlite::Obj,
    wave_audio::wave_clean,
};
use pyo3::exceptions::{PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Request<'py> = (String, Dict<'py>, bool);

#[pyfunction]
fn sample_voice_input<'py>(
    files: &Obj<'py>,
    options: &Dict<'py>,
    languages: &Obj<'py>,
    documents: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (sample, item) = sample_voice_fields(files, options, languages, documents)?;
    let wav = wave_clean(sample.cast()?, true)?;
    sample_voice_payload(&item, &wav)
}

#[pyfunction]
fn sample_voice_output<'py>(result: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    wave_clean(&sample_voice_response(result)?, false)
}

enum Stage {
    Start,
    Source,
    Target,
    Prompt,
    History,
    Image,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct FaceSample {
    ident: String,
    names: [String; 2],
    workflow: Py<PyAny>,
    source: Py<PyAny>,
    #[pyo3(get)]
    pub(super) target: Py<PyAny>,
    stage: Stage,
    key: String,
    remaining: u8,
}

#[pymethods]
impl FaceSample {
    #[new]
    fn new(
        files: &Obj<'_>,
        options: &Obj<'_>,
        new_id: &Obj<'_>,
        graph: &Obj<'_>,
        normalize: &Obj<'_>,
    ) -> PyResult<Self> {
        if files.len()? != 2 || files.get_item(0)?.len()? != 2 || files.get_item(1)?.len()? != 2 {
            return Err(PyValueError::new_err("files"));
        }
        let (ident, source, target, workflow) = sample_face_plan(new_id, options, graph)?;
        let picture = |index: usize| normalize.call1((files.get_item(index)?.get_item(1)?,));
        Ok(Self {
            ident,
            names: [source, target],
            workflow: workflow.unbind(),
            source: picture(0)?.unbind(),
            target: picture(1)?.unbind(),
            stage: Stage::Start,
            key: String::new(),
            remaining: 90,
        })
    }

    pub(super) fn step<'py>(&mut self, answer: &Obj<'py>) -> PyResult<Option<Request<'py>>> {
        let py = answer.py();
        let upload = |index: usize| {
            let image = if index == 0 {
                &self.source
            } else {
                &self.target
            };
            sample_face_request(&PyString::new(py, &self.names[index]), image.bind(py))
        };
        let verify = |index: usize| {
            if !sample_face_saved(answer.cast()?, &PyString::new(py, &self.names[index]))? {
                return Err(PyValueError::new_err("upload"));
            }
            Ok(())
        };
        let mut pause = false;
        match self.stage {
            Stage::Start => {
                self.stage = Stage::Source;
                return Ok(Some(("/upload/image".into(), upload(0)?, false)));
            }
            Stage::Source => {
                verify(0)?;
                self.stage = Stage::Target;
                return Ok(Some(("/upload/image".into(), upload(1)?, false)));
            }
            Stage::Target => {
                verify(1)?;
                self.stage = Stage::Prompt;
                let body = obj!(py, "prompt"=>&self.workflow);
                return Ok(Some((
                    "/prompt".into(),
                    obj!(py, "method"=>"POST", "json"=>body),
                    false,
                )));
            }
            Stage::Prompt => {
                self.key = face_job(answer)?;
                self.stage = Stage::History;
            }
            Stage::History => {
                if let Some(params) =
                    sample_face_download(answer, &PyString::new(py, &self.key), &self.ident)?
                {
                    self.stage = Stage::Image;
                    return Ok(Some((
                        "/view".into(),
                        obj!(py, "params"=>params, "raw"=>true, "limit"=>16 << 20),
                        false,
                    )));
                }
                pause = true;
            }
            Stage::Image => return Ok(None),
        }
        if self.remaining == 0 {
            return Err(PyTimeoutError::new_err(()));
        }
        self.remaining -= 1;
        Ok(Some((
            format!("/history/{}", self.key),
            PyDict::new(py),
            pause,
        )))
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<FaceSample>()?;
    m.add_function(wrap_pyfunction!(sample_voice_input, m)?)?;
    m.add_function(wrap_pyfunction!(sample_voice_output, m)?)?;
    Ok(())
}
