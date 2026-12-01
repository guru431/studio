"""CPU speech service for the two standard Russian voices in Studio."""

from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
import re
from threading import Lock
from typing import Literal
import wave

from fastapi import FastAPI, HTTPException, Request, Response
from num2words import num2words
from pydantic import BaseModel, Field
from razdel import sentenize

MODEL = "silero-tts-ru"
SAMPLE_RATE = 24_000
MODEL_PATH = Path(__file__).with_name("model.pt")
INFERENCE = Lock()
NUMBERS = re.compile(r"[0-9]+")


def spoken_number(match: re.Match[str]) -> str:
    digits = match[0]
    if len(digits) > 18 or (digits.startswith("0") and len(digits) > 1):
        return " ".join(num2words(int(digit), lang="ru") for digit in digits)
    return num2words(int(digits), lang="ru")


@asynccontextmanager
async def lifespan(app: FastAPI):
    import torch

    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    app.state.model = torch.package.PackageImporter(str(MODEL_PATH)).load_pickle("tts_models", "model")
    app.state.model.to("cpu")
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class SpeechIn(BaseModel):
    model: Literal["silero-tts-ru"]
    input: str = Field(min_length=1, max_length=1000)
    voice: Literal["aidar", "kseniya"]
    response_format: Literal["wav"] = "wav"


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model"}]}


@app.post("/v1/audio/speech")
def speech(body: SpeechIn, request: Request):
    text = body.input.strip()
    if not text:
        raise HTTPException(400, "Введите текст для озвучки")
    with BytesIO() as data:
        with INFERENCE, wave.open(data, "wb") as wav:
            wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            # Silero can choose one reading for two occurrences of a homograph.
            # Give each sentence its own context before joining the audio.
            for sentence in sentenize(text):
                # The Silero encoder strips digits from plain input.
                spoken = NUMBERS.sub(spoken_number, sentence.text)
                if len(spoken) > 1200:
                    raise HTTPException(400, "Разделите длинное предложение для озвучки Silero")
                try:
                    audio = request.app.state.model.apply_tts(text=spoken, speaker=body.voice,
                                                              sample_rate=SAMPLE_RATE, put_accent=True,
                                                              put_stress_homo=True, put_yo=True, put_yo_homo=True)
                except Exception:
                    # Model errors may contain the input text.
                    raise HTTPException(400, "Silero не удалось озвучить это предложение") from None
                pcm = (audio.clamp(-1, 1) * 32767).short().numpy().astype("<i2", copy=False).tobytes()
                wav.writeframesraw(pcm)
        return Response(data.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})
