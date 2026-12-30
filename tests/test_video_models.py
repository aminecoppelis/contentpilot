import pytest
import asyncio
from unittest.mock import patch, AsyncMock
import httpx
from app.services import media_generation
from app.services.video_models import parse_catalog, settings_for


def test_video_capabilities():
    model = dict(id='test', supported_durations=[-1, 5, 9], supported_aspect_ratios=['1:1'],
                 supported_resolutions=['1080p'], supported_qualities=['high'])
    models = parse_catalog({'data':[model, dict(model,id='editor',required_input_modalities=['video']),
                                    dict(id='quality-optional', supported_durations=[5],
                                         supported_resolutions=['720p'])]})
    assert list(models) == ['test', 'quality-optional']
    assert settings_for(models, {'video_model':'test','duration':9}) == dict(
        model='test', duration=9, aspect_ratio='1:1', resolution='1080p', quality='high')
    assert settings_for(models, {'video_model':'quality-optional'}) == dict(
        model='quality-optional', duration=5, resolution='720p')
    for invalid in [dict(duration=6),dict(resolution='480p'),dict(generate_audio=True),
                    dict(first_frame_url='https://example.org/image'),dict(video_model='unknown')]:
        with pytest.raises(ValueError):
            settings_for(models, {'video_model':'test', **invalid})


def test_video_request_keeps_model_specific_settings():
    options = dict(model='example/video', duration=9, resolution='1080p', generate_audio=False)
    with patch.object(media_generation, '_headers', return_value={}), patch.object(
            httpx.AsyncClient, 'post', new_callable=AsyncMock) as post:
        post.return_value = httpx.Response(202, json={'id':'job'}, request=httpx.Request('POST','https://example.org'))
        asyncio.run(media_generation.create_video(prompt='Test', options=options))
        assert post.await_args.kwargs['json'] == {**options, 'prompt':'Test'}
