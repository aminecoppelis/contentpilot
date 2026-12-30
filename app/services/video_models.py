"""OpenRouter models usable by the text-to-video editor."""
import asyncio
import time

import httpx

from app.config import get_settings

DEFAULT = "x-ai/grok-imagine-video"
_cache = {}
_expires = 0
_lock = asyncio.Lock()


def parse_catalog(data):
    models = {}
    for row in data["data"]:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        if set(row.get("required_input_modalities") or []) - {"text"}:
            continue
        if row.get("supported_tasks") and "generate" not in row["supported_tasks"]:
            continue
        durations = sorted({n for n in row.get("supported_durations") or [] if type(n) is int and n > 0})
        if not durations:
            continue
        key = row["id"]
        models[key] = dict(id=key, name=row.get("name") or key, durations=durations,
                           pricing=row.get("pricing_skus") or {},
                           aspects=row.get("supported_aspect_ratios") or [],
                           resolutions=row.get("supported_resolutions") or [],
                           qualities=row.get("supported_qualities") or [],
                           first_frame="first_frame" in (row.get("supported_frame_images") or []),
                           audio=row.get("generate_audio") is True)
    if not models:
        raise ValueError("Aucun modèle vidéo compatible.")
    return models


async def get_video_models():
    global _cache, _expires
    async with _lock:
        if time.monotonic() >= _expires:
            try:
                async with httpx.AsyncClient(base_url=get_settings().openrouter_base_url, timeout=8) as client:
                    response = await client.get("/videos/models")
                    response.raise_for_status()
                    _cache = parse_catalog(response.json())
                _expires = time.monotonic() + 900
            except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                if not _cache or time.monotonic() > _expires + 3600:
                    raise RuntimeError("Catalogue vidéo OpenRouter indisponible. Réessayez dans un instant.") from exc
        return _cache


def settings_for(models, data):
    key = data.get("video_model") or DEFAULT
    model = models.get(str(key))
    if not model:
        raise ValueError("Modèle vidéo indisponible. Rouvrez la liste des modèles.")
    options = {"model": key}
    for field, values, preferred in (
        ("duration", model["durations"], 6),
        ("aspect_ratio", model["aspects"], "9:16"),
        ("resolution", model["resolutions"], "720p" if data.get("quality") == "haute" else "480p"),
        ("video_quality", model["qualities"], "low"),
    ):
        value = data.get(field)
        if value in ("", None):
            if not values:
                continue
            value = preferred if preferred in values else values[0]
        if field == "duration" and str(value).isdigit():
            value = int(value)
        if value not in values:
            raise ValueError(f"{model['name']} — {field} incompatible. Choix possibles : {', '.join(map(str, values))}.")
        options["quality" if field == "video_quality" else field] = value
    if data.get("first_frame_url") and not model["first_frame"]:
        raise ValueError("Ce modèle ne prend pas en charge la première image.")
    if model["audio"] and "generate_audio" in data:
        options["generate_audio"] = data["generate_audio"] is True
    elif data.get("generate_audio"):
        raise ValueError("Ce modèle ne permet pas de générer le son.")
    return options
