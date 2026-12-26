"""PR10 tests: the quantity-aware shopping planner in My cookbook.

Run:  python -m pytest tests/test_shopping_planner.py -q

Recipes are selected and generated through the real screen. The harness is the one from the PR3
frontend tests (local HTTP server, no AI, every off-host request blocked, mocked Supabase).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_account_isolation as iso  # noqa: E402
import test_pantry_recipes_frontend as pf  # noqa: E402
from test_pantry_ingredient_deduction import day, hold_storage_lock, ing, lot  # noqa: E402

app = pf.app
COOKBOOK, SHOPPING, PANTRY = (
    'fridgechef_cookbook_v1_guest', 'fridgechef_shopping_list_v1_guest', 'fridgechef_pantry_v1_guest')


def scoped(key, uid):
    return key.replace('_guest', '_user_' + uid)


def recipe(name, *ingredients):
    return {'name': name, 'time_minutes': 10, 'servings': 2, 'saved_at': '2026-06-01T00:00:00Z',
            'ingredients': list(ingredients), 'steps': [{'text': 'Cook.', 'timer_minutes': 0}]}


def row(item_id, name, amount='', unit='', **changes):
    entry = {'id': item_id, 'name': name, 'amount': amount, 'unit': unit, 'source': '', 'checked': False,
             'added_at': '2026-06-01T00:00:00Z', 'updated_at': '2026-06-01T00:00:00Z'}
    entry.update(changes)
    return entry


def put(page, key, value):
    page.evaluate('([k, v]) => localStorage.setItem(k, v)', [key, json.dumps(value)])


def setup(page, recipes, pantry=(), shop=(), uid=None):
    for key, value in ((COOKBOOK, recipes), (PANTRY, pantry), (SHOPPING, shop)):
        put(page, scoped(key, uid) if uid else key, list(value))
    pf.open_tab(page, 'cookbook')


def box(page, name):
    return page.get_by_role('checkbox', name='Select %s for the shopping plan' % name, exact=True)


def select(page, *names):
    pf.open_tab(page, 'cookbook')
    for name in names:
        box(page, name).check()


def generate(page):
    page.click('#plan-generate')
    page.wait_for_timeout(200)


def plan(page, *names):
    select(page, *names)
    generate(page)


def items(page, key=SHOPPING):
    """The rows a person sees: hidden records of covered recipes (amount '0') are left out."""
    return [i for i in json.loads(iso.ls(page, key) or '[]') if not (i.get('kind') == 'amount' and i['amount'] == '0')]


def amounts(page, key=SHOPPING):
    return [(i['name'], i['amount'], i['unit']) for i in items(page, key)]


def part(page, name):
    """Lines of one section of the result panel: buy, check or covered."""
    return page.locator('#plan-result [data-plan=%s] li' % name).all_inner_texts()


def result(page):
    return page.inner_text('#plan-result')


# 1
def test_one_recipe_buys_only_what_the_pantry_lacks():
    with app() as page:
        setup(page, [recipe('Cake', ing('Flour', 500, 'g'), ing('Sugar', 100, 'g'))],
              [lot('f', 'flour', 200, 'g'), lot('s', 'sugar', 500, 'g')])
        plan(page, 'Cake')
        assert amounts(page) == [('Flour', '300', 'g')]
        assert page.locator('#plan-result').is_visible() and 'Shopping list updated' in result(page)
        assert part(page, 'buy')[0].startswith('Flour: 300 g')
        assert part(page, 'covered') == ['Sugar: 100 g needed, pantry has 500 g']
        assert not page.errors


# 2
def test_recipes_sharing_an_ingredient_make_one_row():
    with app() as page:
        setup(page, [recipe('Cake', ing('Flour', 200, 'g')), recipe('Bread', ing('Flour', 300, 'g'))],
              [lot('f', 'flour', 100, 'g')])
        select(page, 'Cake', 'Bread')
        assert '2 recipes selected' in page.inner_text('#plan-count')
        generate(page)
        assert amounts(page) == [('Flour', '400', 'g')]
        assert items(page)[0]['source'] == 'Cake, Bread'


# 3
def test_aliases_are_combined():
    with app() as page:
        setup(page, [recipe('Salad', ing('Tomatoes', 200, 'g')), recipe('Sauce', ing('roșii', 300, 'g'))],
              [lot('t', 'rosie', 100, 'g')])
        plan(page, 'Salad', 'Sauce')
        assert amounts(page) == [('Tomatoes', '400', 'g')]


# 4
def test_mass_and_volume_convert_exactly():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 1, 'kg'), ing('Milk', 1, 'l'), ing('Rice', '0.1', 'kg')),
                     recipe('B', ing('Flour', 500, 'g'), ing('Milk', 250, 'ml'), ing('Rice', 200, 'g'))],
              [lot('f', 'flour', 250, 'g'), lot('m', 'milk', 500, 'ml')])
        plan(page, 'A', 'B')
        assert amounts(page) == [('Flour', '1.25', 'kg'), ('Milk', '0.75', 'l'), ('Rice', '0.3', 'kg')]


# 5
def test_pieces_and_items_are_the_same_unit():
    with app() as page:
        setup(page, [recipe('A', ing('Eggs', 4, 'pcs')), recipe('B', ing('ouă', 2, 'item'))],
              [lot('e', 'egg', 1, 'item')])
        plan(page, 'A', 'B')
        assert amounts(page) == [('Eggs', '5', 'pcs')]


# 6
def test_unsupported_units_are_never_guessed_and_stay_visible():
    with app() as page:
        setup(page, [recipe('A', ing('Pasta', 200, 'g'), ing('Milk', 1, 'cup'), ing('Oil', 1, 'tbsp')),
                     recipe('B', ing('Milk', 1, 'cup'), ing('Garlic', 2, 'cloves'))],
              [lot('p', 'pasta', 2, 'pack'), lot('m', 'milk', 1, 'l'), lot('o', 'oil', 100, 'tsp')])
        plan(page, 'A', 'B')
        assert amounts(page) == [('Pasta', '200', 'g'), ('Oil', '1', 'tbsp'), ('Milk', '1 cup + 1 cup', ''),
                                 ('Garlic', '2', 'cloves')]
        assert all(i['check'] for i in items(page))
        assert part(page, 'covered') == [] and len(part(page, 'check')) == 4
        assert '2 pack' in result(page) and '100 tsp' in result(page)
        page.click('#plan-result-view')
        assert page.locator('#shopping-list').get_by_text('Check quantity').count() == 4


# 7
def test_expired_deleted_and_invalid_pantry_records_are_ignored():
    with app() as page:
        bad = [lot('x', 'milk', 1000, 'ml', expiresAt=day(-1)), lot('d', 'milk', 1000, 'ml', deletedAt='2026-01-01T00:00:00Z'),
               lot('z', 'milk', 0, 'ml'), lot('n', 'milk', -5, 'ml'), lot('s', 'milk', 'lots', 'ml'),
               lot('', 'milk', 1000, 'ml'), lot('same', 'milk', 1000, 'ml'), lot('same', 'milk', 1000, 'ml')]
        setup(page, [recipe('A', ing('Milk', 300, 'ml'))], bad)
        plan(page, 'A')
        assert amounts(page) == [('Milk', '300', 'ml')]


# 8
def test_every_usable_lot_counts():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 300, 'g'))],
              [lot('a', 'flour', 100, 'g', expiresAt=day(0)), lot('b', 'faina', 0.1, 'kg'), lot('c', 'flour', 100, 'g')])
        plan(page, 'A')
        assert items(page) == [] and 'Nothing to add' in result(page)
        assert part(page, 'covered') == ['Flour: 300 g needed, pantry has 300 g']


# 9
def test_invalid_recipe_quantities_are_kept_for_a_manual_check():
    with app() as page:
        setup(page, [recipe('A', ing('Salt', 'to taste', ''), ing('Flour', 0, 'g'), ing('Sugar', -1, 'g'),
                            ing('Butter', '1/2', 'kg'), 'Basil')],
              [lot(n, n, 1000, 'g') for n in ('salt', 'flour', 'sugar', 'butter', 'basil')])
        plan(page, 'A')
        assert amounts(page) == [('Salt', 'to taste', ''), ('Flour', '0', 'g'), ('Sugar', '-1', 'g'),
                                 ('Butter', '1/2', 'kg'), ('Basil', '', '')]
        assert all(i['check'] for i in items(page)) and part(page, 'covered') == []


# 10
def test_existing_entries_are_never_changed():
    with app() as page:
        existing = [row('m', 'olive oil'), row('c', 'Flour', '300', 'g', checked=True, note_from_user='keep'),
                    row('u', 'sugar', '0.1', 'kg', source='A'), row('q', 'flour'), row('s', 'Salt', 'to taste', '', source='A')]
        setup(page, [recipe('A', ing('Flour', 300, 'g'), ing('Sugar', 250, 'g'), ing('Salt', 'to taste', ''))],
              shop=existing)
        plan(page, 'A')
        after = items(page)
        assert after[:5] == existing
        assert [(i['name'], i['amount'], i['unit']) for i in after[5:]] == [('Flour', '300', 'g'), ('Sugar', '150', 'g')]
        text = result(page)
        assert 'ticked' in text and 'no comparable amount' in text


def test_a_list_amount_that_already_covers_the_need_is_not_duplicated():
    with app() as page:
        existing = [row('u', 'Sugar', '1', 'kg', source='A')]
        setup(page, [recipe('A', ing('Sugar', 250, 'g'))], shop=existing)
        plan(page, 'A')
        assert items(page) == existing and 'already on your list' in result(page)


# 11
def test_generating_never_writes_the_pantry():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 500, 'g'), ing('Milk', 1, 'l'))],
              [lot('f', 'flour', 1000, 'g'), lot('m', 'milk', 200, 'ml')])
        before = iso.ls(page, PANTRY)
        page.evaluate("""() => { window.__writes = 0; const real = Storage.prototype.setItem;
            Storage.prototype.setItem = function (k, v) { if (k.indexOf('pantry') > -1) window.__writes++;
                return real.call(this, k, v); }; }""")
        plan(page, 'A')
        assert amounts(page) == [('Milk', '0.8', 'l')]
        assert iso.ls(page, PANTRY) == before and page.evaluate('window.__writes') == 0


# 12
def two_accounts(page):
    for uid, quantity in ((iso.A, 100), (iso.B, 900)):
        setup(page, [recipe('Cake', ing('Flour', 500, 'g'))], [lot('f-' + uid[0], 'flour', quantity, 'g')], uid=uid)
    setup(page, [recipe('Cake', ing('Flour', 500, 'g'))])
    iso.session(page, iso.A)


def test_accounts_and_guest_are_isolated():
    with app() as page:
        two_accounts(page)
        plan(page, 'Cake')
        iso.settle(page)
        assert amounts(page, scoped(SHOPPING, iso.A)) == [('Flour', '400', 'g')]
        assert [i['amount'] for i in page.evaluate('window.__cloud.rows')[iso.A]['shopping_list']] == ['400']
        iso.session(page, iso.B)
        assert not page.locator('#plan-result').is_visible() and page.inner_text('#plan-result') == ''
        assert not box(page, 'Cake').is_checked() and page.locator('#plan-generate').is_disabled()
        assert items(page, scoped(SHOPPING, iso.B)) == [] and items(page) == []


def test_switching_account_while_waiting_to_write_changes_nothing():
    for destinations in ([iso.B], [iso.B, iso.A]):
        with app() as page:
            two_accounts(page)
            select(page, 'Cake')
            hold_storage_lock(page)
            page.click('#plan-generate')
            for uid in destinations:
                page.evaluate("""uid => { window.FC.S.user = { id: uid };
                    window.dispatchEvent(new CustomEvent('fc:session', { detail: { user: { id: uid } } })); }""", uid)
            page.evaluate('window.__release()')
            iso.settle(page)
            assert items(page, scoped(SHOPPING, iso.A)) == [] and items(page, scoped(SHOPPING, iso.B)) == []


# 13
def test_empty_selection_and_clear():
    with app() as page:
        setup(page, [])
        assert not page.locator('#plan-bar').is_visible()
        setup(page, [recipe('A', ing('Flour', 1, 'g')), recipe('B', ing('Milk', 1, 'ml'))])
        assert page.locator('#plan-generate').is_disabled() and page.locator('#plan-clear').is_disabled()
        assert 'Select recipes' in page.inner_text('#plan-count')
        page.evaluate("document.getElementById('plan-generate').click()")
        assert items(page) == []
        select(page, 'A', 'B')
        page.click('#plan-clear')
        assert not box(page, 'A').is_checked() and not box(page, 'B').is_checked()
        assert page.locator('#plan-generate').is_disabled()


def test_recipes_without_ingredients_are_reported():
    with app() as page:
        setup(page, [recipe('Mystery')])
        plan(page, 'Mystery')
        assert items(page) == [] and 'No ingredient list: Mystery' in result(page)


def test_selection_survives_search_and_forgets_removed_recipes():
    with app() as page:
        setup(page, [recipe('Cake', ing('Flour', 1, 'g')), recipe('Soup', ing('Salt', 1, 'g'))])
        select(page, 'Cake', 'Soup')
        page.fill('#cookbook-search', 'soup')
        assert '2 recipes selected' in page.inner_text('#plan-count')
        page.fill('#cookbook-search', '')
        assert box(page, 'Cake').is_checked()
        page.locator('.smart-recipe', has_text='Cake').get_by_role('button', name='Remove').click()
        page.wait_for_timeout(150)
        assert '1 recipe selected' in page.inner_text('#plan-count')


# 14
def test_shared_pantry_stock_is_counted_once():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 150, 'g'), ing('Flour', 10, 'g')), recipe('B', ing('flour', 150, 'g'))],
              [lot('f', 'flour', 200, 'g')])
        plan(page, 'A', 'B')
        assert amounts(page) == [('Flour', '110', 'g')]


def test_generating_again_does_not_double_and_a_bigger_selection_tops_up():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 100, 'g'), ing('Milk', 1, 'cup')),
                     recipe('B', ing('Flour', 200, 'g'), ing('Milk', 2, 'cup'))])
        plan(page, 'A')
        first = items(page)
        generate(page)
        assert items(page) == first and 'Nothing to add' in result(page)
        plan(page, 'B')
        after = items(page)
        assert [i['id'] for i in after] == [i['id'] for i in first]
        assert [(i['amount'], i['unit']) for i in after] == [('300', 'g'), ('1 cup + 2 cup', '')]
        assert 'raised from 100 g' in result(page)
        assert after[0]['updated_at'] > first[0]['updated_at']
        generate(page)
        assert items(page) == after


def test_a_ticked_planner_row_stays_ticked_and_untouched():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 100, 'g'))])
        plan(page, 'A')
        page.click('[data-smart-tab=shopping]')
        page.check('#shopping-list input[type=checkbox]')
        page.wait_for_timeout(150)
        ticked = items(page)[0]
        plan(page, 'A')
        assert items(page)[0] == ticked and len(items(page)) == 2 and items(page)[1]['checked'] is False


def test_cloud_sync_keeps_ticked_twins_tops_up_in_place_and_honours_removal():
    with app() as page:
        ticked = row('c', 'Flour', '100', 'g', checked=True)
        setup(page, [recipe('A', ing('Flour', 100, 'g')), recipe('B', ing('Flour', 50, 'g'))], shop=[ticked], uid=iso.A)
        iso.session(page, iso.A)
        key = scoped(SHOPPING, iso.A)

        def cloud():
            iso.settle(page)
            return sorted((i['amount'], i['checked']) for i in page.evaluate('window.__cloud.rows')[iso.A]['shopping_list'])

        plan(page, 'A')                                  # same name, amount and unit as the ticked row
        assert cloud() == [('100', False), ('100', True)]
        plan(page, 'B')
        assert cloud() == [('100', True), ('150', False)]
        assert len(items(page, key)) == 2
        page.click('[data-smart-tab=shopping]')
        page.locator('.shopping-item:not(.done) .shopping-remove').click()
        assert cloud() == [('100', True)]
        assert [i['id'] for i in items(page, key)] == ['c']


def test_pantry_and_cookbook_are_read_at_generation_time():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 500, 'g'))], [lot('f', 'flour', 500, 'g')])
        select(page, 'A')
        put(page, PANTRY, [lot('f', 'flour', 100, 'g')])
        generate(page)
        assert amounts(page) == [('Flour', '400', 'g')]


def test_two_tabs_generating_together_add_one_row():
    with iso.two_tabs() as (first, second):
        setup(first, [recipe('A', ing('Flour', 100, 'g'))])
        for page in (first, second):
            select(page, 'A')
        hold_storage_lock(first)
        first.click('#plan-generate')
        second.click('#plan-generate')
        first.evaluate('window.__release()')
        second.wait_for_timeout(500)
        assert amounts(first) == [('Flour', '100', 'g')]


def test_a_failed_write_reports_failure():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 100, 'g'))])
        select(page, 'A')
        page.evaluate("""() => { const real = Storage.prototype.setItem;
            Storage.prototype.setItem = function (k, v) { if (k.indexOf('shopping') > -1) throw new Error('quota');
                return real.call(this, k, v); }; }""")
        generate(page)
        assert items(page) == [] and 'Nothing was added' in result(page)
        assert 'Shopping list updated' not in result(page) and page.locator('#plan-generate').is_enabled()


def test_recipe_text_is_never_treated_as_html():
    with app() as page:
        evil = '<img src=x onerror="window.__pwned=1">'
        setup(page, [recipe(evil, ing(evil, evil, evil))])
        plan(page, evil)
        page.click('#plan-result-view')
        assert page.evaluate('window.__pwned') is None and page.locator('#shopping-list img, #plan-result img').count() == 0


def test_keyboard_can_select_and_generate():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 100, 'g'))])
        box(page, 'A').focus()
        page.keyboard.press('Space')
        page.focus('#plan-generate')
        page.keyboard.press('Enter')
        page.wait_for_timeout(200)
        assert amounts(page) == [('Flour', '100', 'g')]
        assert page.evaluate('document.activeElement.id') == 'plan-result'


def test_planner_fits_small_screens_and_stays_above_the_tab_bar():
    with app() as page:
        long = 'extraordinarily long wholemeal stoneground flour name'
        setup(page, [recipe(long + str(n), ing(long, 1, 'cup'), ing('Milk', 'a generous splash to finish', ''))
                     for n in range(8)])
        for width in (320, 390, 1100):
            page.set_viewport_size({'width': width, 'height': 700})
            page.evaluate('window.scrollTo(0, 0)')
            select(page, long + '0', long + '1')
            assert page.evaluate("""() => { const b = document.getElementById('plan-generate'), r = b.getBoundingClientRect();
                return r.top >= 0 && r.bottom <= innerHeight
                    && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b; }"""), width
            generate(page)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), width
            page.click('#plan-result-view')
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), width


def test_amounts_listed_by_hand_or_for_other_recipes_are_never_subtracted():
    with app() as page:
        existing = [row('h', 'Flour', '500', 'g'), row('o', 'flour', '1', 'kg', source='Some other dish'), row('s', 'salt')]
        setup(page, [recipe('A', ing('Flour', 300, 'g'), 'Salt')], shop=existing)
        plan(page, 'A')
        assert items(page)[:3] == existing and amounts(page)[3:] == [('Flour', '300', 'g')]
        assert 'added separately' in result(page) and 'Salt' in part(page, 'check')[0]


def test_recipes_planned_one_at_a_time_add_up_and_share_the_pantry_once():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 500, 'g')), recipe('B', ing('Flour', 300, 'g'))],
              [lot('f', 'flour', 200, 'g')])
        plan(page, 'A')
        assert amounts(page) == [('Flour', '300', 'g')]
        page.click('#plan-clear')
        plan(page, 'B')
        assert amounts(page) == [('Flour', '600', 'g')]
        assert items(page)[0]['source'] == 'A, B'
        page.click('#plan-clear')
        plan(page, 'A')
        assert amounts(page) == [('Flour', '600', 'g')]


def test_a_planned_amount_is_never_lowered():
    with app() as page:
        setup(page, [recipe('A', ing('Flour', 500, 'g'))])
        plan(page, 'A')
        put(page, PANTRY, [lot('f', 'flour', 400, 'g')])
        generate(page)
        assert amounts(page) == [('Flour', '500', 'g')]


def test_recipe_card_buttons_do_not_mistake_another_recipes_planned_row_for_their_own():
    for button in ('Add ingredients', 'Add missing'):
        with app() as page:
            setup(page, [recipe('A', ing('Flour', 300, 'g')), recipe('B', ing('Flour', 300, 'g'))],
                  [lot('x', 'salt', 1, 'item')])
            plan(page, 'A')
            for name in ('A', 'B'):
                page.locator('.smart-recipe').filter(has=page.get_by_role('heading', name=name, exact=True)) \
                    .get_by_role('button', name=button, exact=True).click()
                page.wait_for_timeout(150)
            assert [(i['amount'], i['source']) for i in items(page)] == [('300', 'A'), ('300', 'B')], button
