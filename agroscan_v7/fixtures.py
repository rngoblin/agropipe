"""Synthetic test case and provider answers. NOT expert labels or real photos."""

import base64
from io import BytesIO
import json
from PIL import Image, ImageDraw
import httpx
from .store import canonical


def synthetic_case(crop="sunflower"):
    photos = []
    for index in range(1, 5):
        image = Image.new("RGB", (640, 480), (205 + index * 5, 215, 190))
        draw = ImageDraw.Draw(image)
        draw.ellipse((100, 50, 500, 430), fill=(45, 90 + index * 10, 30))
        draw.ellipse(
            (180 + index * 15, 150, 250 + index * 15, 230), fill=(160, 115, 40)
        )
        output = BytesIO()
        image.save(output, format="PNG")
        photos.append(
            {
                "id": f"photo-{index}",
                "media_type": "image/png",
                "base64": base64.b64encode(output.getvalue()).decode(),
            }
        )
    return {
        "crop": crop,
        "text": "Синтетический пример: пятна на листьях, причина неизвестна.",
        "photos": photos,
        "context": {"growth_stage": "UNKNOWN", "management_history": "UNKNOWN"},
    }


def observation_fixture(crop="sunflower"):
    return {
        "schema": "agro.v7.observations/v1",
        "crop": crop,
        "uncertainty": "Синтетические иллюстрации не подтверждают диагноз или культуру.",
        "observations": [
            {
                "id": "obs-1",
                "kind": "OBSERVED",
                "text": "На зелёном фоне видны бурые участки.",
                "source_refs": ["photo-1", "photo-2", "photo-3", "photo-4"],
            }
        ],
        "missing_evidence": ["Реальные фотографии растений", "История обработок"],
    }


def reasoning_fixture():
    return {
        "schema": "agro.v7.reasoning/v2",
        "hypotheses": [
            {
                "id": "hyp-1",
                "label": "Возможное повреждение ткани; причина не установлена.",
                "kind": "HYPOTHESIS",
                "supporting_refs": ["obs-1"],
                "contradicting_refs": [],
                "confidence": "low",
            }
        ],
        "actions": [
            {"code": "capture_whole_plant", "observation_refs": ["obs-1"]},
            {"code": "ask_management_history", "observation_refs": []},
        ],
        "uncertainty": "По синтетическим изображениям агрономический диагноз невозможен.",
        "missing_information": ["Реальные фотографии и полевой осмотр"],
    }


def envelope(
    data, ident="chatcmpl-offline-fixture", *, input_tokens=1000, output_tokens=200
):
    return {
        "id": ident,
        "model": "qwen4-max",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": canonical(data)},
            }
        ],
        "usage": {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    }


def transport():
    def respond(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][1]["content"][0]["text"])
        stage = (
            "observations"
            if "observation stage" in body["messages"][0]["content"]
            else "reasoning"
        )
        return httpx.Response(
            200,
            json=envelope(
                observation_fixture(context["crop_context"])
                if stage == "observations"
                else reasoning_fixture(),
                ident="chatcmpl-offline-" + stage,
            ),
        )

    return httpx.MockTransport(respond)
