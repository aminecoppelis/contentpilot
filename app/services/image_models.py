"""Catalogue public des générateurs compatibles avec POST /images."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

# Priorité aux choix historiques uniquement s'ils figurent toujours au catalogue.
LEGACY_IDS = {
    "openai/gpt-5-image-mini": "openai/gpt-image-2.6-flare",
    "x-ai/grok-imagine-image-quality": "x-ai/grok-imagine-image-2.0",
}
CACHE_SECONDS = 15 * 60
MAX_STALE_SECONDS = 24 * 60 * 60


class CatalogUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageModel:
    id: str
    name: str
    aspects: tuple[str, ...]
    max_references: int
    standard: dict[str, str]
    high: dict[str, str]
    supports_count: bool

    def public_info(self) -> dict:
        return {
            "id": self.id, "name": self.name, "aspects": self.aspects,
            "max_references": self.max_references,
            "has_high_quality": self.high != self.standard,
            "standard_resolution": self.standard.get("resolution"),
            "high_resolution": self.high.get("resolution"),
        }

    def aspect(self, requested: str) -> str:
        if requested in self.aspects:
            return requested
        alternative = {"4:5": "3:4", "5:4": "4:3"}.get(requested)
        if alternative in self.aspects:
            return alternative
        return "auto" if "auto" in self.aspects else ""


def _modalities(row: dict, key: str) -> set[str]:
    architecture = row.get("architecture") or {}
    values = architecture.get(key) or row.get(key) or []
    return {entry.get("type") if isinstance(entry, dict) else entry for entry in values}


def _quality_options(params: dict) -> tuple[dict, dict]:
    standard, high = {}, {}
    for key, preferred in (("quality", ("medium", "high")), ("resolution", ("1K", "2K"))):
        values = (params.get(key) or {}).get("values") or []
        if not values:
            continue
        # Utiliser les paliers annoncés, sans activer les modes max / 8K par défaut.
        if key == "quality":
            levels = [v for v in ("low", "medium", "high") if v in values]
        else:
            levels = [v for v in ("512", "768", "1K", "1.5K", "2K", "2.5K", "3.5K", "4K") if v in values]
        if not levels:
            continue
        low_value, high_value = preferred
        standard[key] = low_value if low_value in levels[:-1] else levels[0]
        high[key] = high_value if high_value in levels[1:] else levels[-1]
    return standard, high


def _parse_model(row: dict) -> ImageModel | None:
    slug = (row.get("id") or "").strip()
    if not slug or "image" not in _modalities(row, "output_modalities"):
        return None
    inputs = _modalities(row, "input_modalities")
    params = row.get("supported_parameters") or {}
    if not isinstance(params, dict) or (inputs and "text" not in inputs):
        return None
    refs = params.get("input_references") or {}
    formats = (params.get("output_format") or {}).get("values") or []
    # Un détourage, une retouche obligatoire ou une sortie SVG seule ne
    # permettent pas de produire un visuel de post à partir du texte.
    if int(refs.get("min") or 0) > 0 or (formats and not {"png", "jpeg", "webp"}.intersection(formats)):
        return None
    standard, high = _quality_options(params)
    return ImageModel(
        id=slug, name=str(row.get("name") or "").strip() or slug,
        aspects=tuple((params.get("aspect_ratio") or {}).get("values") or ()),
        max_references=min(16, int(refs.get("max") or 0)),
        standard=standard, high=high, supports_count="n" in params,
    )


def parse_catalog(payload: dict) -> dict[str, ImageModel]:
    models = {}
    for row in payload.get("data") or []:
        try:
            model = _parse_model(row)
        except (ValueError, TypeError, AttributeError):
            # Une entrée mal formée ne doit pas masquer les autres fournisseurs.
            continue
        if model:
            models.setdefault(model.id, model)
    preferred = {key: models[key] for key in LEGACY_IDS.values() if key in models}
    return preferred | models


_lock = asyncio.Lock()
_models: dict[str, ImageModel] = {}
_loaded_at = 0.0
_refresh_at = 0.0


def invalidate_catalog() -> None:
    global _refresh_at
    _refresh_at = 0.0


async def get_image_models() -> dict[str, ImageModel]:
    """Un seul rafraîchissement concurrent, sans envoyer de clé au catalogue public."""
    global _models, _loaded_at, _refresh_at
    async with _lock:
        now = time.monotonic()
        if _models and now < _refresh_at:
            return _models
        try:
            async with httpx.AsyncClient(base_url=get_settings().openrouter_base_url, timeout=6) as client:
                response = await client.get("/images/models")
                response.raise_for_status()
            models = parse_catalog(response.json())
            if not models:
                raise ValueError("Aucun générateur compatible.")
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            logger.warning("Catalogue des modèles d'image OpenRouter indisponible (%s)", type(exc).__name__)
            if _models and now - _loaded_at < MAX_STALE_SECONDS:
                _refresh_at = min(now + 60, _loaded_at + MAX_STALE_SECONDS)
                return _models
            from app.errors import exception_message
            raise CatalogUnavailable(exception_message(exc, 'Chargement des modèles d’image', 'OpenRouter')) from exc
        _models = models
        _loaded_at = now
        _refresh_at = now + CACHE_SECONDS
        return _models
