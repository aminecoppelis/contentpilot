import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.routers import media
from app.services import image_models as catalog
from app.services import media_generation as images
from app.worker import media_image_cron


GPT = "openai/gpt-image-2.6-flare"
GROK = "x-ai/grok-imagine-image-2.0"


def sample_model(slug, name=None, **params):
    return {
        "id": slug, "name": name or slug,
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
        "supported_parameters": {"n": {"max": 1}, **params},
    }


class OpenRouterImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.payloads = []
        self.responses = []
        self.catalog_requests = 0
        self.catalog_rows = [
            sample_model("examples/dynamic", "Dynamic generator", resolution={"values": ["2K", "4K"]}),
            sample_model(GPT, "OpenAI: GPT Image 2.6 Flare", quality={"values": ["low", "medium", "high"]},
                         aspect_ratio={"values": ["4:5", "9:16"]}, input_references={"min": 0, "max": 16}),
            sample_model(GROK, "Grok Imagine Image 2.0", quality={"values": ["low", "medium", "auto"]},
                         aspect_ratio={"values": ["3:4", "16:9"]}, resolution={"values": ["1K", "2K"]}),
        ]
        settings = SimpleNamespace(openrouter_api_key="test-key", openrouter_base_url="https://openrouter.ai/api/v1")
        self.enterContext(patch.object(images, "get_settings", return_value=settings))
        self.enterContext(patch.object(catalog, "get_settings", return_value=settings))
        self.enterContext(patch.multiple(catalog, _models={}, _loaded_at=0, _refresh_at=0))
        client = httpx.AsyncClient
        self.enterContext(patch.object(
            images.httpx, "AsyncClient",
            side_effect=lambda **kw: client(transport=httpx.MockTransport(self.respond), **kw),
        ))

    def respond(self, request):
        if request.method == "GET":
            self.assertEqual(str(request.url), "https://openrouter.ai/api/v1/images/models")
            self.assertNotIn("Authorization", request.headers)
            self.catalog_requests += 1
            return httpx.Response(200, json={"data": self.catalog_rows})
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://openrouter.ai/api/v1/images")
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        self.payloads.append(json.loads(request.content))
        return self.responses.pop(0)

    async def test_only_compatible_generators_are_listed_and_cached(self):
        self.catalog_rows.extend([
            None,
            sample_model("broken", input_references={"max": "unknown"}),
            {"id": "vision", "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
            {"id": "video", "output_modalities": [{"type": "video"}]},
            {"id": "upscale", "input_modalities": ["image"], "output_modalities": ["image"]},
            sample_model("edit", input_references={"min": 1, "max": 2}),
            sample_model("vector", output_format={"values": ["svg"]}),
            sample_model("examples/dynamic"),
            {"id": "typed", "input_modalities": [{"type": "text"}], "output_modalities": [{"type": "image"}]},
        ])
        result = await media.list_image_models(user=object())
        self.assertEqual([m["id"] for m in result["data"]], [GPT, GROK, "examples/dynamic", "typed"])
        self.assertEqual(result["data"][2]["name"], "Dynamic generator")
        self.assertEqual(result["data"][0]["max_references"], 16)
        self.assertEqual(result["aliases"]["openai/gpt-5-image-mini"], GPT)
        self.assertNotIn("test-key", json.dumps(result))
        await media.list_image_models(user=object())
        self.assertEqual(self.catalog_requests, 1)

    async def test_dynamic_model_and_capabilities_are_used_without_silent_substitution(self):
        self.catalog_rows = self.catalog_rows[:1]
        self.responses = [httpx.Response(200, json={"data": [{"url": "https://example.test/a.jpg"}]})]
        result = await images.generate_image(prompt="Photo", model="examples/dynamic", quality="haute")
        self.assertEqual(result["image_model"], "examples/dynamic")
        self.assertEqual(self.payloads[0], {"model": "examples/dynamic", "prompt": "Photo", "resolution": "4K", "n": 1})
        with self.assertRaises(images.ImageRequestError):
            await images.generate_image(prompt="Photo", model=GPT)
        with self.assertRaises(images.ImageRequestError):
            await images.generate_image(prompt="Photo", model="examples/dynamic", image_refs=["https://example.test/ref.jpg"])
        self.assertEqual(len(self.payloads), 1)

    async def test_temporary_outage_uses_last_valid_catalog_then_retries(self):
        original = await catalog.get_image_models()
        catalog.invalidate_catalog()
        self.catalog_rows = []
        self.assertEqual(await catalog.get_image_models(), original)
        catalog.invalidate_catalog()
        self.catalog_rows = [sample_model("new/generator")]
        self.assertEqual(list(await catalog.get_image_models()), ["new/generator"])

    async def test_empty_catalog_without_cached_entries_returns_unavailable(self):
        self.catalog_rows = []
        self.assertEqual((await media.list_image_models(user=object())).status_code, 503)

    async def test_default_and_edit_use_the_image_api(self):
        self.responses = [httpx.Response(200, json={"data": [{"b64_json": "YWJj", "media_type": "image/png"}]}),
                          httpx.Response(200, json={"data": [{"url": "https://example.test/edit.png"}]})]
        result = await images.generate_image(prompt="Portrait")
        self.assertEqual(self.payloads[0], {
            "model": "openai/gpt-image-2.6-flare", "prompt": "Portrait",
            "n": 1, "aspect_ratio": "4:5", "quality": "medium",
        })
        source = media._find_image_source(result)
        self.assertEqual(await media._image_bytes(source), (b"abc", ".png", "image/png"))
        edit = await images.generate_image(
            prompt="Edit", model="openai/gpt-5-image-mini", image_refs=[source], quality="haute", aspect_ratio="9:16",
        )
        self.assertEqual(self.payloads[1]["model"], GPT)
        self.assertEqual(self.payloads[1]["quality"], "high")
        self.assertEqual(self.payloads[1]["aspect_ratio"], "9:16")
        self.assertEqual(self.payloads[1]["input_references"], [{"type": "image_url", "image_url": {"url": source}}])
        self.assertEqual(media._find_image_source(edit), "https://example.test/edit.png")

    async def test_legacy_grok_uses_supported_portrait_ratio_and_preserves_jpeg(self):
        self.responses = [httpx.Response(200, json={"data": [{"b64_json": "YWJj", "media_type": "image/jpeg"}]})]
        result = await images.generate_image(prompt="Photo", model="x-ai/grok-imagine-image-quality", quality="haute")
        self.assertEqual(self.payloads[0], {
            "model": "x-ai/grok-imagine-image-2.0", "prompt": "Photo", "n": 1,
            "aspect_ratio": "3:4", "quality": "medium", "resolution": "2K",
        })
        self.assertEqual(await media._image_bytes(media._find_image_source(result)), (b"abc", ".jpg", "image/jpeg"))

    async def test_unavailable_model_has_a_clear_error_without_another_attempt(self):
        self.responses = [httpx.Response(404, json={"error": {"message": "No endpoints", "metadata": {"raw": "private"}}})]
        with self.assertRaises(images.ImageRequestError) as caught:
            await images.generate_image(prompt="Image")
        message = str(caught.exception)
        self.assertIn("404", message)
        self.assertIn("GPT Image 2.6 Flare", message)
        self.assertIn("autre modèle", message)
        self.assertNotIn("private", message)
        self.assertEqual(len(self.payloads), 1)
        await catalog.get_image_models()
        self.assertEqual(self.catalog_requests, 2)

    async def test_worker_stops_on_a_permanent_model_error(self):
        self.responses = [httpx.Response(404, text="Not found")]
        pool = MagicMock()
        conn = pool.acquire.return_value.__aenter__.return_value
        conn.execute = AsyncMock()
        row = {"id": "test", "prompt": "Photo", "metadata": {"image_job": {"image_model": "x-ai/grok-imagine-image-quality"}}}
        with patch.object(media_image_cron, "_claim", AsyncMock(return_value=row)), \
                patch.object(media_image_cron, "get_pool", return_value=pool):
            result = await media_image_cron.run_image_generation_cycle()
        self.assertEqual(result["stage"], "failed")
        self.assertEqual(conn.execute.await_args.args[2:4], ("error", "error"))
        self.assertEqual(self.payloads[0]["model"], GROK)

    async def test_transient_error_gets_one_retry(self):
        self.responses = [httpx.Response(503), httpx.Response(200, json={"data": [{"url": "https://example.test/photo"}]})]
        with patch.object(images.asyncio, "sleep", AsyncMock()):
            await images.generate_image(prompt="Photo", model=GROK, aspect_ratio="16:9")
        self.assertEqual(len(self.payloads), 2)
        self.assertEqual(self.payloads[0], self.payloads[1])
        self.assertEqual(self.payloads[0]["aspect_ratio"], "16:9")
        self.assertEqual(self.payloads[0]["resolution"], "1K")
