"""PR4 tests: reviewing and confirming Smart Pantry deductions on the finish screen.

Run:  python -m pytest tests/test_pantry_ingredient_deduction.py -q

Every recipe is cooked through the real cooking screen. The harness is the one from the PR3 frontend
tests (local HTTP server, no AI, every off-host request blocked, mocked Supabase).
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_account_isolation as iso  # noqa: E402
import test_pantry_recipes_frontend as pf  # noqa: E402

app = pf.app
TODAY = date.today().isoformat()
PANTRY = 'fridgechef_pantry_v1_guest'


def day(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def lot(item_id, name, quantity, unit, **changes):
    return pf.pantry_entry(0, id=item_id, name=name, quantity=quantity, unit=unit, **changes)


def ing(name, amount, unit):
    return {'name': name, 'amount': amount, 'unit': unit}


def seed(page, *lots, key=PANTRY):
    page.evaluate('([k, v]) => localStorage.setItem(k, v)', [key, json.dumps(list(lots))])


def raw(page, key=PANTRY):
    return iso.ls(page, key)


def records(page, key=PANTRY):
    return {item['id']: item for item in json.loads(raw(page, key) or '[]')}


def storage(page):
    return page.evaluate('() => JSON.stringify(Object.entries(localStorage).sort())')


def cook(page, *ingredients):
    page.evaluate("d => startCooking(d, 'home')", {
        'name': 'Test dish', 'time_minutes': 10, 'difficulty': 'easy', 'servings': 2,
        'ingredients': list(ingredients), 'steps': [{'text': 'Cook.', 'timer_minutes': 0}]})
    page.click('#next-btn')
    assert page.locator('#finish.active').count() == 1


def review(page, *ingredients):
    if ingredients:
        cook(page, *ingredients)
    page.click('#review-deductions')


def confirm(page):
    page.click('#deduct-confirm')
    page.wait_for_timeout(200)


def rows(page):
    """{ingredient: (available, to deduct, remaining, status)}"""
    table = page.locator('#deduct-panel tbody tr')
    result = {}
    for i in range(table.count()):
        cells = table.nth(i).locator('td')
        name = cells.nth(0).locator('.deduct-name').inner_text()
        result[name] = tuple(cells.nth(n).inner_text() for n in range(1, 5))
    return result


def panel(page):
    return page.inner_text('#deduct-panel')


def can_confirm(page):
    return page.locator('#deduct-confirm').is_visible()


def count_pantry_writes(page):
    page.evaluate("""() => { window.__writes = 0; const real = Storage.prototype.setItem;
        Storage.prototype.setItem = function (k, v) { if (k.indexOf('pantry') > -1) window.__writes++;
            return real.call(this, k, v); }; }""")


# 1
def test_finish_screen_offers_the_review_and_shows_nothing_until_asked():
    with app() as page:
        seed(page, lot('f', 'flour', 1000, 'g'))
        before = raw(page)
        cook(page, ing('Flour', 200, 'g'))
        assert page.locator('#review-deductions').is_visible()
        assert page.locator('#review-deductions').inner_text().endswith('Review pantry deductions')
        assert not page.locator('#deduct-panel').is_visible()
        assert raw(page) == before


# 2
def test_opening_the_review_is_read_only_and_shows_the_plan():
    with app() as page:
        seed(page, lot('f', 'flour', 1000, 'g'))
        cook(page, ing('Flour', 200, 'g'))
        before = storage(page)
        count_pantry_writes(page)
        review(page)
        assert rows(page) == {'Flour': ('1,000 g', '200 g', '800 g', 'Ready to deduct')}
        assert '1 ingredient will be deducted' in panel(page)
        assert can_confirm(page) and page.locator('#deduct-cancel').is_visible()
        assert storage(page) == before and page.evaluate('window.__writes') == 0


# 3
def test_cancel_leaves_the_pantry_byte_for_byte_unchanged():
    with app() as page:
        seed(page, lot('f', 'flour', 1000, 'g'), lot('m', 'milk', 1, 'l'))
        before = raw(page)
        review(page, ing('Flour', 200, 'g'), ing('Milk', 100, 'ml'))
        count_pantry_writes(page)
        page.click('#deduct-cancel')
        assert not page.locator('#deduct-panel').is_visible() and panel_is_empty(page)
        assert raw(page) == before and page.evaluate('window.__writes') == 0
        review(page)                                        # cancelling does not use up the session
        assert can_confirm(page)


def panel_is_empty(page):
    return page.evaluate("document.getElementById('deduct-panel').textContent") == ''


# 4
def test_confirm_deducts_exact_amounts_and_keeps_all_other_data():
    with app() as page:
        flour = lot('f', 'flour', 0.3, 'kg', category='pantry', expiresAt=day(30), brand='Moara')
        rice = lot('r', 'rice', 500, 'g')
        seed(page, flour, rice)
        seed(page, {'id': 's1', 'name': 'salt', 'checked': False}, key=pf.SHOPPING)
        cook(page, ing('Flour', 100, 'g'))
        recipe = page.evaluate('JSON.stringify(currentDish.ingredients)')
        review(page)
        confirm(page)
        after = records(page)
        assert after['f']['quantity'] == 0.2 and after['r'] == rice
        changed = {k for k in set(after['f']) | set(flour) if after['f'].get(k) != flour.get(k)}
        assert changed == {'quantity', 'updatedAt'}, changed
        assert after['f']['updatedAt'] > flour['updatedAt']
        text = panel(page)
        assert 'Pantry updated' in text and 'Flour: deducted 100 g, 200 g left' in text
        assert not can_confirm(page) and page.locator('#review-deductions').is_disabled()
        assert page.evaluate('JSON.stringify(currentDish.ingredients)') == recipe
        assert json.loads(raw(page, pf.SHOPPING)) == [{'id': 's1', 'name': 'salt', 'checked': False}]


# 5
def test_partial_consumption_updates_quantity_and_wins_over_a_future_stamp():
    with app() as page:
        seed(page, lot('e', 'eggs', 6, 'item', updatedAt='2099-01-01T00:00:00.000Z'))
        review(page, ing('Eggs', 2, 'pcs'))
        confirm(page)
        egg = records(page)['e']
        assert egg['quantity'] == 4 and not egg.get('deletedAt')
        assert egg['updatedAt'] == '2099-01-01T00:00:00.001Z'    # the cloud merge keeps the newer stamp
        pf.open_tab(page, 'pantry')
        assert page.locator('#pantry-list .pantry-item-quantity').inner_text() == '4 item'


# 6
def test_full_consumption_soft_deletes_and_refreshes_counters_and_cookbook():
    with app() as page:
        pf.save_dish(page, 'Omelette', ['Eggs'])
        seed(page, lot('e', 'eggs', 2, 'item'))
        review(page, ing('Eggs', 2, 'pcs'))
        assert rows(page)['Eggs'] == ('2 pcs', '2 pcs', '0 pcs', 'Ready to deduct')
        assert 'will be removed' in panel(page)
        confirm(page)
        egg = records(page)['e']
        assert egg['deletedAt'] == egg['updatedAt'] and egg['quantity'] == 2
        assert page.evaluate("document.getElementById('smart-pantry-total').textContent") == '0 items'
        assert 'removed from pantry' in panel(page)
        pf.open_tab(page, 'pantry')
        assert page.locator('#pantry-list .pantry-item').count() == 0
        pf.open_tab(page, 'cookbook')
        assert page.locator('#cookbook-list .match-have').count() == 0


# 7
def test_quantities_never_go_negative_even_when_an_ingredient_is_listed_twice():
    with app() as page:
        seed(page, lot('f', 'flour', 100, 'g'))
        before = raw(page)
        review(page, ing('Flour', 80, 'g'), ing('flour', 80, 'g'))
        assert rows(page) == {'Flour': ('100 g', '—', '100 g', 'Insufficient quantity')}
        assert 'Recipe needs 160 g' in panel(page)
        assert not can_confirm(page) and raw(page) == before
        review(page, ing('Flour', 60, 'g'), ing('flour', 0.04, 'kg'))
        confirm(page)
        assert records(page)['f']['deletedAt'] and records(page)['f']['quantity'] == 100


# 8
def test_english_and_romanian_aliases_match_without_fuzziness():
    with app() as page:
        seed(page, lot('t', 'roșii', 500, 'g'), lot('e', 'ouă', 6, 'item'), lot('m', 'milk chocolate', 200, 'g'))
        review(page, ing('Tomatoes', 200, 'g'), ing('eggs', 2, 'pcs'), ing('milk', 50, 'g'))
        assert [r[3] for r in rows(page).values()] == ['Ready to deduct', 'Ready to deduct', 'Not found in pantry']
        assert 'roșii' in panel(page)                        # the person sees which pantry entry matched
        confirm(page)
        after = records(page)
        assert (after['t']['quantity'], after['e']['quantity'], after['m']['quantity']) == (300, 4, 200)


def converts(pantry_quantity, pantry_unit, amount, recipe_unit, expected):
    with app() as page:
        seed(page, lot('x', 'sugar', pantry_quantity, pantry_unit))
        review(page, ing('Sugar', amount, recipe_unit))
        confirm(page)
        assert records(page)['x']['quantity'] == expected
        assert records(page)['x']['unit'] == pantry_unit


# 9
def test_grams_and_kilograms_convert_both_ways():
    converts(1.5, 'kg', 250, 'g', 1.25)
    converts(900, 'g', 0.25, 'kg', 650)


# 10
def test_millilitres_and_litres_convert_both_ways():
    converts(1, 'l', 330, 'ml', 0.67)
    converts(1000, 'ml', '0.5', 'l', 500)


# 11
def test_pieces_and_items_convert():
    converts(5, 'item', 2, 'pcs', 3)


# 12
def test_unsupported_units_are_shown_and_never_guessed():
    with app() as page:
        seed(page, lot('a', 'flour', 500, 'g'), lot('b', 'oil', 5, 'tsp'), lot('c', 'rice', 3, 'cup'),
             lot('d', 'pasta', 2, 'pack'), lot('e', 'sugar', 500, 'g'), lot('f', 'tomato', 4, 'item'))
        before = raw(page)
        review(page, ing('Flour', 100, 'ml'), ing('Oil', 1, 'tbsp'), ing('Rice', 1, 'cup'),
               ing('Pasta', 200, 'g'), ing('Sugar', 2, ''), ing('Tomatoes', 200, 'g'))
        assert [r[3] for r in rows(page).values()] == ['Unsupported unit'] * 6
        assert rows(page)['Tomatoes'][0] == '4 item'
        assert 'Nothing can be deducted' in panel(page)
        assert not can_confirm(page) and raw(page) == before


# 13
def test_insufficient_stock_is_excluded_while_the_rest_is_deducted():
    with app() as page:
        butter = lot('b', 'butter', 50, 'g')
        seed(page, butter, lot('f', 'flour', 500, 'g'))
        review(page, ing('Butter', 100, 'g'), ing('Flour', 100, 'g'))
        assert rows(page)['Butter'] == ('50 g', '—', '50 g', 'Insufficient quantity')
        confirm(page)
        assert records(page)['b'] == butter and records(page)['f']['quantity'] == 400


# 14
def test_expired_deleted_and_invalid_records_are_ignored():
    with app() as page:
        bad = [lot('x', 'milk', 1000, 'ml', expiresAt=day(-1)), lot('d', 'milk', 1000, 'ml', deletedAt='2026-01-01T00:00:00Z'),
               lot('z', 'milk', 0, 'ml'), lot('n', 'milk', -5, 'ml'), lot('s', 'milk', 'lots', 'ml')]
        seed(page, *bad)
        before = raw(page)
        review(page, ing('Milk', 100, 'ml'))
        assert rows(page)['Milk'] == ('—', '—', '—', 'Not found in pantry')
        assert raw(page) == before
        page.click('#deduct-cancel')
        seed(page, *bad, lot('ok', 'milk', 300, 'ml', expiresAt=TODAY))
        review(page)
        assert rows(page)['Milk'] == ('300 ml', '100 ml', '200 ml', 'Ready to deduct')
        confirm(page)
        after = records(page)
        assert after['ok']['quantity'] == 200 and [after[i['id']] for i in bad] == bad


# 15
def test_lots_are_used_by_expiry_then_oldest_purchase():
    with app() as page:
        seed(page,
             lot('undated_new', 'yogurt', 100, 'g', purchasedAt=day(-1)),
             lot('later', 'yogurt', 100, 'g', expiresAt=day(20), purchasedAt=day(-9)),
             lot('soon_new', 'iaurt', 100, 'g', expiresAt=day(2), purchasedAt=day(-1)),
             lot('soon_old', 'yogurt', 100, 'g', expiresAt=day(2), purchasedAt=day(-5)),
             lot('undated_old', 'yogurt', 100, 'g', purchasedAt=day(-8)))
        review(page, ing('Yogurt', 350, 'g'))
        assert rows(page)['Yogurt'] == ('500 g', '350 g', '150 g', 'Ready to deduct')
        confirm(page)
        after = records(page)
        assert [bool(after[i].get('deletedAt')) for i in ('soon_old', 'soon_new', 'later')] == [True, True, True]
        assert after['undated_old']['quantity'] == 50 and not after['undated_old'].get('deletedAt')
        assert after['undated_new']['quantity'] == 100 and after['undated_new']['updatedAt'] == '2026-06-01T00:00:00Z'


# 16
def test_missing_or_invalid_recipe_amounts_deduct_nothing():
    with app() as page:
        names = ['flour', 'sugar', 'salt', 'rice', 'oil', 'milk', 'butter', 'pasta', 'bread']
        amounts = ['to taste', '', 0, -5, '1/2', '2-3', '1,5', None, True]
        seed(page, *[lot(n, n, 1000, 'g') for n in names], lot('c', 'corn', 100, 'g'))
        before = raw(page)
        review(page, *[ing(n, a, 'g') for n, a in zip(names, amounts)], 'Corn')
        assert [r[3] for r in rows(page).values()] == ['Invalid recipe amount'] * 10
        assert not can_confirm(page) and raw(page) == before
        cook(page)
        review(page)
        assert 'no ingredient list' in panel(page) and not can_confirm(page) and raw(page) == before


# 17
def test_a_stale_preview_deducts_nothing_and_needs_a_new_confirmation():
    changes = [
        lambda: [lot('f', 'flour', 900, 'g', updatedAt='2026-07-01T00:00:00Z')],          # quantity edited
        lambda: [lot('f', 'flour', 1000, 'g'), lot('g', 'flour', 50, 'g', expiresAt=day(1))],   # new lot first in line
        lambda: [lot('f', 'flour', 1000, 'g', expiresAt=day(-1))],                        # expired meanwhile
        lambda: [lot('f', 'flour', 1000, 'g', deletedAt='2026-07-01T00:00:00Z')],         # deleted meanwhile
    ]
    with app() as page:
        for change in changes:
            seed(page, lot('f', 'flour', 1000, 'g'))
            review(page, ing('Flour', 200, 'g'))
            seed(page, *change())
            before = raw(page)
            page.click('#deduct-confirm')
            page.wait_for_timeout(100)
            assert raw(page) == before
            assert 'Your pantry changed' in panel(page) and 'nothing was deducted' in panel(page)
            assert 'Pantry updated' not in panel(page)
            if can_confirm(page):                             # a double-click must not accept unread numbers
                assert page.locator('#deduct-confirm').is_disabled()
        seed(page, lot('f', 'flour', 1000, 'g'))
        review(page, ing('Flour', 200, 'g'))
        seed(page, lot('f', 'flour', 900, 'g'))
        confirm(page)
        assert rows(page)['Flour'] == ('900 g', '200 g', '700 g', 'Ready to deduct')
        confirm(page)                                         # waits until the button is re-armed
        assert records(page)['f']['quantity'] == 700


def test_unrelated_pantry_changes_and_key_order_do_not_make_a_preview_stale():
    with app() as page:
        flour = lot('f', 'flour', 1000, 'g')
        seed(page, flour)
        review(page, ing('Flour', 200, 'g'))
        seed(page, lot('a', 'apple', 3, 'item'), dict(reversed(list(flour.items()))))
        confirm(page)
        assert records(page)['f']['quantity'] == 800 and records(page)['a']['quantity'] == 3


# 18
def signed_in_review(page):
    """Accounts A and B each have flour; A has the review open."""
    for uid, quantity in ((iso.A, 1000), (iso.B, 700)):
        seed(page, lot('f-' + uid[0], 'flour', quantity, 'g'), key='fridgechef_pantry_v1_user_' + uid)
    iso.session(page, iso.A)
    review(page, ing('Flour', 200, 'g'))
    assert rows(page)['Flour'][0] == '1,000 g'


def quantities(page):
    return tuple(records(page, 'fridgechef_pantry_v1_user_' + uid)['f-' + uid[0]]['quantity'] for uid in (iso.A, iso.B))


def test_switching_account_discards_the_review_and_changes_neither_account():
    with app() as page:
        signed_in_review(page)
        iso.session(page, iso.B)
        assert not page.locator('#deduct-panel').is_visible() and panel_is_empty(page)
        assert page.locator('#review-deductions').is_disabled()
        assert 'cook again' in page.locator('#review-deductions').inner_text()
        assert quantities(page) == (1000, 700)
        cook(page, ing('Flour', 200, 'g'))                    # B's own cooking session works
        review(page)
        assert rows(page)['Flour'][0] == '700 g'


def hold_storage_lock(page):
    page.evaluate("""() => new Promise(started => { navigator.locks.request('fridgechef-smart-kitchen-storage',
        () => new Promise(release => { window.__release = release; started(); })); })""")


def test_switching_account_while_a_confirmation_is_waiting_fails_safely():
    for destinations in ([iso.B], [iso.B, iso.A], [None]):
        with app() as page:
            signed_in_review(page)
            hold_storage_lock(page)
            page.click('#deduct-confirm')
            for uid in destinations:
                page.evaluate("""uid => { const u = uid ? { id: uid } : null; window.FC.S.user = u;
                    window.dispatchEvent(new CustomEvent('fc:session', { detail: { user: u } })); }""", uid)
            page.evaluate('window.__release()')
            iso.settle(page)
            assert quantities(page) == (1000, 700), destinations
            assert 'Pantry updated' not in panel(page) and panel_is_empty(page)


def test_confirmed_deduction_reaches_only_the_active_accounts_cloud_row():
    with app() as page:
        signed_in_review(page)
        confirm(page)
        iso.settle(page)
        assert quantities(page) == (800, 700)
        cloud = page.evaluate('window.__cloud.rows')
        assert [i['quantity'] for i in cloud[iso.A]['pantry']] == [800]
        assert iso.B not in cloud
        iso.session(page, iso.B)                              # the success panel holds A's data: it goes too
        assert panel_is_empty(page)


# 19
def test_one_cooking_session_is_deducted_only_once():
    with app() as page:
        seed(page, lot('f', 'flour', 1000, 'g'))
        review(page, ing('Flour', 200, 'g'))
        page.evaluate("() => { const b = document.getElementById('deduct-confirm'); b.click(); b.click(); b.click(); }")
        page.wait_for_timeout(300)
        assert records(page)['f']['quantity'] == 800
        assert page.locator('#review-deductions').is_disabled()
        page.evaluate("document.getElementById('review-deductions').click()")
        page.evaluate("showFinish()")
        assert page.locator('#review-deductions').is_disabled()
        review(page, ing('Flour', 200, 'g'))                  # cooking the same recipe again is a new session
        page.locator('#deduct-confirm').dblclick()
        page.wait_for_timeout(300)
        assert records(page)['f']['quantity'] == 600


# 20
def test_a_failed_write_reports_failure_and_can_be_retried():
    with app() as page:
        seed(page, lot('f', 'flour', 1000, 'g'))
        before = raw(page)
        review(page, ing('Flour', 200, 'g'))
        page.evaluate("""() => { window.__real = Storage.prototype.setItem;
            Storage.prototype.setItem = function (k, v) { if (k.indexOf('pantry') > -1) throw new Error('quota');
                return window.__real.call(this, k, v); }; }""")
        confirm(page)
        assert raw(page) == before
        assert 'Nothing was deducted' in panel(page) and 'Pantry updated' not in panel(page)
        assert page.locator('#review-deductions').is_enabled() and page.locator('#deduct-confirm').is_enabled()
        page.evaluate('() => { Storage.prototype.setItem = window.__real; }')
        confirm(page)
        assert records(page)['f']['quantity'] == 800


# 21 (the three existing suites are the main check and run unchanged)
def test_existing_finish_actions_and_pantry_editing_still_work():
    with app() as page:
        pf.add_item(page, 'Tomatoes')
        item_id = next(iter(records(page)))
        pf.open_tab(page, 'pantry')
        page.click('#pantry-list [aria-label="Edit Tomatoes"]')        # an edit is left open while cooking
        review(page, ing('Tomatoes', 2, 'pcs'), ing('Garlic', 1, 'pcs'))
        page.click('#save-finish-recipe')
        page.click('#add-finish-shopping')
        page.wait_for_timeout(200)
        assert [i['name'] for i in pf.shopping(page)] == ['Tomatoes', 'Garlic']
        shopping = raw(page, pf.SHOPPING)
        confirm(page)
        assert records(page)[item_id]['deletedAt'] and raw(page, pf.SHOPPING) == shopping
        pf.open_tab(page, 'pantry')                           # the open form must not be able to restore old stock
        assert page.input_value('#pantry-name') == '' and page.locator('#pantry-save').inner_text() == 'Add ingredient'


def test_the_review_fits_small_screens():
    with app() as page:
        seed(page, lot('f', 'extraordinarily long wholemeal stoneground flour name', 1000, 'g'), lot('p', 'pasta', 2, 'pack'))
        review(page, ing('extraordinarily long wholemeal stoneground flour name', 200, 'g'), ing('Pasta', 100, 'g'))
        for width in (320, 390, 1100):
            page.set_viewport_size({'width': width, 'height': 800})
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), width
            assert page.locator('#deduct-confirm').is_visible() and page.locator('#deduct-cancel').is_visible()


def test_each_entry_share_is_written_in_the_recipe_unit():
    with app() as page:
        seed(page, lot('a', 'flour', 0.1, 'kg', expiresAt=day(2)), lot('b', 'flour', 500, 'g'))
        review(page, ing('Flour', 250, 'g'))
        text = panel(page)
        assert '100 g from flour' in text and '150 g from flour' in text, text


def test_two_tabs_confirming_together_deduct_only_once():
    with iso.two_tabs() as (first, second):
        seed(first, lot('f', 'flour', 1000, 'g'))
        for page in (first, second):
            review(page, ing('Flour', 200, 'g'))
        hold_storage_lock(first)
        first.click('#deduct-confirm')
        second.click('#deduct-confirm')
        first.evaluate('window.__release()')
        second.wait_for_timeout(500)
        assert records(first)['f']['quantity'] == 800
        assert 'Pantry updated' in panel(first)
        assert 'nothing was deducted' in panel(second) and 'Pantry updated' not in panel(second)

def test_stale_pantry_edit_in_another_tab_cannot_restore_partially_or_fully_deducted_stock():
    # The second tab opens the edit form before the first tab deducts. Submitting the stale form
    # must neither restore the old partial quantity nor remove a full-consumption tombstone.
    scenarios = ((1000, 200, 800, False), (200, 200, 200, True))
    for initial, consumed, expected_quantity, should_be_deleted in scenarios:
        with iso.two_tabs() as (cooking, editing):
            # Create the entry through the real pantry form so the edit tab has a rendered row.
            pf.open_tab(editing, 'pantry')
            editing.fill('#pantry-name', 'Flour')
            editing.fill('#pantry-quantity', str(initial))
            editing.select_option('#pantry-unit', 'g')
            editing.fill('#pantry-purchased', pf.TODAY)
            editing.fill('#pantry-expires', '')
            editing.click('#pantry-save')
            editing.wait_for_timeout(150)
            flour = next(iter(records(editing).values()))
            item_id = flour['id']
            seed(cooking, flour)
            assert records(cooking)[item_id] == flour
            editing.click('#pantry-list [aria-label="Edit Flour"]')
            assert editing.input_value('#pantry-quantity') == str(initial)

            review(cooking, ing('Flour', consumed, 'g'))
            confirm(cooking)
            after_deduction = records(cooking)[item_id]
            assert after_deduction['quantity'] == expected_quantity
            assert bool(after_deduction.get('deletedAt')) is should_be_deleted

            # This is the dangerous save: the form still contains the original quantity.
            editing.click('#pantry-save')
            editing.wait_for_timeout(150)

            after_stale_save = records(editing)[item_id]
            assert after_stale_save == after_deduction
            assert bool(after_stale_save.get('deletedAt')) is should_be_deleted
            assert editing.input_value('#pantry-name') == ''
            assert editing.locator('#pantry-save').inner_text() == 'Add ingredient'
            assert 'changed in another tab' in editing.inner_text('#pantry-status').lower()

