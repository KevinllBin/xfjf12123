#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import base64
import binascii
import os
from io import BytesIO
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image

from question_search import search_question


# Fill these with your own Baidu OCR credentials.
BAIDU_API_KEY = os.getenv("BAIDU_OCR_API_KEY")
BAIDU_SECRET_KEY = os.getenv("BAIDU_OCR_SECRET_KEY")

BAIDU_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
BAIDU_GENERAL_OCR_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/general_basic"
BAIDU_IMAGE_MAX_BYTES = 4 * 1024 * 1024
MIN_JPEG_QUALITY = 30


app = FastAPI(title="Question OCR Search API", version="1.0.0")

cors_origins = os.getenv("CORS_ALLOW_ORIGINS", "*").strip()
allow_origins = ["*"] if cors_origins == "*" else [x.strip() for x in cors_origins.split(",") if x.strip()]
allow_credentials = allow_origins != ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _strip_data_url_prefix(image_base64: str) -> str:
    if "," in image_base64 and image_base64.lower().startswith("data:image"):
        return image_base64.split(",", 1)[1].strip()
    return image_base64.strip()


def _ensure_valid_base64(image_base64: str) -> str:
    cleaned = _strip_data_url_prefix(image_base64)
    try:
        decoded = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid Base64 image payload.") from exc

    if len(decoded) > BAIDU_IMAGE_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Image is too large. Baidu OCR supports images up to 4MB.")

    return cleaned


def _compress_image_to_limit(image_bytes: bytes, max_bytes: int = BAIDU_IMAGE_MAX_BYTES) -> bytes:
    """
    将图片压缩到指定大小以内。

    压缩策略：
    1. 优先转为 JPEG，并逐步降低 quality
    2. 如果仍然过大，再逐步缩小分辨率

    这样对 OCR 场景比较合适，通常能在控制体积的同时保留足够文字清晰度。
    """
    if len(image_bytes) <= max_bytes:
        return image_bytes

    try:
        image = Image.open(BytesIO(image_bytes))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Unsupported or corrupted image file.") from exc

    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")

    working_image = image
    quality_steps = [85, 75, 65, 55, 45, 35, MIN_JPEG_QUALITY]

    for _ in range(6):
        for quality in quality_steps:
            output = BytesIO()
            working_image.save(output, format="JPEG", quality=quality, optimize=True)
            compressed = output.getvalue()
            if len(compressed) <= max_bytes:
                return compressed

        new_width = max(int(working_image.width * 0.85), 200)
        new_height = max(int(working_image.height * 0.85), 200)

        if new_width == working_image.width and new_height == working_image.height:
            break

        working_image = working_image.resize((new_width, new_height), Image.Resampling.LANCZOS)

    raise HTTPException(
        status_code=400,
        detail="Image is too large and could not be compressed below 4MB automatically.",
    )


async def _get_baidu_access_token(client: httpx.AsyncClient) -> str:
    if BAIDU_API_KEY.startswith("YOUR_") or BAIDU_SECRET_KEY.startswith("YOUR_"):
        raise HTTPException(
            status_code=500,
            detail="Baidu OCR credentials are not configured. Set BAIDU_OCR_API_KEY and BAIDU_OCR_SECRET_KEY.",
        )

    try:
        response = await client.post(
            BAIDU_TOKEN_URL,
            params={
                "grant_type": "client_credentials",
                "client_id": BAIDU_API_KEY,
                "client_secret": BAIDU_SECRET_KEY,
            },
            timeout=15.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to get Baidu access token: {exc}") from exc

    payload = response.json()
    token = payload.get("access_token")
    if not token:
        raise HTTPException(status_code=502, detail=f"Baidu token response missing access_token: {payload}")
    return str(token)


async def _run_baidu_ocr(image_base64: str) -> str:
    async with httpx.AsyncClient() as client:
        access_token = await _get_baidu_access_token(client)

        try:
            response = await client.post(
                BAIDU_GENERAL_OCR_URL,
                params={"access_token": access_token},
                data={
                    "image": image_base64,
                    "language_type": "CHN_ENG",
                    "detect_direction": "true",
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Baidu OCR request failed: {exc}") from exc

    data: dict[str, Any] = response.json()

    if "error_code" in data:
        raise HTTPException(
            status_code=502,
            detail=f"Baidu OCR error {data.get('error_code')}: {data.get('error_msg')}",
        )

    words_result = data.get("words_result", [])
    lines = [item.get("words", "").strip() for item in words_result if isinstance(item, dict)]
    lines = [line for line in lines if line]

    if not lines:
        raise HTTPException(status_code=422, detail="OCR succeeded but no text was recognized.")

    return "\n".join(lines)


@app.get("/")
async def root() -> dict[str, str]:
    return {"message": "Question OCR Search API is running."}


@app.post("/upload")
async def upload(
    file: UploadFile | None = File(default=None),
    image_base64: str | None = Form(default=None),
) -> dict[str, Any]:
    if file is None and not image_base64:
        raise HTTPException(status_code=400, detail="Provide either a file field or image_base64 field.")

    if file is not None:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(content) > BAIDU_IMAGE_MAX_BYTES:
            content = _compress_image_to_limit(content)
        encoded = base64.b64encode(content).decode("utf-8")
    else:
        encoded = _ensure_valid_base64(image_base64 or "")
        decoded = base64.b64decode(encoded)
        if len(decoded) > BAIDU_IMAGE_MAX_BYTES:
            decoded = _compress_image_to_limit(decoded)
            encoded = base64.b64encode(decoded).decode("utf-8")

    ocr_text = await _run_baidu_ocr(encoded)

    # Existing helper returns top 3 by default.
    results = search_question(ocr_text)

    return {
        "ocr_text": ocr_text,
        "count": len(results),
        "results": results[:3],
    }


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=os.getenv("RELOAD", "false").lower() == "true",
    )
