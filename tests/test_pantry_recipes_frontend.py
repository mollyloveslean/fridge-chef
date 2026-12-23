"""PR3 frontend tests: pantry matching, missing-only shopping list, AI recipes on demand.

Run:  python -m pytest tests/test_pantry_recipes_frontend.py -q
      (or: python tests/test_pantry_recipes_frontend.py [name-filter])

index.html is served from a local HTTP server. POST /pantry-recipes is answered by Playwright (no backend,
no AI), every other off-host request is blocked and Supabase is the in-page mock from the isolation tests.
The last test instead runs the real server.py app, with only the Gemini call stubbed.
The backend's own API tests are in tests/test_pantry_recipes.py.
"""
import json
import os
import sys
import threading
from contextlib import contextmanager
from datetime import date, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_account_isolation as iso  # noqa: E402  shared helpers and the Supabase mock

ROOT = Path(__file__).resolve().parent.parent
TODAY = date.today().isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()
LAST_WEEK = (date.today() - timedelta(days=7)).isoformat()
SHOPPING = 'fridgechef_shopping_list_v1_guest'


def dish(name='Tomato pasta', ingredients=('Tomatoes', 'Pasta', 'Garlic')):
    return {'name': name, 'emoji': '🍝', 'search_term': 'tomato pasta', 'time_minutes': 20, 'difficulty': 'easy',
            'servings': 2, 'calories': 450, 'protein_g': 18, 'carbs_g': 60, 'fat_g': 12,
            'ingredients': [{'name': n, 'amount': 100, 'unit': 'g'} for n in ingredients],
            'steps': [{'text': 'Prepare the ingredients.', 'timer_minutes': 0}], 'plating_tip': 'Serve warm.'}


@contextmanager
def static_server():
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield 'http://127.0.0.1:%d' % server.server_port
    finally:
        server.shutdown()


@contextmanager
def app(init_script=None, install_mock=True, backend=None):
    """backend: URL of a running app server; POST /pantry-recipes then goes to it instead of being faked."""
    with static_server() as static_url:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={'width': 390, 'height': 844}, service_workers='block')
            page = context.new_page()
            page.errors = []
            page.on('pageerror', lambda e: page.errors.append(str(e)))
            page.ai = {'calls': [], 'mode': 'ok', 'body': {'dishes': [dish()]}, 'status': 200, 'held': []}

            def ai(route):
                request = route.request
                page.ai['calls'].append({'method': request.method, 'type': request.headers.get('content-type'),
                                         'json': request.post_data_json})
                if page.ai['mode'] == 'hold':
                    page.ai['held'].append(route)
                elif page.ai['mode'] == 'offline':
                    route.abort()
                else:
                    route.fulfill(status=page.ai['status'], content_type='application/json', body=json.dumps(page.ai['body']))

            page.route('**/*', lambda r: r.continue_() if r.request.url.startswith('http://127.0.0.1') else r.abort())
            if not backend:
                page.route('**/pantry-recipes', ai)
            if init_script:
                page.add_init_script(init_script)
            page.goto(backend + '/' if backend else static_url + '/index.html')
            page.wait_for_timeout(400)
            if install_mock:
                page.evaluate(iso.MOCK)
            try:
                yield page
                assert not page.errors, page.errors
            finally:
                browser.close()


def open_tab(page, tab):
    iso.open_kitchen(page)
    page.click('[data-smart-tab=%s]' % tab)


def add_item(page, name, expires='', bought=TODAY):
    open_tab(page, 'pantry')
    page.fill('#pantry-name', name)
    page.fill('#pantry-quantity', '2')
    page.fill('#pantry-purchased', bought)
    page.fill('#pantry-expires', expires)
    page.click('#pantry-save')
    page.wait_for_timeout(120)


def save_dish(page, name, ingredients):
    page.evaluate("""([n, list]) => { currentDish = { name: n, time_minutes: 10, ingredients: list, steps: [{ text: 'Cook.', timer_minutes: 0 }] };
        document.getElementById('save-finish-recipe').click(); }""", [name, ingredients])
    page.wait_for_timeout(150)


def generate(page, wait=300):
    open_tab(page, 'pantry')
    page.click('#pantry-generate')
    page.wait_for_timeout(wait)


def match(page, ingredients, names_or_items):
    items = [i if isinstance(i, dict) else {'name': i, 'expiresAt': ''} for i in names_or_items]
    return page.evaluate("""([ing, items]) => { const r = window.FridgeChefMatch.match(ing, items);
        return { matched: r.matched.map(i => i.name), missing: r.missing.map(i => i.name) }; }""", [ingredients, items])


def shopping(page):
    return json.loads(iso.ls(page, SHOPPING) or '[]')


def cards(page):
    return page.locator('#pantry-recipes-results .generated-recipe')


# ---- matcher -------------------------------------------------------------------------------------
def test_matcher_normalises_case_spacing_punctuation_and_diacritics():
    with app() as page:
        result = match(page, ['  OLIVE   oil ', 'Brânză!', 'ROȘII', 'Ceapă,', 'all-purpose flour'],
                       ['olive-oil', 'branza', 'roşii', 'ceapa', 'All Purpose Flour'])
        assert result['missing'] == [], result


def test_matcher_supports_exact_names_and_english_romanian_aliases_without_fuzziness():
    with app() as page:
        result = match(page, ['Tomatoes', 'eggs', 'chicken breast', 'Usturoi', 'potatoes', 'Basil'],
                       ['roșii', 'ouă', 'piept de pui', 'garlic', 'cartofi', 'basil'])
        assert result['missing'] == [], result
        near = match(page, ['tomato sauce', 'milk chocolate', 'olive oil', 'bell pepper', 'egg noodles', 'rice vinegar'],
                     ['tomato', 'milk', 'oil', 'pepper', 'egg', 'rice'])
        assert near['matched'] == [], near


def test_matcher_excludes_expired_and_deleted_pantry_entries():
    with app() as page:
        result = match(page, ['milk', 'butter', 'eggs', 'rice'], [
            {'name': 'milk', 'expiresAt': YESTERDAY},
            {'name': 'butter', 'expiresAt': '', 'deletedAt': '2026-01-01T00:00:00Z'},
            {'name': 'eggs', 'expiresAt': TODAY},
            {'name': 'rice', 'expiresAt': None}])
        assert result == {'matched': ['eggs', 'rice'], 'missing': ['milk', 'butter']}


def test_matcher_accepts_string_and_object_ingredients_and_skips_blanks():
    with app() as page:
        result = match(page, ['Rice', {'name': 'Eggs', 'amount': 2, 'unit': 'item'}, {'name': ''}, '', None, 7], ['rice'])
        assert result == {'matched': ['Rice'], 'missing': ['Eggs']}


# ---- cookbook --------------------------------------------------------------------------------------
def test_cookbook_shows_matched_and_missing_with_disclosure_and_follows_pantry_changes():
    with app() as page:
        save_dish(page, 'Omelette', ['Eggs', {'name': 'Milk', 'amount': 100, 'unit': 'ml'}])
        add_item(page, 'ouă')
        open_tab(page, 'cookbook')
        row = page.locator('#cookbook-list .smart-recipe').first
        assert row.locator('.match-have').inner_text() == 'In pantry: Eggs'
        assert row.locator('.match-miss').inner_text() == 'Missing: Milk'
        note = page.inner_text('#cookbook-match-note')
        assert 'names only' in note and 'does not check quantities' in note and 'convert units' in note
        add_item(page, 'Lapte')                          # pantry changes: the cookbook is re-matched
        open_tab(page, 'cookbook')
        assert row.locator('.match-miss').count() == 0 and 'Eggs, Milk' in row.locator('.match-have').inner_text()


def test_opening_cookbook_and_pantry_never_calls_the_ai():
    with app() as page:
        add_item(page, 'Tomatoes')
        save_dish(page, 'Salad', ['Tomatoes'])
        for tab in ('cookbook', 'pantry', 'shopping', 'cookbook', 'pantry'):
            open_tab(page, tab)
        page.fill('#pantry-search', 'tom')
        page.reload()
        page.wait_for_timeout(400)
        open_tab(page, 'cookbook')
        open_tab(page, 'pantry')
        page.wait_for_timeout(300)
        assert page.ai['calls'] == []


# ---- request / states ------------------------------------------------------------------------------
def test_ai_is_called_only_on_click_with_the_agreed_contract():
    with app() as page:
        add_item(page, 'Tomatoes')
        add_item(page, 'Old milk', expires=YESTERDAY, bought=LAST_WEEK)
        page.evaluate("cookingPrefs = { diet: 'vegetarian', allergens: [], goals: [] }")
        assert page.ai['calls'] == []
        generate(page)
        assert len(page.ai['calls']) == 1
        call = page.ai['calls'][0]
        assert call['method'] == 'POST' and call['type'] == 'application/json'
        body = call['json']
        assert set(body) == {'pantry', 'preferences', 'lang'} and isinstance(body['lang'], str) and body['lang']
        assert body['preferences'] == {'diet': 'vegetarian', 'allergens': [], 'goals': []}
        assert body['pantry'] == [{'name': 'Tomatoes', 'quantity': 2, 'unit': 'item', 'category': body['pantry'][0]['category'],
                                   'expiresAt': None, 'deletedAt': None}], body['pantry']
        assert cards(page).count() == 1


def test_no_request_without_usable_ingredients():
    with app() as page:
        generate(page)
        assert 'not expired' in page.inner_text('#pantry-recipes-status')
        add_item(page, 'Old milk', expires=YESTERDAY, bought=LAST_WEEK)
        generate(page)
        assert page.ai['calls'] == [] and cards(page).count() == 0


def test_loading_state_disables_the_button_until_the_answer_arrives():
    with app() as page:
        add_item(page, 'Tomatoes')
        page.ai['mode'] = 'hold'
        generate(page)
        button = page.locator('#pantry-generate')
        assert button.is_disabled() and button.get_attribute('aria-busy') == 'true'
        assert 'Cooking up ideas' in page.inner_text('#pantry-recipes-status')
        page.evaluate("document.getElementById('pantry-generate').click()")
        page.wait_for_timeout(150)
        assert len(page.ai['calls']) == 1, 'no second request while one is running'
        page.ai['held'][0].fulfill(status=200, content_type='application/json', body=json.dumps({'dishes': [dish()]}))
        page.wait_for_timeout(300)
        assert not button.is_disabled() and cards(page).count() == 1
        assert button.inner_text() == 'Generate recipes with my ingredients'


def test_error_states_are_shown_and_a_retry_works():
    with app() as page:
        add_item(page, 'Tomatoes')
        status = page.locator('#pantry-recipes-status')
        page.ai.update(status=500, body={'error': 'Kitchen on fire'})
        generate(page)
        assert status.inner_text() == 'Kitchen on fire' and 'error' in status.get_attribute('class')
        assert not page.locator('#pantry-generate').is_disabled() and cards(page).count() == 0
        page.ai['mode'] = 'offline'
        generate(page)
        assert 'could not reach the server' in status.inner_text().lower()
        page.ai.update(mode='ok', status=200, body={'recipes': []})
        generate(page)
        assert 'unexpected format' in status.inner_text()
        page.ai['body'] = {'dishes': [{'name': 'No steps', 'ingredients': [{'name': 'x'}]}]}
        generate(page)
        assert 'incomplete' in status.inner_text()
        page.ai['body'] = {'dishes': [dish()]}
        generate(page)
        assert cards(page).count() == 1 and status.inner_text() == ''


def test_empty_result_state():
    with app() as page:
        add_item(page, 'Tomatoes')
        page.ai['body'] = {'dishes': []}
        generate(page)
        assert 'No recipes came back' in page.inner_text('#pantry-recipes-status') and cards(page).count() == 0


def test_at_most_three_valid_dishes_are_shown_and_server_text_is_never_html():
    with app() as page:
        add_item(page, 'Tomatoes')
        evil = dish('<img src=x onerror="window.__xss=1">')
        page.ai['body'] = {'dishes': [None, {'name': ''}, evil, dish('B'), dish('C'), dish('D')]}
        generate(page)
        assert cards(page).count() == 3
        assert cards(page).first.locator('h3').inner_text().startswith('<img')
        assert page.evaluate('window.__xss || 0') == 0


# ---- generated recipe actions ------------------------------------------------------------------------
def test_generated_recipe_can_be_saved_to_the_cookbook_and_opened_in_cooking_mode():
    with app() as page:
        add_item(page, 'Tomatoes')
        generate(page)
        card = cards(page).first
        card.get_by_text('Save to My Cookbook').click()
        page.wait_for_timeout(250)
        saved = json.loads(iso.ls(page, 'fridgechef_cookbook_v1_guest'))
        assert [d['name'] for d in saved] == ['Tomato pasta'] and saved[0]['steps'][0]['text'] == 'Prepare the ingredients.'
        assert 'Saved to My Cookbook' in card.inner_text() and card.get_by_text('Saved to My Cookbook').first.is_disabled()
        card.get_by_text('View recipe').click()
        page.wait_for_timeout(300)
        assert page.locator('#cook.active').count() == 1 and page.inner_text('#cook-title') == 'Tomato pasta'


def test_only_missing_ingredients_are_added_and_never_twice():
    with app() as page:
        add_item(page, 'rosii')                          # alias for Tomatoes
        generate(page)
        button = cards(page).first.get_by_text('Add missing to shopping list')
        button.click()
        page.wait_for_timeout(200)
        items = shopping(page)
        assert sorted(i['name'] for i in items) == ['Garlic', 'Pasta'], items
        assert set(items[0]) == {'id', 'name', 'amount', 'unit', 'source', 'checked', 'added_at', 'updated_at'}
        assert items[0]['source'] == 'Tomato pasta' and items[0]['checked'] is False and items[0]['amount'] == '100'
        cards(page).first.get_by_text('Add missing to shopping list').click()
        page.wait_for_timeout(200)
        assert len(shopping(page)) == 2
        assert 'already on your shopping list' in page.inner_text('#pantry-recipes-notice')


def test_existing_list_entry_with_another_amount_or_language_is_not_duplicated():
    with app() as page:
        add_item(page, 'Tomatoes')
        open_tab(page, 'shopping')
        page.fill('#shopping-custom-input', 'usturoi')
        page.press('#shopping-custom-input', 'Enter')
        page.wait_for_timeout(150)
        generate(page)
        cards(page).first.get_by_text('Add missing to shopping list').click()
        page.wait_for_timeout(200)
        assert sorted(i['name'] for i in shopping(page)) == ['Pasta', 'usturoi']


def test_adding_again_after_a_deletion_restores_the_item_and_clears_its_marker():
    with app() as page:
        add_item(page, 'Tomatoes')
        generate(page)
        cards(page).first.get_by_text('Add missing to shopping list').click()
        page.wait_for_timeout(200)
        open_tab(page, 'shopping')
        page.click('#shopping-list button[aria-label="Remove Pasta"]')
        page.wait_for_timeout(200)
        marker = lambda: [e for e in json.loads(iso.ls(page, 'fridgechef_smart_kitchen_deleted_v1_guest') or '[]')
                          if e['type'] == 'shopping' and e['key'].startswith('pasta|')]
        assert marker() and [i['name'] for i in shopping(page)] == ['Garlic']
        open_tab(page, 'pantry')
        cards(page).first.get_by_text('Add missing to shopping list').click()
        page.wait_for_timeout(200)
        assert sorted(i['name'] for i in shopping(page)) == ['Garlic', 'Pasta'] and marker() == []


def test_nothing_is_added_when_everything_is_already_available():
    with app() as page:
        for name in ('Tomatoes', 'paste', 'Usturoi'):
            add_item(page, name)
        generate(page)
        cards(page).first.get_by_text('Add missing to shopping list').click()
        page.wait_for_timeout(200)
        assert shopping(page) == [] and 'already have every ingredient' in page.inner_text('#pantry-recipes-notice')


def test_cookbook_row_can_add_only_the_missing_ingredients():
    with app() as page:
        save_dish(page, 'Omelette', ['Eggs', 'Milk'])
        add_item(page, 'eggs')
        open_tab(page, 'cookbook')
        page.locator('#cookbook-list .smart-recipe').first.get_by_text('Add missing').click()
        page.wait_for_timeout(200)
        assert [i['name'] for i in shopping(page)] == ['Milk']
        assert '1 missing ingredient added' in page.inner_text('#cookbook-status')


# ---- account isolation of the new state --------------------------------------------------------------
def test_switching_account_discards_generated_recipes_and_a_late_answer():
    with app() as page:
        iso.session(page, iso.A)
        add_item(page, 'Tomatoes')
        generate(page)
        assert cards(page).count() == 1
        page.ai['mode'] = 'hold'
        generate(page)
        iso.session(page, iso.B)                         # switch while the request is pending
        assert cards(page).count() == 0 and not page.locator('#pantry-generate').is_disabled()
        try:
            page.ai['held'][0].fulfill(status=200, content_type='application/json', body=json.dumps({'dishes': [dish('A secret')]}))
        except Exception:  # the page already aborted the request
            pass
        page.wait_for_timeout(300)
        assert cards(page).count() == 0 and 'A secret' not in page.inner_text('#smart-pantry-panel')
        assert page.inner_text('#pantry-recipes-status') == ''


# ---- already signed in when the page loads ------------------------------------------------------------
def test_already_authenticated_user_restored_at_initial_page_load():
    """The app starts this session while its script is still running, so everything the start-up path
    touches (pantry matcher, generated-recipe state) must already be declared. A declaration placed after
    that call throws here and silently breaks sync for every returning signed-in user."""
    item = {'id': 'c1', 'name': 'CloudTomato', 'quantity': 3, 'unit': 'item', 'category': 'produce', 'purchasedAt': TODAY,
            'expiresAt': '', 'createdAt': '2026-06-01T00:00:00Z', 'updatedAt': '2026-06-01T00:00:00Z'}
    row = {'user_id': iso.A, 'cookbook': [{'name': 'Cloud soup', 'ingredients': ['CloudTomato', 'Salt'], 'steps': [],
                                            'saved_at': '2026-06-01T00:00:00Z'}],
           'shopping_list': [], 'deleted_items': [], 'pantry': [item], 'updated_at': '2026-06-01T00:00:00.000Z'}
    # window.FC with a signed-in user is visible to the page's own scripts, as after a restored login.
    # Supabase is blocked here, so the header container that another script expects is stubbed.
    gate = ("(() => { let fake = null; Object.defineProperty(window, 'FC', { configurable: true,"
            "get() { if (!document.body) return undefined;"
            "if (!document.querySelector('.nav-group')) { const d = document.createElement('div'); d.className = 'nav-group'; document.body.appendChild(d); }"
            "return fake; }, set(v) { fake = v; window.__fakeFC = v; } }); })();")
    restore = "window.__fakeFC.S.user = { id: '%s' }; window.__cloud.rows['%s'] = %s;" % (iso.A, iso.A, json.dumps(row))
    with app(init_script=gate + iso.MOCK + restore, install_mock=False) as page:
        page.wait_for_timeout(1200)
        assert page.errors == [], page.errors
        assert iso.A in page.evaluate('window.__cloud.writes'), 'the restored session must sync'
        open_tab(page, 'pantry')
        assert page.locator('#pantry-list .pantry-item-name').all_inner_texts() == ['CloudTomato']
        open_tab(page, 'cookbook')
        assert page.locator('#cookbook-list .match-have').inner_text() == 'In pantry: CloudTomato'
        assert page.ai['calls'] == []
        generate(page)
        assert [i['name'] for i in page.ai['calls'][0]['json']['pantry']] == ['CloudTomato']
        assert cards(page).count() == 1


# ---- request limits and the real backend ---------------------------------------------------------------
def pantry_entry(n, **changes):
    entry = {'id': 'i%d' % n, 'name': 'Item %d' % n, 'quantity': 1, 'unit': 'item', 'category': 'other', 'purchasedAt': TODAY,
             'expiresAt': '', 'createdAt': '2026-06-01T00:00:00Z', 'updatedAt': '2026-06-01T00:00:00Z'}
    entry.update(changes)
    return entry


def seed_pantry(page, entries):
    page.evaluate("v => localStorage.setItem('fridgechef_pantry_v1_guest', v)", json.dumps(entries))


@contextmanager
def real_backend(reply):
    """The real Flask app from server.py. Only client.models.generate_content (Gemini) is replaced."""
    os.environ.setdefault('GEMINI_API_KEY', 'test-key')
    sys.path.insert(0, str(ROOT))
    import server
    from werkzeug.serving import make_server

    prompts = []

    def fake_generate(**kwargs):
        prompts.append(kwargs['contents'][0])
        if reply.get('raise'):
            raise RuntimeError('model exploded')
        return SimpleNamespace(text=json.dumps(reply['data']))

    original = server.client.models.generate_content
    server.client.models.generate_content = fake_generate
    server.hits.clear()
    server.exhausted.clear()
    server.daily.update({'day': server.today(), 'count': 0})
    httpd = make_server('127.0.0.1', 0, server.app, threaded=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield 'http://127.0.0.1:%d' % httpd.server_port, prompts
    finally:
        httpd.shutdown()
        server.client.models.generate_content = original
        server.hits.clear()
        server.daily.update({'day': server.today(), 'count': 0})


def test_frontend_works_against_the_real_backend_with_only_gemini_stubbed():
    served = dish()
    for ingredient in served['ingredients']:
        ingredient['unit'] = 'g'
    reply = {'data': {'dishes': [served]}}
    with real_backend(reply) as (url, prompts):
        with app(backend=url) as page:
            # more than the backend accepts, an oversized quantity, an over-long name and an expired item
            entries = [pantry_entry(n) for n in range(104)]
            entries[0] = pantry_entry(0, name='Tomatoes', quantity=250000, expiresAt=TODAY)
            entries[1] = pantry_entry(1, name='N' * 200, expiresAt=TODAY)
            entries.append(pantry_entry(200, name='Spoiled', expiresAt=YESTERDAY))
            seed_pantry(page, entries)
            generate(page, 900)
            assert cards(page).count() == 1, page.inner_text('#pantry-recipes-status')
            sent = json.loads(prompts[0].split('AVAILABLE PANTRY ITEMS (JSON data):\n')[1].split('\n')[0])
            assert len(sent) == 100 and sent[0]['name'] == 'Tomatoes' and sent[0]['quantity'] is None
            assert len(sent[1]['name']) == 80 and 'Spoiled' not in prompts[0]
            assert 'Only the 100 that expire soonest were sent' in page.inner_text('#pantry-recipes-notice')
            cards(page).first.get_by_text('View recipe').click()
            page.wait_for_timeout(300)
            assert page.inner_text('#cook-title') == 'Tomato pasta'
            reply['raise'] = True                       # backend error message reaches the pantry panel
            page.evaluate("document.querySelector(\"[data-go='smart-kitchen']\").click()")
            page.click('[data-smart-tab=pantry]')
            page.click('#pantry-generate')
            page.wait_for_timeout(900)
            assert cards(page).count() == 0 and 'AI kitchen is busy' in page.inner_text('#pantry-recipes-status')


if __name__ == '__main__':
    failed = 0
    only = sys.argv[1] if len(sys.argv) > 1 else ''
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn) and only in name:
            try:
                fn()
                print('PASS', name, flush=True)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print('FAIL', name, '-', repr(exc)[:600], flush=True)
    sys.exit(1 if failed else 0)
