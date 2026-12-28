import asyncio
import json
from unittest.mock import patch

import pytest

from app.services import ai, prompts
from app.services.ai_contracts import (
    AIContractError, normalize_strategy, normalize_strategy_plan,
    normalize_strategy_action_batch,
)
from app.services.strategy_capabilities import STRATEGY_FORMAT_RULES


def action(**changes):
    return dict(title='Conseil pratique', description='Expliquer un conseil avec un visuel unique.',
                category='content', requires_post_generation=True, **changes)


@pytest.mark.parametrize('format', [
    'carrousel 6 slides', 'carousel', 'caroussel', 'carrusel',
    'carosello', 'Karussell', 'Карусель', 'شرائح', 'album multi-images',
])
def test_unsupported_action_formats_are_rejected(format):
    with pytest.raises(AIContractError, match='Format non pris en charge'):
        normalize_strategy({'strategy': {'title': 'Plan'}, 'actions': [action(format=format)]})


def test_nested_media_and_pillar_formats_are_checked():
    with pytest.raises(AIContractError):
        normalize_strategy({'strategy': {'title': 'Plan'}, 'actions': [
            action(media_prefill={'instructions': 'Créer 6 slides'})
        ]})
    with pytest.raises(AIContractError):
        normalize_strategy_plan({'strategy': {'title': 'Plan', 'content_pillars': [
            {'formats': ['carousel']}
        ]}})


def test_initial_and_additional_blueprints_are_checked():
    bp = {'plan_id': 'a1', 'title': 'Carrousel pédagogique', 'reason': 'Expliquer le produit'}
    with pytest.raises(AIContractError):
        normalize_strategy_plan({'strategy': {'title': 'Plan'}, 'action_blueprints': [bp]})
    with pytest.raises(AIContractError):
        ai._normalize_additional_blueprints({'action_blueprints': [bp]})


@pytest.mark.parametrize('format', ['post texte', 'image unique', 'infographie', 'vidéo courte'])
def test_supported_formats_remain_usable(format):
    result = normalize_strategy({'strategy': {'title': 'Plan'}, 'actions': [action(format=format)]})
    assert result['actions'][0]['format'] == format


def test_all_active_strategy_prompts_include_product_limits():
    for system in [prompts.GENERATE_STRATEGY_PLAN_SYSTEM, prompts.GENERATE_STRATEGY_ACTIONS_SYSTEM,
                   prompts.GENERATE_ADDITIONAL_ACTION_BLUEPRINTS_SYSTEM]:
        assert STRATEGY_FORMAT_RULES in system


def test_invalid_batch_is_regenerated_with_specific_correction():
    calls = []
    async def completion(system, user, **kwargs):
        calls.append(system)
        fmt = 'carousel' if len(calls) == 1 else 'image unique'
        return ai._Completion(content=json.dumps({'actions': [action(format=fmt)]}),
                              finish_reason='stop', usage={}, json_mode_used=True)

    blueprint = {**action(), 'plan_id': 'a1', 'priority': 'high', 'due_day': 1}
    with patch.object(ai, '_call_openrouter', side_effect=completion):
        result = asyncio.run(ai._run_agent(
            prompts.GENERATE_STRATEGY_ACTIONS_SYSTEM, 'test', max_tokens=2000,
            temperature=0.3, validator=normalize_strategy_action_batch,
            context={'strategy': {'title': 'Plan'}, 'blueprints': [blueprint]},
        ))
    assert len(calls) == 2
    assert 'Format non pris en charge' in calls[1]
    assert result.parsed['actions'][0]['format'] == 'image unique'
