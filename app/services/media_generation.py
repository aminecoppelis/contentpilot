"""
Génération d'images et de vidéos IA via OpenRouter.

- Image : POST /v1/images, avec références facultatives pour les modifications.
  Les modèles et leurs paramètres sont publiés dans GET /v1/images/models.

- Vidéo : "Préparer payload vidéo robuste" + "OpenRouter - Créer vidéo"
    - Modèle 'x-ai/grok-imagine-video' -> POST /v1/videos
      payload: {model, prompt, aspect_ratio, duration, resolution:'480p'|'720p',
                temperature:0.4, generate_audio?, frame_images?}
    - Réponse asynchrone : contient `polling_url` (à interroger périodiquement)
      puis `video_content_download_url` une fois prêt (voir §3 pour le polling).

Toutes les limites de prompt (GROK_IMAGE_PROMPT_MAX=6200 pour l'image,
GROK_VIDEO_PROMPT_MAX=3600 pour la vidéo) et la température fixe (0.4 pour
la vidéo) sont reprises telles quelles depuis le code source.
"""
from __future__ import annotations

import asyncio
import re

import httpx

from app.config import get_settings
from app.services.image_models import LEGACY_IDS, ImageModel, get_image_models, invalidate_catalog

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

VIDEO_MODEL_DEFAULT = "x-ai/grok-imagine-video"

GROK_IMAGE_PROMPT_MAX = 6200
GROK_VIDEO_PROMPT_MAX = 3600
GROK_VIDEO_TEMPERATURE = 0.4


def _headers() -> dict:
    settings = get_settings()
    return {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Title": "n8n-post-ideas-media",
    }


# ---------------------------------------------------------------------------
# Image
# ---------------------------------------------------------------------------

class ImageRequestError(ValueError):
    """Un nouvel essai avec les mêmes paramètres ne résoudra pas cette erreur."""


def _image_payload(model: ImageModel, prompt: str, aspect_ratio: str, quality: str, image_refs: list[str]) -> dict:
    if len(image_refs) > model.max_references:
        raise ImageRequestError(f"{model.name} ne prend pas en charge ces images de référence. Choisis un autre modèle.")
    if model.id.startswith("x-ai/"):
        prompt = prompt[:GROK_IMAGE_PROMPT_MAX]
    payload = {"model": model.id, "prompt": prompt}
    if model.supports_count:
        payload["n"] = 1
    ratio = model.aspect(aspect_ratio)
    if ratio:
        payload["aspect_ratio"] = ratio
    payload.update(model.high if quality == "haute" else model.standard)
    if image_refs:
        payload["input_references"] = [
            {"type": "image_url", "image_url": {"url": url}} for url in image_refs
        ]
    return payload


def _image_error(model: ImageModel, status: int) -> ValueError:
    # Ne pas exposer les données de la requête ou la réponse brute du fournisseur.
    if status == 404:
        invalidate_catalog()
    reason = {
        400: "Vérifie le format et les éventuelles images de référence.",
        401: "Vérifie la clé API OpenRouter.",
        402: "Vérifie les crédits disponibles sur OpenRouter.",
        403: "Vérifie les autorisations et les limites de la clé OpenRouter.",
        404: "Ce modèle est indisponible pour cette demande. Choisis un autre modèle.",
        429: "Trop de demandes. Réessaie dans quelques instants.",
    }.get(status, "La génération de l’image a échoué.")
    message = f"OpenRouter · {model.name} (HTTP {status}). {reason}"
    if 400 <= status < 500 and status not in (408, 429):
        return ImageRequestError(message)
    return ValueError(message)


async def generate_image(
    *, prompt: str, model: str = "", aspect_ratio: str = "4:5",
    quality: str = "standard", image_refs: list[str] | None = None,
) -> dict:
    settings = get_settings()
    if not settings.openrouter_api_key:
        raise ImageRequestError("OPENROUTER_API_KEY manquante")
    models = await get_image_models()
    requested = str(model or "").strip()
    if requested:
        selected = models.get(requested) or models.get(LEGACY_IDS.get(requested, ""))
    else:
        selected = next((m for m in models.values() if m.max_references >= len(image_refs or [])), None)
    if selected is None:
        raise ImageRequestError("Modèle d’image indisponible. Rouvre la liste et choisis un autre modèle.")
    payload = _image_payload(selected, prompt, aspect_ratio, quality, image_refs or [])

    async with httpx.AsyncClient(base_url=settings.openrouter_base_url, timeout=180) as client:
        for attempt in range(2):
            try:
                resp = await client.post("/images", headers=_headers(), json=payload)
            except httpx.TransportError:
                if attempt:
                    raise
            else:
                if resp.is_success:
                    break
                error = _image_error(selected, resp.status_code)
                if attempt or isinstance(error, ImageRequestError):
                    raise error
            await asyncio.sleep(2.5)
    try:
        data = resp.json()
    except ValueError as exc:
        raise ValueError("Réponse OpenRouter image invalide.") from exc
    if not isinstance(data, dict):
        raise ValueError("Réponse OpenRouter image invalide.")
    if data.get("error"):
        error = data["error"]
        code = str(error.get("code")) if isinstance(error, dict) else ""
        if re.fullmatch(r"[45][0-9]{2}", code):
            raise _image_error(selected, int(code))
        raise ValueError(f"OpenRouter a refusé la génération avec {selected.name}.")
    data["image_model"] = selected.id
    data["aspect_ratio"] = payload.get("aspect_ratio", "auto")
    return data


async def generate_media_instructions(
    *, media_type: str, context: str, aspect_ratio: str, styles: list[str] | None = None,
    current_instructions: str = "", duration: int = 6,
) -> str:
    """Aide IA du modal V90 : génère uniquement l'instruction média, jamais le média lui-même."""
    settings = get_settings()
    if not settings.openrouter_api_key:
        raise ValueError("OPENROUTER_API_KEY manquante")
    kind = "vidéo" if str(media_type).lower() == "video" else "image"
    limit = 3300 if kind == "vidéo" else 1100
    style_text = ", ".join(str(v).strip() for v in (styles or []) if str(v).strip())
    if kind == "vidéo":
        system = (
            "Tu es un directeur créatif B2B. Rédige uniquement des instructions de génération vidéo en français, "
            "sans markdown ni préambule. Le scénario doit être concret, visuel, cohérent et directement exploitable "
            "par Grok Imagine Video. N'invente aucun chiffre ni preuve. Garde le sujet visible entièrement dans le cadre."
        )
        user = f"""Post et contexte :\n{context[:6000]}\n\nFormat : {aspect_ratio}. Durée : {duration} secondes. Style(s) : {style_text or 'à proposer'}.\nInstructions existantes à améliorer si présentes : {current_instructions[:2500]}\n\nProduis une instruction/scénario de moins de {limit} caractères. Les 0 à 2 premières secondes doivent avoir un hook visuel clair, puis montrer le problème, la solution en action et le résultat."""
    else:
        system = (
            "Tu es un directeur artistique B2B. Rédige uniquement une instruction de génération d'image en français, "
            "sans markdown ni préambule. Elle doit être concrète, cohérente, directement exploitable par un modèle image, "
            "sans inventer de chiffres ni de preuves et sans texte visible inutile."
        )
        user = f"""Post et contexte :\n{context[:6000]}\n\nFormat : {aspect_ratio}. Style(s) : {style_text or 'à proposer'}.\nInstructions existantes à améliorer si présentes : {current_instructions[:900]}\n\nProduis une instruction de moins de {limit} caractères. Prévoir une composition professionnelle, le sujet entièrement visible et des marges de sécurité."""
    payload = {
        "model": str(settings.openrouter_model or "openai/gpt-4.1-mini"),
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.35,
        "max_tokens": 1100 if kind == "vidéo" else 500,
    }
    async with httpx.AsyncClient(base_url=OPENROUTER_BASE, timeout=120) as client:
        resp = await client.post("/chat/completions", headers=_headers(), json=payload)
        resp.raise_for_status()
        data = resp.json()
    try:
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(str(v.get("text") or "") if isinstance(v, dict) else str(v) for v in content)
        text = str(content or "").strip().strip("`")
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Réponse IA d'aide média invalide.") from exc
    if not text:
        raise ValueError("L'IA n'a retourné aucune instruction média.")
    return text[:limit].strip()

# ---------------------------------------------------------------------------
# Vidéo (asynchrone : create -> poll -> download)
# ---------------------------------------------------------------------------



def _nested_dicts(value):
    """Parcourt les enveloppes JSON courantes renvoyées par OpenRouter."""
    if isinstance(value, dict):
        yield value
        for key in ("data", "result", "output", "video", "job"):
            child = value.get(key)
            if isinstance(child, dict):
                yield from _nested_dicts(child)


def normalize_video_polling_url(value: str) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        return "https://openrouter.ai" + url
    return url


def video_job_reference(payload: dict | None) -> dict:
    """Extrait id + polling_url comme le workflow V90.

    OpenRouter peut retourner uniquement ``id``. Dans ce cas le V90 construit
    ``/api/v1/videos/{id}`` et poursuit le polling au lieu de considérer la
    création comme invalide.
    """
    payload = payload if isinstance(payload, dict) else {}
    job_id = ""
    polling_url = ""
    for obj in _nested_dicts(payload):
        if not job_id:
            job_id = str(
                obj.get("job_id") or obj.get("id") or obj.get("jobId")
                or obj.get("generation_id") or ""
            ).strip()
        if not polling_url:
            polling_url = str(obj.get("polling_url") or obj.get("status_url") or "").strip()
    polling_url = normalize_video_polling_url(polling_url)
    if not job_id and polling_url:
        match = re.search(r"/videos/([^/?#]+)", polling_url)
        if match:
            job_id = match.group(1)
    if not polling_url and job_id:
        polling_url = f"https://openrouter.ai/api/v1/videos/{job_id}"
    return {"job_id": job_id, "polling_url": polling_url}


def video_content_url(job_id: str, index: int = 0) -> str:
    job_id = str(job_id or "").strip()
    if not job_id:
        return ""
    return f"https://openrouter.ai/api/v1/videos/{job_id}/content?index={int(index)}"


def video_status_info(payload: dict | None, *, fallback_job_id: str = "") -> dict:
    """Normalise le statut OpenRouter, y compris le cas ``completed`` sans URL.

    Le V90 télécharge alors explicitement ``/videos/{id}/content?index=0``.
    """
    payload = payload if isinstance(payload, dict) else {}
    reference = video_job_reference(payload)
    job_id = reference["job_id"] or str(fallback_job_id or "").strip()
    status = ""
    download_url = ""
    error = None
    for obj in _nested_dicts(payload):
        if not status:
            status = str(obj.get("status") or obj.get("state") or "").strip().lower()
        if not download_url:
            download_url = str(
                obj.get("video_content_download_url") or obj.get("download_url")
                or obj.get("content_url") or obj.get("video_url") or ""
            ).strip()
        if error is None and obj.get("error"):
            error = obj.get("error")
    completed = status in {"completed", "complete", "succeeded", "success", "done", "ready"}
    if completed and not download_url and job_id:
        download_url = video_content_url(job_id)
    return {
        "status": status or "running",
        "job_id": job_id,
        "polling_url": reference["polling_url"],
        "download_url": download_url,
        "completed": completed,
        "error": error,
    }

ALLOWED_VIDEO_DURATIONS = [4, 6, 8, 10, 12, 15]


def _closest_duration(value: int) -> int:
    return min(ALLOWED_VIDEO_DURATIONS, key=lambda d: abs(d - value))


async def create_video(
    *, prompt: str, aspect_ratio: str = "9:16", duration: int = 6,
    quality: str = "standard", model: str = VIDEO_MODEL_DEFAULT,
    generate_audio: bool = False, frame_image_url: str | None = None,
) -> dict:
    resolution = "720p" if quality == "haute" else "480p"
    payload = {
        "model": model,
        "prompt": prompt[:GROK_VIDEO_PROMPT_MAX],
        "aspect_ratio": aspect_ratio,
        "duration": _closest_duration(duration),
        "resolution": resolution,
        "temperature": GROK_VIDEO_TEMPERATURE,
    }
    if generate_audio:
        payload["generate_audio"] = True
    if frame_image_url and frame_image_url.startswith(("https://", "data:image/")):
        payload["frame_images"] = [{
            "type": "image_url", "image_url": {"url": frame_image_url}, "frame_type": "first_frame",
        }]

    async with httpx.AsyncClient(base_url=OPENROUTER_BASE, timeout=120) as client:
        resp = await client.post("/videos", headers=_headers(), json=payload)
        resp.raise_for_status()
        return resp.json()  # contient normalement `polling_url`


async def poll_video_status(polling_url: str) -> dict:
    polling_url = normalize_video_polling_url(polling_url)
    if not polling_url:
        raise ValueError("URL de suivi vidéo OpenRouter manquante.")
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.get(polling_url, headers=_headers())
        resp.raise_for_status()
        return resp.json()


async def download_video(download_url: str) -> bytes:
    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.get(download_url, headers={
            **_headers(), "Accept": "video/mp4, application/octet-stream, */*",
        })
        resp.raise_for_status()
        return resp.content
