"""Worker persistant des images IA, parité du branchement asynchrone n8n V90."""
from __future__ import annotations

from app.errors import exception_message

import asyncio
import json
import logging

from app.database import get_pool
from app.services import media_generation as media_gen
from app.services.image_result import branded_image_bytes, find_image_source
from app.services.media_storage import public_url, write_media

logger = logging.getLogger("worker.media_image")
MAX_ATTEMPTS = 3


async def _claim(media_id: str | None = None):
    # A running row without a worker lease belongs to a foreground request.
    # Only queued/retry jobs or an explicitly expired worker lease are ours.
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                WITH candidate AS (
                  SELECT id
                  FROM public.post_media
                  WHERE media_type='image' AND source='ai_generated' AND status='pending'
                    AND ($1::uuid IS NULL OR id=$1::uuid)
                    AND (
                      generation_status IN ('queued','retry')
                      OR (generation_status='running'
                          AND NULLIF(metadata->>'image_lock_until','')::timestamptz < now())
                    )
                    AND COALESCE(NULLIF(metadata->>'image_attempt_count','')::int,0) < $2
                  ORDER BY created_at ASC
                  LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE public.post_media pm
                SET generation_status='running', updated_at=now(),
                    metadata=COALESCE(pm.metadata,'{}'::jsonb) || jsonb_build_object(
                      'image_attempt_count',COALESCE(NULLIF(pm.metadata->>'image_attempt_count','')::int,0)+1,
                      'image_lock_until',(now()+interval '10 minutes')::text,
                      'image_last_attempt_at',now()::text
                    )
                FROM candidate c WHERE pm.id=c.id
                RETURNING pm.*
                """, media_id, MAX_ATTEMPTS)
    return row


async def run_image_generation_cycle(media_id: str | None = None) -> dict:
    row = await _claim(media_id)
    if row is None:
        return {"stage": "idle"}
    mid = str(row["id"])
    metadata = row["metadata"] if isinstance(row["metadata"], dict) else json.loads(row["metadata"] or "{}")
    job = metadata.get("image_job") if isinstance(metadata.get("image_job"), dict) else {}
    attempt = int(metadata.get("image_attempt_count") or 1)
    try:
        result = await media_gen.generate_image(
            prompt=str(row["prompt"] or job.get("prompt") or "Visuel professionnel B2B"),
            model=str(job.get("image_model") or ""),
            aspect_ratio=str(job.get("aspect_ratio") or "4:5"),
            quality=str(job.get("quality") or "standard"),
            image_refs=[str(v) for v in (job.get("image_refs") or []) if str(v).strip()],
        )
        source = find_image_source(result)
        if not source:
            finish = ""
            try:
                finish = str((result.get("choices") or [{}])[0].get("finish_reason") or "")
            except Exception:
                finish = ""
            raise ValueError("Aucune image exploitable n'a été renvoyée par OpenRouter" + (f" (finish_reason={finish})" if finish else "") + ".")
        pool = get_pool()
        async with pool.acquire() as conn:
            macaron_info = await conn.fetchrow(
                """
                SELECT pi.use_macaron, u.macaron_url, u.macaron_position, u.macaron_enabled
                FROM public.post_media pm
                JOIN public.post_ideas pi ON pi.id = pm.idea_id
                LEFT JOIN public.app_users u ON u.id = pi.user_id
                WHERE pm.id = $1::uuid
                """,
                mid,
            )
        use_macaron = True
        badge_source = None
        position = "bottom-right"
        if macaron_info:
            if macaron_info["use_macaron"] is not None:
                use_macaron = bool(macaron_info["use_macaron"])
            elif macaron_info["macaron_enabled"] is not None:
                use_macaron = bool(macaron_info["macaron_enabled"])
            badge_source = macaron_info["macaron_url"] or None
            position = macaron_info["macaron_position"] or "bottom-right"

        from app.services.image_result import parse_boolean
        if "use_macaron" in job:
            use_macaron = parse_boolean(job["use_macaron"], default=True)
        elif "use_macaron" in metadata:
            use_macaron = parse_boolean(metadata["use_macaron"], default=True)
        if job.get("macaron_position"):
            position = str(job["macaron_position"])
        elif metadata.get("macaron_position"):
            position = str(metadata["macaron_position"])

        data, suffix, mime = await branded_image_bytes(
            source, use_macaron=use_macaron, badge_source=badge_source, position=position
        )
        file_path, file_name, size_bytes = write_media(mid, data, suffix)
        url = public_url(file_name)
        pool = get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE public.post_media SET external_url=$2,public_url=$3,file_path=$4,file_name=$5,
                  mime_type=$6,size_bytes=$7,status='ready',generation_status='done',error_message=NULL,
                  metadata=(COALESCE(metadata,'{}'::jsonb)-'image_lock_until') || $8::jsonb,updated_at=now()
                WHERE id=$1::uuid
                """, mid, source if source.startswith(("http://","https://")) else None, url, file_path, file_name,
                mime, size_bytes, json.dumps({"image_provider_response_saved": True,
                                            "image_model": result.get("image_model"),
                                            "aspect_ratio": result.get("aspect_ratio")}))
        return {"stage":"done","media_id":mid,"url":url}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Image generation failed media_id=%s", mid)
        final = isinstance(exc, media_gen.ImageRequestError) or attempt >= MAX_ATTEMPTS
        pool = get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE public.post_media SET status=$2,generation_status=$3,error_message=$4,
                  metadata=(COALESCE(metadata,'{}'::jsonb)-'image_lock_until'),updated_at=now()
                WHERE id=$1::uuid
                """, mid, "error" if final else "pending", "error" if final else "retry", exception_message(exc, 'Génération image', 'OpenRouter')[:3000])
        return {"stage":"failed" if final else "retry","media_id":mid,"detail":exception_message(exc, 'Génération image', 'OpenRouter')}


def kick_image_generation(media_id: str) -> None:
    asyncio.create_task(run_image_generation_cycle(media_id))
