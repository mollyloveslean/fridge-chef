"""Smart Kitchen account-isolation tests (browser, mocked Supabase).

Run:  pip install playwright pytest && playwright install chromium
      python -m pytest tests/test_account_isolation.py -q     (or: python tests/test_account_isolation.py)

index.html is opened from disk with every network request blocked. A small in-page mock replaces
window.FC.sb (the Supabase client) and implements just the smart_kitchen_data calls the app uses,
including optimistic concurrency, an offline switch and per-user gates to hold a response.
Nothing here touches production credentials or data.
"""
import json
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from playwright.sync_api import sync_playwright

INDEX = (Path(__file__).resolve().parent.parent / 'index.html').as_uri()
A = 'aaaaaaaa-0000-4000-8000-00000000000a'
B = 'bbbbbbbb-0000-4000-8000-00000000000b'
TODAY = date.today().isoformat()

MOCK = """
(() => {
  const cloud = window.__cloud = { rows: {}, offline: false, gates: {}, inflight: 0, writes: [] };
  const clone = v => JSON.parse(JSON.stringify(v));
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
          if (cloud.offline) return { data: null, error: { message: 'offline' } };
          const uid = st.f.user_id;
          if (st.op === 'select') {
            if (cloud.gates[uid]) await cloud.gates[uid];
            const row = cloud.rows[uid];
            return { data: row ? clone(row) : null, error: null };
          }
          if (st.op === 'insert') {
            if (cloud.rows[st.payload.user_id]) return { data: null, error: { code: '23505', message: 'duplicate' } };
            cloud.rows[st.payload.user_id] = clone(st.payload); cloud.writes.push(st.payload.user_id);
            return { data: { user_id: st.payload.user_id }, error: null };
          }
          const row = cloud.rows[uid];
          if (!row || row.updated_at !== st.f.updated_at) return { data: null, error: null };
          cloud.rows[uid] = clone(st.payload); cloud.writes.push(uid);
          return { data: { user_id: uid }, error: null };
        } finally { cloud.inflight--; }
      }
    };
    return api;
  } };
  window.FC = { sb: client, S: { user: null } };
})();
"""


@contextmanager
def app(init_script=None, install_mock=True):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.errors = []
        page.on('pageerror', lambda e: page.errors.append(str(e)))
        page.route('**/*', lambda r: r.continue_() if r.request.url.startswith('file:') else r.abort())
        if init_script:
            page.add_init_script(init_script)
        page.goto(INDEX)
        page.wait_for_timeout(400)
        if install_mock:
            page.evaluate(MOCK)
        try:
            yield page
            assert not page.errors, page.errors
        finally:
            browser.close()


def settle(page, debounce=True):
    """Wait for the app's debounced save (500 ms) and for the mocked cloud to go quiet."""
    if debounce:
        page.wait_for_timeout(600)
    stable = 0
    for _ in range(25):
        page.wait_for_timeout(100)
        busy = page.evaluate('window.__cloud.inflight + "/" + window.__cloud.writes.length')
        stable = stable + 1 if busy == getattr(page, 'last_busy', None) and busy.startswith('0/') else 0
        page.last_busy = busy
        if stable >= 2:
            return


def session(page, uid):
    page.evaluate("""uid => { const u = uid ? { id: uid } : null; window.FC.S.user = u;
        window.dispatchEvent(new CustomEvent('fc:session', { detail: { user: u } })); }""", uid)
    settle(page, debounce=False)


def open_kitchen(page):
    page.evaluate("document.querySelector(\"[data-go='smart-kitchen']\").click()")


def add_pantry(page, name):
    open_kitchen(page)
    page.click('[data-smart-tab=pantry]')
    page.fill('#pantry-name', name)
    page.fill('#pantry-quantity', '1')
    page.fill('#pantry-purchased', TODAY)
    page.fill('#pantry-expires', '')
    page.click('#pantry-save')
    settle(page)


def add_shopping(page, name):
    open_kitchen(page)
    page.click('[data-smart-tab=shopping]')
    page.fill('#shopping-custom-input', name)
    page.press('#shopping-custom-input', 'Enter')
    settle(page)


def add_recipe(page, name):
    page.evaluate("""n => { currentDish = { name: n, time: '10 min', ingredients: [], steps: ['Cook.'] };
        document.getElementById('save-finish-recipe').click(); }""", name)
    settle(page)


def ui(page):
    return page.evaluate("""() => ({
      pantry: [...document.querySelectorAll('#pantry-list .pantry-item-name')].map(e => e.textContent).sort(),
      recipes: Number(document.getElementById('home-cookbook-count').textContent),
      shopping: Number(document.getElementById('home-shopping-count').textContent) })""")


def ls(page, key):
    return page.evaluate('k => localStorage.getItem(k)', key)


def keys(page):
    return page.evaluate("Object.keys(localStorage).filter(k => k.startsWith('fridgechef_')).sort()")


def cloud_text(page, uid):
    return page.evaluate('u => JSON.stringify(window.__cloud.rows[u] || null)', uid)


def prompt_visible(page):
    return page.evaluate("() => !!document.getElementById('guest-import-card')")


def accept_import(page):
    page.click('#guest-import-yes')
    settle(page)


def decline_import(page):
    page.click('#guest-import-no')
    page.wait_for_timeout(150)


GUEST_KEYS = ['fridgechef_cookbook_v1_guest', 'fridgechef_shopping_list_v1_guest',
              'fridgechef_smart_kitchen_deleted_v1_guest', 'fridgechef_pantry_v1_guest']


def guest_keys(page):
    return {k: ls(page, k) for k in GUEST_KEYS}


def claim(page):
    raw = ls(page, 'fridgechef_guest_claim_v1')
    return json.loads(raw) if raw else None


def make_guest_data(page):
    add_pantry(page, 'GuestItem')
    add_shopping(page, 'GuestSalt')
    add_recipe(page, 'GuestSoup')


def fail_account_writes(page, nth):
    """From the nth write to an account-scoped key on, localStorage.setItem throws (quota error)."""
    page.evaluate("""n => { const real = Storage.prototype.setItem; window.__realSet = real; let c = 0;
        Storage.prototype.setItem = function (k, v) { if (k.indexOf('_user_') > -1 && ++c >= n) throw new Error('quota');
            return real.call(this, k, v); }; }""", nth)


def restore_storage(page):
    page.evaluate('() => { if (window.__realSet) Storage.prototype.setItem = window.__realSet; }')


def restart_with(page, uid):
    """Simulated browser restart: reload, reinstall the mock, restore the session."""
    page.reload()
    page.wait_for_timeout(400)
    page.evaluate(MOCK)
    session(page, uid)


def seed_a(page):
    session(page, A)
    add_pantry(page, 'Milk-A')
    add_recipe(page, 'Soup-A')
    add_shopping(page, 'Eggs-A')
    assert ui(page) == {'pantry': ['Milk-A'], 'recipes': 1, 'shopping': 1}


# ---- Scenario A: account isolation ------------------------------------------------------------
def test_a_account_isolation():
    with app() as page:
        seed_a(page)
        session(page, None)
        assert ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}, 'guest view must be empty after sign-out'
        session(page, B)
        assert ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}, 'B must not receive A local data'
        for marker in ('Milk-A', 'Soup-A', 'Eggs-A'):
            assert marker not in cloud_text(page, B), marker + ' leaked into B cloud row'
            assert marker not in (ls(page, 'fridgechef_pantry_v1_user_' + B) or '')
        assert 'Milk-A' in cloud_text(page, A)


# ---- Scenario B: switching back ----------------------------------------------------------------
def test_b_switching_back():
    with app() as page:
        seed_a(page)
        session(page, None)
        session(page, B)
        add_pantry(page, 'Rice-B')
        add_shopping(page, 'Tea-B')
        session(page, None)
        session(page, A)
        assert ui(page) == {'pantry': ['Milk-A'], 'recipes': 1, 'shopping': 1}
        assert 'Rice-B' not in cloud_text(page, A) and 'Tea-B' not in cloud_text(page, A)
        session(page, B)
        assert ui(page)['pantry'] == ['Rice-B'] and ui(page)['recipes'] == 0


# ---- Scenario C: guest data, claimed once ------------------------------------------------------
def test_c_guest_claimed_once():
    with app() as page:
        make_guest_data(page)
        session(page, A)
        assert prompt_visible(page) and ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}, 'nothing imported before consent'
        before = {k: v for k, v in guest_keys(page).items() if v}
        accept_import(page)
        assert ui(page) == {'pantry': ['GuestItem'], 'recipes': 1, 'shopping': 1}
        assert all(ls(page, k) is None for k in before), 'guest cache must be emptied after the claim'
        done = claim(page)
        assert done['userId'] == A and done['status'] == 'complete'
        session(page, None)
        session(page, B)
        assert not prompt_visible(page) and ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}
        session(page, None)
        session(page, A)
        assert ui(page)['pantry'] == ['GuestItem'] and not prompt_visible(page), 'must not be duplicated on later logins'


def test_c_legacy_keys_migrate_once_and_are_kept():
    legacy = json.dumps([{'id': 'p1', 'name': 'OldMilk', 'quantity': 1, 'unit': 'item', 'category': 'dairy',
                          'purchasedAt': TODAY, 'expiresAt': '', 'createdAt': '2026-01-01T00:00:00Z',
                          'updatedAt': '2026-01-01T00:00:00Z'}])
    init = "if (!localStorage.getItem('fridgechef_scoped_storage_v2')) " \
           "localStorage.setItem('fridgechef_pantry_v1', %s);" % json.dumps(legacy)
    with app(init) as page:
        open_kitchen(page)
        page.click('[data-smart-tab=pantry]')
        assert ui(page)['pantry'] == ['OldMilk'], 'older-version data must still be visible to the guest'
        assert ls(page, 'fridgechef_pantry_v1') is not None, 'legacy key kept as rollback copy'
        assert ls(page, 'fridgechef_scoped_storage_v2')
        page.evaluate("localStorage.setItem('fridgechef_pantry_v1', '[]')")
        page.reload()
        page.wait_for_timeout(300)
        assert json.loads(ls(page, 'fridgechef_pantry_v1_guest'))[0]['name'] == 'OldMilk', 'must not re-import'


def test_c_stale_guest_item_does_not_overwrite_account_data():
    with app() as page:
        old = {'id': 'x1', 'name': 'StaleName', 'quantity': 1, 'unit': 'item', 'category': 'other',
               'purchasedAt': TODAY, 'expiresAt': '', 'createdAt': '2026-01-01T00:00:00Z',
               'updatedAt': '2026-01-01T00:00:00Z'}
        new = dict(old, name='FreshName', updatedAt='2026-06-01T00:00:00Z')
        page.evaluate("v => localStorage.setItem('fridgechef_pantry_v1_guest', v)", json.dumps([old]))
        page.evaluate("""v => { window.__cloud.rows['%s'] = { user_id: '%s', cookbook: [], shopping_list: [],
            deleted_items: [], pantry: [v], updated_at: '2026-06-01T00:00:00.000Z' }; }""" % (A, A), new)
        session(page, A)
        assert ui(page)['pantry'] == ['FreshName'], 'account data is visible while the question is open'
        accept_import(page)
        assert ui(page)['pantry'] == ['FreshName']


# ---- Scenario D: offline ----------------------------------------------------------------------
def test_d_offline_changes_sync_only_for_the_active_account():
    with app() as page:
        session(page, A)
        page.evaluate('window.__cloud.offline = true')
        add_pantry(page, 'Offline-A')
        assert 'Offline-A' not in cloud_text(page, A) and ui(page)['pantry'] == ['Offline-A']
        session(page, None)
        session(page, B)  # signing in while offline: no cloud sync, but still isolated
        assert ui(page)['pantry'] == []
        add_pantry(page, 'Offline-B')
        page.evaluate("window.__cloud.offline = false; window.dispatchEvent(new Event('online'))")
        settle(page)
        assert 'Offline-B' in cloud_text(page, B)
        assert 'Offline-A' not in cloud_text(page, B) and 'Offline-B' not in cloud_text(page, A)
        assert 'Offline-A' not in cloud_text(page, A), 'A is not the active account, so nothing of A syncs'
        session(page, None)
        session(page, A)
        assert 'Offline-A' in cloud_text(page, A) and 'Offline-B' not in cloud_text(page, A)


# ---- Scenario E: session race -----------------------------------------------------------------
def test_e_late_response_of_previous_session_is_ignored():
    with app() as page:
        row = lambda uid, name: {'user_id': uid, 'cookbook': [], 'shopping_list': [], 'deleted_items': [],
                                 'updated_at': '2026-06-01T00:00:00.000Z',
                                 'pantry': [{'id': name, 'name': name, 'quantity': 1, 'unit': 'item', 'category': 'other',
                                             'purchasedAt': TODAY, 'expiresAt': '', 'createdAt': '2026-06-01T00:00:00Z',
                                             'updatedAt': '2026-06-01T00:00:00Z'}]}
        page.evaluate('r => { window.__cloud.rows = r; }', {A: row(A, 'A-cloud-item'), B: row(B, 'B-cloud-item')})
        page.evaluate("() => { window.__cloud.gates['%s'] = new Promise(r => { window.__release = r; }); }" % A)
        page.evaluate("""uid => { window.FC.S.user = { id: uid };
            window.dispatchEvent(new CustomEvent('fc:session', { detail: { user: { id: uid } } })); }""", A)
        page.wait_for_timeout(100)            # A's cloud read is now pending
        session(page, None)
        session(page, B)                       # B signs in while A's response is still pending
        assert ui(page)['pantry'] == ['B-cloud-item']
        page.evaluate('window.__release()')   # A's old response finally arrives
        settle(page)
        assert ui(page)['pantry'] == ['B-cloud-item'], 'late A response must not touch B'
        assert 'A-cloud-item' not in (ls(page, 'fridgechef_pantry_v1_user_' + B) or '')
        assert 'A-cloud-item' not in cloud_text(page, B)
        assert ls(page, 'fridgechef_pantry_v1_user_' + A) is None, 'A late response was dropped entirely'


# ---- Storage errors ---------------------------------------------------------------------------
def test_storage_error_during_claim_keeps_guest_data():
    with app() as page:
        add_pantry(page, 'KeepMe')
        session(page, A)
        fail_account_writes(page, 1)
        page.click('#guest-import-yes')
        page.wait_for_timeout(200)
        assert json.loads(ls(page, 'fridgechef_pantry_v1_guest'))[0]['name'] == 'KeepMe', 'guest data must survive'
        assert 'could not import' in page.inner_text('#guest-import-msg').lower()
        restore_storage(page)
        session(page, None)
        session(page, A)  # the same account already agreed: the interrupted claim resumes without asking again
        assert not prompt_visible(page) and ui(page)['pantry'] == ['KeepMe'] and ls(page, 'fridgechef_pantry_v1_guest') is None


# ---- Consent -----------------------------------------------------------------------------------
def test_consent_b_does_not_receive_guest_data_without_import():
    with app() as page:
        session(page, A)
        session(page, None)
        make_guest_data(page)                       # A signed out and now works as a guest
        page.evaluate("""r => { window.__cloud.rows['%s'] = { user_id: '%s', cookbook: [], shopping_list: [], deleted_items: [],
            pantry: [r], updated_at: '2026-06-01T00:00:00.000Z' }; }""" % (B, B),
                      {'id': 'b1', 'name': 'B-own', 'quantity': 1, 'unit': 'item', 'category': 'other', 'purchasedAt': TODAY,
                       'expiresAt': '', 'createdAt': '2026-06-01T00:00:00Z', 'updatedAt': '2026-06-01T00:00:00Z'})
        before = guest_keys(page)
        session(page, B)
        assert prompt_visible(page), 'B must be asked'
        assert ui(page)['pantry'] == ['B-own'] and ui(page)['recipes'] == 0, "B's own data stays visible while the question is open"
        add_pantry(page, 'B-new')                   # ...and usable
        assert ui(page)['pantry'] == ['B-new', 'B-own'] and prompt_visible(page)
        for marker in ('GuestItem', 'GuestSalt', 'GuestSoup'):
            assert marker not in cloud_text(page, B), marker + ' reached B without consent'
        assert guest_keys(page) == before and claim(page) is None
        accept_import(page)
        assert ui(page)['pantry'] == ['B-new', 'B-own', 'GuestItem'] and ui(page)['recipes'] == 1


def test_consent_keep_separate_retains_guest_data_and_asks_the_next_account():
    with app() as page:
        make_guest_data(page)
        before = guest_keys(page)
        session(page, B)
        decline_import(page)
        assert not prompt_visible(page) and guest_keys(page) == before and claim(page) is None
        assert ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}
        session(page, None)                         # back to guest: the data is still there
        assert ui(page)['pantry'] == ['GuestItem'] and guest_keys(page) == before
        session(page, B)
        assert not prompt_visible(page), 'a declined snapshot is not asked again in the same browser session'
        session(page, None)
        session(page, A)
        assert prompt_visible(page), 'a different account is asked, never imported silently'
        assert ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0} and guest_keys(page) == before


def test_consent_prompt_also_appears_when_the_session_is_restored_at_startup():
    seed = ("if (!localStorage.getItem('fridgechef_seeded')) { localStorage.setItem('fridgechef_seeded', '1');"
            "localStorage.setItem('fridgechef_pantry_v1_guest', JSON.stringify([{id:'g1',name:'RestoredGuest',quantity:1,unit:'item',"
            "category:'other',purchasedAt:'%s',expiresAt:'',createdAt:'2026-06-01T00:00:00Z',updatedAt:'2026-06-01T00:00:00Z'}])); }" % TODAY)
    # window.FC (with a signed-in user) is visible to the page scripts from the start, as after a restored
    # login. Supabase is blocked in this harness, so the header container the game script expects is stubbed.
    gate = ("(() => { let fake = null; Object.defineProperty(window, 'FC', { configurable: true,"
            "get() { if (!document.body) return undefined;"
            "if (!document.querySelector('.nav-group')) { const d = document.createElement('div'); d.className = 'nav-group'; document.body.appendChild(d); }"
            "return fake; },"
            "set(v) { fake = v; window.__fakeFC = v; } }); })();")
    with app(seed + gate + MOCK + "; window.__fakeFC.S.user = { id: '%s' };" % A, install_mock=False) as page:
        page.wait_for_timeout(1200)
        assert prompt_visible(page), 'initial session restoration must ask as well'
        assert ui(page)['pantry'] == [] and ls(page, 'fridgechef_guest_claim_v1') is None
        assert 'RestoredGuest' in (ls(page, 'fridgechef_pantry_v1_guest') or '')
        accept_import(page)
        assert ui(page)['pantry'] == ['RestoredGuest']


# ---- Crash safety ------------------------------------------------------------------------------
def pending_claim_after_failure(page, nth):
    make_guest_data(page)
    before = guest_keys(page)
    session(page, A)
    fail_account_writes(page, nth)
    page.click('#guest-import-yes')
    page.wait_for_timeout(250)
    return before


def test_failure_after_first_account_write_does_not_let_b_claim_the_snapshot():
    with app() as page:
        before = pending_claim_after_failure(page, 2)   # cookbook written, shopping fails
        pending = claim(page)
        assert pending['status'] == 'pending' and pending['userId'] == A
        assert 'GuestSoup' in (ls(page, 'fridgechef_cookbook_v1_user_' + A) or ''), 'first account key was written'
        assert 'GuestSalt' not in (ls(page, 'fridgechef_shopping_list_v1_user_' + A) or ''), 'second account key was not'
        assert guest_keys(page) == before, 'guest data intact'
        restore_storage(page)
        session(page, None)
        session(page, B)
        assert not prompt_visible(page), 'B must not be offered A\'s pending snapshot'
        assert ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}
        assert claim(page)['userId'] == A and claim(page)['status'] == 'pending' and guest_keys(page) == before
        for marker in ('GuestItem', 'GuestSalt', 'GuestSoup'):
            assert marker not in cloud_text(page, B)
        session(page, None)
        session(page, A)                              # A resumes
        assert ui(page) == {'pantry': ['GuestItem'], 'recipes': 1, 'shopping': 1}
        assert claim(page)['status'] == 'complete' and all(v is None for v in guest_keys(page).values())


def test_failure_during_the_final_account_write_loses_no_guest_data():
    with app() as page:
        before = pending_claim_after_failure(page, 4)   # the last key (pantry) fails
        assert claim(page)['status'] == 'pending' and guest_keys(page) == before
        assert 'could not import' in page.inner_text('#guest-import-msg').lower()
        restore_storage(page)
        page.click('#guest-import-yes')                 # retry after storage recovers
        settle(page)
        assert ui(page) == {'pantry': ['GuestItem'], 'recipes': 1, 'shopping': 1} and claim(page)['status'] == 'complete'


def test_restart_during_a_pending_claim_lets_a_resume_safely():
    with app() as page:
        before = pending_claim_after_failure(page, 3)
        assert claim(page)['status'] == 'pending' and guest_keys(page) == before
        restart_with(page, A)                           # browser closed and reopened, A's session restored
        assert not prompt_visible(page), 'A already agreed; resuming needs no second question'
        assert ui(page) == {'pantry': ['GuestItem'], 'recipes': 1, 'shopping': 1}, 'resumed without duplicates'
        assert claim(page)['status'] == 'complete' and all(v is None for v in guest_keys(page).values())


def test_a_different_account_cannot_resume_a_pending_claim_after_restart():
    with app() as page:
        before = pending_claim_after_failure(page, 3)
        restart_with(page, B)                           # the wrong account comes back first
        assert not prompt_visible(page) and ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}
        assert claim(page)['userId'] == A and claim(page)['status'] == 'pending' and guest_keys(page) == before
        session(page, None)
        session(page, A)
        assert ui(page) == {'pantry': ['GuestItem'], 'recipes': 1, 'shopping': 1}
        session(page, None)
        session(page, B)
        assert not prompt_visible(page) and ui(page) == {'pantry': [], 'recipes': 0, 'shopping': 0}


def test_fingerprint_is_sha256_of_the_guest_snapshot_and_parts_are_recorded():
    import hashlib
    with app() as page:
        make_guest_data(page)
        snap = {n: json.loads(ls(page, 'fridgechef_%s_guest' % n) or '[]')
                for n in ('cookbook_v1', 'shopping_list_v1', 'smart_kitchen_deleted_v1', 'pantry_v1')}
        canon = json.dumps({'cookbook': snap['cookbook_v1'], 'shopping': snap['shopping_list_v1'],
                            'deleted': snap['smart_kitchen_deleted_v1'], 'pantry': snap['pantry_v1']},
                           separators=(',', ':'), ensure_ascii=False)
        session(page, A)
        page.click('#guest-import-yes')
        settle(page)
        done = claim(page)
        assert done['fingerprint'] == 'sha256:' + hashlib.sha256(canon.encode()).hexdigest()
        assert done['status'] == 'complete' and set(done['parts']) == {'cookbook', 'shopping', 'deleted', 'pantry'}


if __name__ == '__main__':
    failed = 0
    only = sys.argv[1] if len(sys.argv) > 1 else ''
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and callable(fn) and only in name:
            try:
                fn()
                print('PASS', name)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print('FAIL', name, '-', repr(exc)[:400])
    sys.exit(1 if failed else 0)
