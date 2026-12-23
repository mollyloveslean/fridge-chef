import copy
import json
import os
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

os.environ.setdefault('GEMINI_API_KEY', 'test-key')
import server


VALID_DISH = {
    'name': 'Tomato pasta',
    'emoji': '🍝',
    'search_term': 'tomato pasta',
    'time_minutes': 25,
    'difficulty': 'easy',
    'servings': 2,
    'calories': 450,
    'protein_g': 20,
    'carbs_g': 55,
    'fat_g': 15,
    'ingredients': [
        {'name': 'Tomatoes', 'amount': 200, 'unit': 'g'},
        {'name': 'Pasta', 'amount': 150, 'unit': 'g'},
    ],
    'steps': [
        {'text': 'Prepare the tomatoes.', 'timer_minutes': 0},
        {'text': 'Cook the pasta.', 'timer_minutes': 10},
    ],
    'plating_tip': 'Serve warm.',
}


@pytest.fixture(autouse=True)
def reset_server_state():
    server.hits.clear()
    server.daily.update({'day': server.today(), 'count': 0})
    server.exhausted.clear()


@pytest.fixture
def client():
    return server.app.test_client()


def request_payload(**overrides):
    payload = {
        'pantry': [
            {
                'name': 'Tomatoes',
                'quantity': 3,
                'unit': 'item',
                'category': 'produce',
                'expiresAt': None,
                'deletedAt': None,
            }
        ],
        'preferences': {'diet': 'none', 'allergens': [], 'goals': []},
        'lang': 'en',
    }
    payload.update(overrides)
    return payload


def mock_recipe_response(monkeypatch, response=None):
    captured = {}
    def fake(prompt):
        captured['prompt'] = prompt
        return copy.deepcopy(response if response is not None else {'dishes': [VALID_DISH]})
    monkeypatch.setattr(server, 'ask_ai_text', fake)
    return captured


def test_endpoint_uses_text_only_prompt_filters_deleted_and_expired_and_applies_preferences(client, monkeypatch):
    captured = mock_recipe_response(monkeypatch)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    payload = request_payload(
        pantry=[
            {'name': 'Fresh tomatoes', 'quantity': 2, 'unit': 'item', 'category': 'produce'},
            {'name': 'Expired milk', 'quantity': 1, 'unit': 'l', 'expiresAt': yesterday},
            {'name': 'Deleted onions', 'quantity': 2, 'unit': 'item', 'deletedAt': '2026-12-01T00:00:00Z'},
        ],
        preferences={'diet': 'vegan', 'allergens': ['peanuts'], 'goals': ['more_vegetables']},
        lang='ro',
    )

    response = client.post('/pantry-recipes', json=payload)

    assert response.status_code == 200
    assert response.get_json()['dishes'][0]['name'] == 'Tomato pasta'
    prompt = captured['prompt']
    assert 'Fresh tomatoes' in prompt
    assert 'Expired milk' not in prompt
    assert 'Deleted onions' not in prompt
    assert 'language code ro' in prompt
    assert 'Make every recipe vegan' in prompt
    assert 'STRICT INGREDIENT EXCLUSIONS' in prompt
    assert 'peanut butter' in prompt


def test_endpoint_rejects_empty_active_pantry_without_calling_ai(client, monkeypatch):
    called = []
    monkeypatch.setattr(server, 'ask_ai_text', lambda prompt: called.append(prompt))
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    response = client.post('/pantry-recipes', json=request_payload(pantry=[
        {'name': 'Expired', 'expiresAt': yesterday},
        {'name': 'Deleted', 'deletedAt': '2026-12-01T00:00:00Z'},
    ]))
    assert response.status_code == 400
    assert called == []


@pytest.mark.parametrize('pantry', [
    None,
    'tomatoes',
    [{'name': ''}],
    [{'name': 'x' * 81}],
    [{'name': 'Tomato', 'expiresAt': '12/22/2026'}],
    [{'name': 'Tomato', 'quantity': float('nan')}],
    [{'name': 'Tomato', 'quantity': -1}],
    [None],
])
def test_endpoint_rejects_invalid_pantry_payloads(client, pantry):
    response = client.post('/pantry-recipes', json=request_payload(pantry=pantry))
    assert response.status_code == 400


def test_endpoint_rejects_more_than_one_hundred_pantry_items(client):
    response = client.post('/pantry-recipes', json=request_payload(
        pantry=[{'name': 'Tomato'} for _ in range(101)]
    ))
    assert response.status_code == 400


def test_endpoint_rejects_oversized_json_body(client):
    response = client.post(
        '/pantry-recipes',
        data='x' * (server.MAX_PANTRY_REQUEST_BYTES + 1),
        content_type='application/json',
    )
    assert response.status_code == 413


def test_endpoint_enforces_existing_visitor_hourly_limit(client, monkeypatch):
    called = []
    monkeypatch.setattr(server, 'visitor_is_over_limit', lambda ip: True)
    monkeypatch.setattr(server, 'ask_ai_text', lambda prompt: called.append(prompt))
    response = client.post('/pantry-recipes', json=request_payload())
    assert response.status_code == 429
    assert called == []


def test_endpoint_enforces_existing_app_daily_limit(client, monkeypatch):
    called = []
    monkeypatch.setattr(server, 'visitor_is_over_limit', lambda ip: False)
    monkeypatch.setattr(server, 'app_is_over_daily_limit', lambda: True)
    monkeypatch.setattr(server, 'ask_ai_text', lambda prompt: called.append(prompt))
    response = client.post('/pantry-recipes', json=request_payload())
    assert response.status_code == 429
    assert called == []


def test_endpoint_returns_502_for_unreadable_model_json(client, monkeypatch):
    def broken(_prompt):
        raise json.JSONDecodeError('bad JSON', 'not-json', 0)
    monkeypatch.setattr(server, 'ask_ai_text', broken)
    response = client.post('/pantry-recipes', json=request_payload())
    assert response.status_code == 502
    assert 'unreadable' in response.get_json()['error'].lower()


def test_endpoint_maps_model_value_errors_to_502_not_bad_request(client, monkeypatch):
    monkeypatch.setattr(server, 'ask_ai_text', lambda _prompt: (_ for _ in ()).throw(ValueError('model response too large')))
    response = client.post('/pantry-recipes', json=request_payload())
    assert response.status_code == 502
    assert 'temporarily unavailable' in response.get_json()['error'].lower()


def test_endpoint_returns_502_for_invalid_model_recipe_schema(client, monkeypatch):
    monkeypatch.setattr(server, 'ask_ai_text', lambda _prompt: {'dishes': [{'name': 'Broken'}]})
    response = client.post('/pantry-recipes', json=request_payload())
    assert response.status_code == 502
    assert 'unsupported format' in response.get_json()['error'].lower()


def test_validator_returns_cooking_mode_compatible_recipe_shape_and_caps_at_three():
    raw = {'dishes': [copy.deepcopy(VALID_DISH) for _ in range(4)]}
    dishes = server.validate_pantry_recipe_response(raw)
    assert len(dishes) == 3
    assert dishes[0]['ingredients'][0] == {'name': 'Tomatoes', 'amount': 200, 'unit': 'g'}
    assert dishes[0]['steps'][1] == {'text': 'Cook the pasta.', 'timer_minutes': 10}


def test_validator_rejects_invalid_units_and_unsafe_amount_values():
    bad_unit = copy.deepcopy(VALID_DISH)
    bad_unit['ingredients'][0]['unit'] = 'cups'
    with pytest.raises(ValueError):
        server.validate_pantry_recipe_response({'dishes': [bad_unit]})

    bad_amount = copy.deepcopy(VALID_DISH)
    bad_amount['ingredients'][0]['amount'] = float('inf')
    with pytest.raises(ValueError):
        server.validate_pantry_recipe_response({'dishes': [bad_amount]})


def test_validator_skips_invalid_entries_and_returns_up_to_three_valid_recipes():
    dishes = server.validate_pantry_recipe_response({
        'dishes': [None, {'name': 'Malformed'}, *[copy.deepcopy(VALID_DISH) for _ in range(4)]]
    })
    assert len(dishes) == 3
    assert all(dish['name'] == 'Tomato pasta' for dish in dishes)


def test_endpoint_returns_empty_dishes_when_model_cannot_make_a_recipe(client, monkeypatch):
    monkeypatch.setattr(server, 'ask_ai_text', lambda _prompt: {'dishes': []})
    response = client.post('/pantry-recipes', json=request_payload())
    assert response.status_code == 200
    assert response.get_json() == {'dishes': []}


def test_text_helper_caps_output_tokens_and_falls_back_from_oversized_response(monkeypatch):
    calls = []
    class FakeModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            if kwargs['model'] == 'oversized-model':
                return SimpleNamespace(text='x' * 100001)
            return SimpleNamespace(text='{"dishes": []}')
    monkeypatch.setattr(server, 'client', SimpleNamespace(models=FakeModels()))
    monkeypatch.setattr(server, 'MODELS', ['oversized-model', 'fallback-model'])

    result = server.ask_ai_text('make recipes')

    assert result == {'dishes': []}
    assert [call['model'] for call in calls] == ['oversized-model', 'fallback-model']
    assert calls[0]['config'].max_output_tokens == 4096


def test_text_helper_calls_gemini_without_image_parts(monkeypatch):
    calls = []
    class FakeModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text='{"dishes": []}')
    monkeypatch.setattr(server, 'client', SimpleNamespace(models=FakeModels()))
    monkeypatch.setattr(server, 'MODELS', ['test-model'])

    result = server.ask_ai_text('make recipes')

    assert result == {'dishes': []}
    assert calls[0]['contents'] == ['make recipes']
    assert calls[0]['model'] == 'test-model'


def test_text_helper_skips_exhausted_model_and_uses_fallback(monkeypatch):
    calls = []
    class FakeModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs['model'])
            if kwargs['model'] == 'limited-model':
                raise RuntimeError('429 RESOURCE_EXHAUSTED')
            return SimpleNamespace(text='{"dishes": []}')
    monkeypatch.setattr(server, 'client', SimpleNamespace(models=FakeModels()))
    monkeypatch.setattr(server, 'MODELS', ['limited-model', 'fallback-model'])

    result = server.ask_ai_text('make recipes')

    assert result == {'dishes': []}
    assert calls == ['limited-model', 'fallback-model']
    assert server.exhausted.get('limited-model') == server.today()
