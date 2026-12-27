"""PR10 follow-up: two devices planning at once, and two recipes needing the same amount.

Run:  python -m pytest tests/test_shopping_sync.py -q

Two "devices" are two browser contexts with separate localStorage. They share one mocked cloud row held
in Python, with the same rules as the real table: one row per user (a second insert fails with 23505) and
an update only applies when updated_at still matches. A read can be held, to force a real race.
"""
import json
import sys
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_account_isolation as iso  # noqa: E402
from test_pantry_ingredient_deduction import ing, lot  # noqa: E402

COOKBOOK, SHOPPING, PANTRY = 'cookbook', 'shopping_list', 'pantry'

SHARED = """
(() => {
  const cloud = window.__cloud = { offline: false, hold: null, inflight: 0, writes: [] };
  const client = { from() {
    const st = { op: 'select', f: {}, payload: null };
    const api = {
      select() { return api; },
      update(p) { st.op = 'update'; st.payload = p; return api; },
      insert(p) { st.op = 'insert'; st.payload = p; return api; },
      eq(k, v) { st.f[k] = v; return api; },
      async maybeSingle() {
        cloud.inflight++;
        try {
          if (st.op === 'select') {
            const data = await window.__dbRead(st.f.user_id);
            if (cloud.hold) await cloud.hold;        // the snapshot is already taken: it can go stale
            return { data, error: null };
          }
          const result = await window.__dbWrite(st.op, st.payload, st.f.updated_at || null);
          cloud.writes.push(st.op);
          return result;
        } finally { cloud.inflight--; }
      }
    };
    return api;
  } };
  window.FC = { sb: client, S: { user: null } };
})();
"""


class Db:
    def __init__(self):
        self.rows, self.log = {}, []

    def read(self, uid):
        return json.loads(json.dumps(self.rows.get(uid)))

    def write(self, op, payload, expected):
        uid = payload['user_id']
        row = self.rows.get(uid)
        if op == 'insert' and row:
            self.log.append('duplicate')
            return {'data': None, 'error': {'code': '23505', 'message': 'duplicate'}}
        if op == 'update' and (not row or row['updated_at'] != expected):
            self.log.append('stale')
            return {'data': None, 'error': None}
        self.rows[uid] = payload
        self.log.append(op)
        return {'data': {'user_id': uid}, 'error': None}


@contextmanager
def devices(count=2):
    db = Db()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        pages = []
        for _ in range(count):
            context = browser.new_context(viewport={'width': 390, 'height': 844})
            context.route('**/*', lambda r: r.continue_() if r.request.url.startswith('file:') else r.abort())
            page = context.new_page()
            page.errors = []
            page.on('pageerror', lambda e, pg=page: pg.errors.append(str(e)))
            page.expose_function('__dbRead', db.read)
            page.expose_function('__dbWrite', db.write)
            page.goto(iso.INDEX)
            page.wait_for_timeout(400)
            page.evaluate(SHARED)
            pages.append(page)
        try:
            yield (db, *pages)
            assert not [e for page in pages for e in page.errors], [page.errors for page in pages]
        finally:
            browser.close()


def key(name, uid=iso.A):
    stem = {COOKBOOK: 'cookbook', SHOPPING: 'shopping_list', PANTRY: 'pantry'}[name]
    return 'fridgechef_%s_v1_user_%s' % (stem, uid) if uid else 'fridgechef_%s_v1_guest' % stem


def recipe(name, *ingredients):
    return {'name': name, 'servings': 2, 'saved_at': '2026-06-01T00:00:00Z',
            'ingredients': list(ingredients), 'steps': [{'text': 'Cook.'}]}


def flour(name, amount=300, unit='g'):
    return recipe(name, ing('Flour', amount, unit))


RECIPES = [flour('A'), flour('B'), flour('C', 100), recipe('CupA', ing('Milk', 1, 'cup')), recipe('CupB', ing('Milk', 2, 'cup'))]


def put(page, name, value, uid=iso.A):
    page.evaluate('([k, v]) => localStorage.setItem(k, v)', [key(name, uid), json.dumps(value)])


def rows(page, uid=iso.A):
    return json.loads(iso.ls(page, key(SHOPPING, uid)) or '[]')


def cloud(db, uid=iso.A):
    return db.rows[uid]['shopping_list']


def brief(items):
    return sorted((i['name'], i['amount'], i['unit'], i['source'], i['checked']) for i in items)


def kitchen(page, tab='cookbook'):
    iso.open_kitchen(page)
    page.click('[data-smart-tab=%s]' % tab)


def sign_in(page, uid=iso.A, recipes=RECIPES, pantry=None):
    put(page, COOKBOOK, recipes, uid)
    if pantry is not None:
        put(page, PANTRY, pantry, uid)
    iso.session(page, uid)


def plan(page, *names, wait=True):
    kitchen(page)
    page.evaluate("() => document.getElementById('plan-clear').click()")
    for name in names:
        page.get_by_role('checkbox', name='Select %s for the shopping plan' % name, exact=True).check()
    page.click('#plan-generate')
    page.wait_for_timeout(200)
    if wait:
        iso.settle(page)


def card(page, name, button='Add ingredients', wait=True):
    kitchen(page)
    page.locator('.smart-recipe').filter(has=page.get_by_role('heading', name=name, exact=True)) \
        .get_by_role('button', name=button, exact=True).click()
    page.wait_for_timeout(200)
    if wait:
        iso.settle(page)


def tick(page, amount='300 g'):
    kitchen(page, 'shopping')
    page.locator('.shopping-item', has_text=amount).first.locator('input').click()
    page.wait_for_timeout(200)


def remove(page):
    kitchen(page, 'shopping')
    page.locator('.shopping-remove').first.click()
    page.wait_for_timeout(200)


def pull(page):
    """What happens when a device comes back online: read, merge, save."""
    page.evaluate("() => window.dispatchEvent(new Event('online'))")
    iso.settle(page)


def race(first, second, act_first, act_second):
    """Both devices read the same cloud row before either of them writes."""
    for page in (first, second):
        page.evaluate("() => { window.__cloud.hold = new Promise(r => { window.__release = r; }); }")
    act_first(first)
    act_second(second)
    for page in (first, second):
        page.wait_for_timeout(700)                 # past the debounce: each now holds its own snapshot
    for page in (first, second):
        page.evaluate('() => { window.__cloud.hold = null; window.__release(); }')
        iso.settle(page)


def converge(db, first, second):
    pull(first)
    pull(second)
    pull(first)
    assert brief(rows(first)) == brief(rows(second)) == brief(cloud(db))
    before = cloud(db)
    pull(second)
    assert cloud(db) == before, 'the list must stop changing'
    return brief(cloud(db))


def planned(page, *names):
    return lambda _: plan(page, *names, wait=False)


@contextmanager
def signed_in_pair(**kwargs):
    with devices() as (db, first, second):
        sign_in(first, **kwargs)
        sign_in(second, **kwargs)
        yield db, first, second


def test_two_devices_generating_the_same_ingredient_at_once_make_one_row():
    with signed_in_pair() as (db, first, second):
        race(first, second, planned(first, 'A'), planned(second, 'A'))
        assert 'stale' in db.log, db.log
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', False)]


def test_two_devices_generating_different_recipes_keep_both_requirements():
    with signed_in_pair() as (db, first, second):
        race(first, second, planned(first, 'A'), planned(second, 'B'))
        assert converge(db, first, second) == [('Flour', '600', 'g', 'A, B', False)]
        assert sorted(n['recipe'] for n in cloud(db)[0]['needs']) == ['A', 'B']


def test_first_ever_cloud_row_created_by_two_devices_at_once():
    with devices() as (db, first, second):
        for page, name in ((first, 'A'), (second, 'B')):          # each planned before it ever synced
            put(page, COOKBOOK, RECIPES, uid=None)
            plan(page, name, wait=False)
            put(page, SHOPPING, rows(page, uid=None))
            page.evaluate('k => localStorage.removeItem(k)', key(SHOPPING, None))
            page.evaluate('k => localStorage.removeItem(k)', key(COOKBOOK, None))
        assert db.rows == {}

        def join(page):
            page.evaluate("""uid => { window.FC.S.user = { id: uid };
                window.dispatchEvent(new CustomEvent('fc:session', { detail: { user: { id: uid } } })); }""", iso.A)

        race(first, second, join, join)
        assert converge(db, first, second) == [('Flour', '600', 'g', 'A, B', False)]


def test_pantry_stock_is_subtracted_once_when_plans_are_combined():
    with signed_in_pair(pantry=[lot('f', 'flour', 200, 'g')]) as (db, first, second):
        race(first, second, planned(first, 'A'), planned(second, 'B'))
        assert converge(db, first, second) == [('Flour', '400', 'g', 'A, B', False)]


def test_concurrent_changes_to_an_existing_row_keep_every_recipe():
    with signed_in_pair() as (db, first, second):
        plan(first, 'A')
        pull(second)
        race(first, second, planned(first, 'B'), planned(second, 'C'))
        assert converge(db, first, second) == [('Flour', '700', 'g', 'A, B, C', False)]


def test_concurrent_unverifiable_amounts_keep_both_lines():
    with signed_in_pair() as (db, first, second):
        race(first, second, planned(first, 'CupA'), planned(second, 'CupB'))
        assert converge(db, first, second) == [('Milk', '1 cup + 2 cup', '', 'CupA, CupB', False)]


def test_an_ordinary_top_up_is_not_inflated_by_its_own_older_copy():
    with signed_in_pair(recipes=[flour('A', 500), flour('B')]) as (db, first, second):
        plan(first, 'A')
        put(first, PANTRY, [lot('f', 'flour', 200, 'g')])
        plan(first, 'B')
        assert brief(cloud(db)) == [('Flour', '600', 'g', 'A, B', False)]
        assert converge(db, first, second) == [('Flour', '600', 'g', 'A, B', False)]


def ticked_while_the_other_plans(tick_writes_first):
    with signed_in_pair() as (db, first, second):
        plan(first, 'A')
        pull(second)
        actions = [(first, lambda p: tick(p)), (second, planned(second, 'B'))]
        if not tick_writes_first:
            actions.reverse()
        race(actions[0][0], actions[1][0], actions[0][1], actions[1][1])
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', True), ('Flour', '300', 'g', 'B', False)]


def test_a_ticked_row_stays_ticked_when_the_tick_is_saved_first():
    ticked_while_the_other_plans(True)


def test_a_ticked_row_stays_ticked_when_the_tick_is_saved_second():
    ticked_while_the_other_plans(False)


def test_unticking_still_travels_between_devices():
    with signed_in_pair() as (db, first, second):
        plan(first, 'A')
        tick(first)
        iso.settle(first)
        pull(second)
        assert rows(second)[0]['checked'] is True
        tick(second)
        iso.settle(second)
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', False)]


def test_manual_and_recipe_card_rows_are_never_folded_into_planner_rows():
    with signed_in_pair() as (db, first, second):
        iso.add_shopping(first, 'Flour')
        card(first, 'C')
        pull(second)
        race(first, second, planned(first, 'A'), planned(second, 'B'))
        assert converge(db, first, second) == [
            ('Flour', '', '', '', False), ('Flour', '100', 'g', 'C', False), ('Flour', '600', 'g', 'A, B', False)]


def test_a_removed_row_does_not_come_back_from_a_stale_device():
    with signed_in_pair() as (db, first, second):
        plan(first, 'A')
        pull(second)
        remove(first)
        iso.settle(first)
        assert converge(db, first, second) == []
        plan(second, 'A')                                    # planning again afterwards works
        assert brief(cloud(db)) == [('Flour', '300', 'g', 'A', False)]


def test_removing_never_drops_a_requirement_added_at_the_same_time():
    with signed_in_pair() as (db, first, second):
        plan(first, 'A')
        pull(second)

        def delete(page):
            remove(page)

        race(first, second, delete, planned(second, 'B'))
        result = converge(db, first, second)
        assert len(result) == 1 and 'B' in result[0][3], result


def test_planned_rows_never_cross_accounts():
    with devices() as (db, first, second):
        sign_in(first, iso.A)
        sign_in(second, iso.B)
        plan(first, 'A')
        plan(second, 'B')
        pull(first)
        pull(second)
        assert brief(cloud(db, iso.A)) == [('Flour', '300', 'g', 'A', False)]
        assert brief(cloud(db, iso.B)) == [('Flour', '300', 'g', 'B', False)]
        iso.session(first, iso.B)
        assert brief(rows(first, iso.B)) == brief(cloud(db, iso.B))
        assert brief(rows(first, iso.A)) == [('Flour', '300', 'g', 'A', False)]


# ---- recipe card buttons ---------------------------------------------------------------------------
def amounts(page):
    # the rows a person sees: hidden records of covered recipes (amount '0') are left out
    return [(i['amount'], i['source']) for i in rows(page) if not (i.get('kind') == 'amount' and i['amount'] == '0')]


def two_recipes(button):
    with signed_in_pair(pantry=[lot('s', 'salt', 1, 'item')]) as (db, first, second):
        card(first, 'A', button)
        card(first, 'B', button)
        card(first, 'A', button)
        card(first, 'B', button)
        assert amounts(first) == [('300', 'A'), ('300', 'B')]
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', False), ('Flour', '300', 'g', 'B', False)]


def test_two_recipes_each_add_their_300_g_once():
    two_recipes('Add ingredients')


def test_add_missing_counts_each_recipe_once():
    two_recipes('Add missing')


def test_add_missing_still_respects_manual_rows_and_lines_of_the_same_recipe():
    with signed_in_pair(pantry=[lot('s', 'salt', 1, 'item')],
                        recipes=[flour('A'), recipe('Twice', ing('Sugar', 5, 'g'), ing('Sugar', 5, 'g'))]) as (db, first, second):
        iso.add_shopping(first, 'Flour')
        card(first, 'A', 'Add missing')
        assert amounts(first) == [('', '')]
        card(first, 'Twice')
        card(first, 'Twice', 'Add missing')
        assert amounts(first) == [('', ''), ('5', 'Twice')]


def test_a_recipe_added_on_two_devices_at_once_stays_one_row():
    with signed_in_pair() as (db, first, second):
        race(first, second, lambda p: card(p, 'A', wait=False), lambda p: card(p, 'A', wait=False))
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', False)]


def test_removing_one_recipes_row_leaves_the_other_and_it_can_be_added_back():
    with signed_in_pair() as (db, first, second):
        card(first, 'A')
        card(first, 'B')
        remove(first)
        iso.settle(first)
        assert converge(db, first, second) == [('Flour', '300', 'g', 'B', False)]
        card(second, 'A')
        assert converge(db, first, second) == [('Flour', '300', 'g', 'A', False), ('Flour', '300', 'g', 'B', False)]


def test_rows_saved_before_this_change_keep_their_identity():
    with signed_in_pair() as (db, first, second):
        old = {'id': 'o', 'name': 'Flour', 'amount': '300', 'unit': 'g', 'source': 'A', 'checked': False,
               'added_at': '2026-06-01T00:00:00Z', 'updated_at': '2026-06-01T00:00:00Z'}
        put(first, SHOPPING, [old])
        card(first, 'A')
        assert amounts(first) == [('300', 'A')]
        card(first, 'B')
        assert amounts(first) == [('300', 'A'), ('300', 'B')]
        iso.settle(first)
        # A marker written by the previous version (text only) removes the old row, not the newer one of B.
        db.rows[iso.A]['deleted_items'].append({'type': 'shopping', 'key': 'flour|300|g', 'deleted_at': '2026-07-01T00:00:00Z'})
        db.rows[iso.A]['updated_at'] = '2099-01-01T00:00:00.000Z'
        assert converge(db, first, second) == [('Flour', '300', 'g', 'B', False)]


def test_recipe_cards_and_planner_agree_about_what_is_already_listed():
    with signed_in_pair() as (db, first, second):
        plan(first, 'A', 'B')
        card(first, 'A')
        card(first, 'B', 'Add ingredients')
        assert amounts(first) == [('600', 'A, B')]
        remove(first)
        card(first, 'A')
        card(first, 'B')
        plan(first, 'A', 'B')
        assert amounts(first) == [('300', 'A'), ('300', 'B')]


def test_a_stale_device_cannot_untick_the_split_off_remainder():
    with devices(3) as (db, first, second, third):
        for page in (first, second, third):
            sign_in(page)
        plan(first, 'A')
        pull(second)
        pull(third)
        third.evaluate("() => { window.__cloud.hold = new Promise(r => { window.__release = r; }); }")
        plan(third, 'B', wait=False)                  # raised to 600 before it has seen any tick
        third.wait_for_timeout(700)                   # its save now holds the old cloud row
        stale = rows(third)
        tick(first)
        iso.settle(first)
        pull(second)
        put(second, SHOPPING, rows(second) + stale)   # the raised copy reaches another device first
        pull(second)
        assert brief(cloud(db)) == [('Flour', '300', 'g', 'A', True), ('Flour', '300', 'g', 'B', False)]
        kitchen(second, 'shopping')
        second.locator('.shopping-item:not(.done) input').click()     # the remainder is bought too
        second.wait_for_timeout(200)
        iso.settle(second)
        third.evaluate('() => { window.__cloud.hold = null; window.__release(); }')    # now the slow one saves
        iso.settle(third)
        assert brief(cloud(db)) == [('Flour', '300', 'g', 'A', True), ('Flour', '300', 'g', 'B', True)]
