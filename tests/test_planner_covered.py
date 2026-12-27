"""PR10 follow-up: a recipe the pantry fully covers is still recorded, hidden, for later merges.

Run:  python -m pytest tests/test_planner_covered.py -q

Uses the two-device harness from the sync tests. A hidden record is a planner row whose amount is '0'.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_account_isolation as iso  # noqa: E402
from test_pantry_ingredient_deduction import lot  # noqa: E402
from test_shopping_sync import (  # noqa: E402
    PANTRY, SHOPPING, brief, card, cloud, converge, devices, flour, key, kitchen, plan, planned, pull, put, race,
    remove, rows, sign_in, signed_in_pair, tick)

G = 1_000_000  # one gram in the app's exact base units
BIG, SMALL = flour('Big', 600), flour('Small', 300)
STOCK = [lot('f', 'flour', 500, 'g')]


def hidden(items):
    return [i for i in items if i.get('kind') == 'amount' and i['amount'] == '0']


def needs(row):
    return sorted(n['recipe'] for n in row['needs'])


def raw(db, uid=iso.A):
    return db.rows[uid]['shopping_list']


def seen_list(page):
    """What the person sees on the shopping tab: (number of rows, text of the list, home counter)."""
    kitchen(page, 'shopping')
    return (page.locator('#shopping-list .shopping-item').count(), page.inner_text('#shopping-list'),
            page.evaluate("document.getElementById('smart-shopping-total').textContent"))


def spec_case(first_recipe, second_recipe):
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        pantry_before = db.rows[iso.A]['pantry']
        race(first, second, planned(first, first_recipe), planned(second, second_recipe))
        assert converge(db, first, second) == [('Flour', '400', 'g', 'Big, Small', False)]
        assert len(raw(db)) == 1 and needs(raw(db)[0]) == ['Big', 'Small']
        assert raw(db)[0]['stockOffset'] == 500 * G
        assert db.rows[iso.A]['pantry'] == pantry_before


def test_covered_plan_counts_when_the_short_plan_saves_first():
    spec_case('Big', 'Small')


def test_covered_plan_counts_when_the_covered_plan_saves_first():
    spec_case('Small', 'Big')


def test_covered_plan_counts_when_a_device_syncs_long_after():
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        plan(second, 'Small')
        plan(first, 'Big')                                   # has not pulled: merges while saving
        assert converge(db, first, second) == [('Flour', '400', 'g', 'Big, Small', False)]


def test_a_hidden_record_is_synced_but_never_shown_or_counted():
    with signed_in_pair(recipes=[SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Small')
        [record] = raw(db)
        assert (record['amount'], record['stockOffset'], needs(record)) == ('0', 500 * G, ['Small'])
        pull(second)
        for page in (first, second):
            count, text, total = seen_list(page)
            assert count == 0 and '0 g' not in text and total.startswith('0 ')
        assert db.rows[iso.A]['pantry'][0]['quantity'] == 500


def test_repeating_a_recipe_keeps_one_unchanged_record():
    with signed_in_pair(recipes=[SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Small')
        once = raw(db)
        plan(first, 'Small')
        pull(second)
        plan(second, 'Small')
        converge(db, first, second)
        assert raw(db) == once and len(once) == 1


def test_a_hidden_record_becomes_visible_and_keeps_its_history():
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Small')
        [before] = raw(db)
        plan(first, 'Big')
        [after] = raw(db)
        assert (after['id'], after['amount'], needs(after)) == (before['id'], '400', ['Big', 'Small'])
        assert before['v'] in after['seen']
        said = first.inner_text('#plan-result')
        assert '400 g added' in said and 'raised from' not in said, said
        assert seen_list(first)[0] == 1


def test_a_smaller_pantry_turns_a_hidden_record_into_a_purchase():
    with signed_in_pair(recipes=[SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Small')
        put(first, PANTRY, [lot('f', 'flour', 100, 'g', updatedAt='2026-07-01T00:00:00Z')])
        plan(first, 'Small')
        [after] = raw(db)
        assert (after['amount'], after['stockOffset']) == ('200', 100 * G)


def test_different_pantry_snapshots_use_the_lowest_stock():
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        put(second, PANTRY, [lot('f', 'flour', 300, 'g')])          # this device still sees less
        race(first, second, planned(first, 'Big'), planned(second, 'Small'))
        pull(first)
        pull(second)
        [row] = raw(db)
        assert (row['amount'], row['stockOffset']) == ('600', 300 * G)


def old_row(recipe, amount, need, **extra):
    """A planner row as saved before stockOffset existed."""
    return {'id': recipe, 'v': recipe, 'seen': [], 'name': 'Flour', 'amount': amount, 'unit': 'g', 'kind': 'amount',
            'planned': True, 'checked': False, 'recipes': [recipe], 'source': recipe,
            'needs': [{'recipe': recipe, 'amount': need, 'unit': 'g'}],
            'added_at': '2026-06-01T00:00:00Z', 'updated_at': '2026-06-01T00:00:00Z', **extra}


def test_rows_without_a_stock_figure_still_merge_by_inference():
    with signed_in_pair(recipes=[SMALL], pantry=STOCK) as (db, first, second):
        put(first, SHOPPING, [old_row('Big', '100', '600')])
        pull(first)
        plan(second, 'Small')                                        # new record, stock 500
        assert converge(db, first, second) == [('Flour', '400', 'g', 'Big, Small', False)]
    with signed_in_pair() as (db, first, second):
        put(first, SHOPPING, [old_row('A', '100', '600')])
        put(second, SHOPPING, [old_row('B', '200', '300')])
        assert converge(db, first, second) == [('Flour', '800', 'g', 'A, B', False)]   # 900 - min(500, 100)


def test_recipe_card_buttons_ignore_hidden_records():
    for button in ('Add ingredients', 'Add missing'):
        with signed_in_pair(recipes=[SMALL], pantry=STOCK) as (db, first, second):
            plan(first, 'Small')
            if button == 'Add missing':                  # flour has to be missing for this button to add it
                put(first, PANTRY, [lot('s', 'salt', 1, 'item')])
                put(first, PANTRY, [lot('s', 'salt', 1, 'item'),
                                    lot('f', 'flour', 500, 'g', deletedAt='2026-07-01T00:00:00Z')])
            card(first, 'Small', button)
            assert [(i['amount'], i['source']) for i in rows(first) if i not in hidden(rows(first))] == [('300', 'Small')]


def test_a_requirement_covered_by_a_card_row_is_recorded_without_doubling():
    recipes = [flour('A'), flour('B')]
    with signed_in_pair(recipes=recipes) as (db, first, second):
        card(first, 'A')
        pull(second)
        race(first, second, planned(first, 'A'), planned(second, 'B'))
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', False), ('Flour', '300', 'g', 'A, B', False)]


def test_a_covered_requirement_survives_a_tick_made_elsewhere():
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Big')                                   # 100 g to buy, 500 g from the pantry
        pull(second)
        race(first, second, lambda p: tick(p, '100 g'), planned(second, 'Small'))
        assert converge(db, first, second) == [('Flour', '100', 'g', 'Big', True), ('Flour', '300', 'g', 'Small', False)]
        [rest] = [i for i in raw(db) if not i['checked']]
        assert rest['stockOffset'] == 0                      # the ticked recipe's share of the pantry is not reused


def test_the_person_can_stop_counting_hidden_recipes():
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Small')
        pull(second)
        kitchen(second, 'shopping')
        assert 'Small' in second.inner_text('#plan-covered')
        second.click('#plan-forget')
        second.wait_for_timeout(200)
        iso.settle(second)
        assert converge(db, first, second) == [] and not second.locator('#plan-covered').is_visible()
        plan(first, 'Big')
        assert brief(cloud(db)) == [('Flour', '100', 'g', 'Big', False)]


def test_the_result_says_when_an_earlier_plan_is_counted():
    with signed_in_pair(recipes=[BIG, SMALL], pantry=STOCK) as (db, first, second):
        plan(first, 'Small')
        plan(first, 'Big')
        kitchen(first)
        assert 'also counts Small' in first.inner_text('#plan-result')


def test_hidden_records_stay_with_their_account_or_guest():
    with devices() as (db, first, second):
        put(first, PANTRY, STOCK, uid=None)
        put(first, 'cookbook', [SMALL], uid=None)
        plan(first, 'Small', wait=False)                     # guest
        assert len(hidden(rows(first, uid=None))) == 1 and seen_list(first)[0] == 0
        sign_in(second, iso.B, recipes=[SMALL], pantry=STOCK)
        sign_in(first, iso.A, recipes=[SMALL], pantry=STOCK)
        plan(second, 'Small')
        assert rows(first) == [] and len(hidden(raw(db, iso.B))) == 1 and hidden(raw(db, iso.A)) == []
