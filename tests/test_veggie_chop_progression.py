"""Veggie Chop progression tests: real Postgres + real game engine in Chromium.

Run:  python -m pytest tests/test_veggie_chop_progression.py -q
Needs local PostgreSQL binaries (initdb/pg_ctl/psql) and Playwright Chromium.
A throwaway cluster is created per run. Supabase auth is stubbed; nothing touches production.
"""
import glob
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / 'index.html').as_uri()
MIGRATION = ROOT / 'supabase' / 'migrations' / '20261228120000_veggie_chop_progression.sql'
A = 'aaaaaaaa-0000-4000-8000-00000000000a'
B = 'bbbbbbbb-0000-4000-8000-00000000000b'
DUEL = 'dddddddd-0000-4000-8000-00000000000d'

# Recreates the parts of Supabase the migration relies on, including its permissive default grants.
ROLES = "create role anon nologin; create role authenticated nologin;"
SUPABASE_STUB = """
create schema auth;
create table auth.users (id uuid primary key);
create table public.profiles (id uuid primary key);
create function auth.uid() returns uuid language sql stable as
  $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
grant usage on schema public, auth to anon, authenticated;
grant execute on function auth.uid() to anon, authenticated;
alter default privileges in schema public grant all on tables to anon, authenticated;
alter default privileges in schema public grant execute on functions to anon, authenticated;
"""


class Db:
    def __init__(self, bin_dir, sock, name='postgres'):
        self.bin_dir, self.sock = bin_dir, sock
        self.psql = [f'{bin_dir}/psql', '-h', sock, '-p', '5499', '-U', 'tester', '-d', name,
                     '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-v', 'VERBOSITY=verbose']

    def start(self, query, uid=None, role=None):
        opts = []
        if role:
            opts.append(f'-c role={role}')
        if uid:
            opts.append(f'-c request.jwt.claim.sub={uid}')
        proc = subprocess.Popen(self.psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env={**os.environ, 'PGOPTIONS': ' '.join(opts)})
        proc.stdin.write(query)
        proc.stdin.close()
        return proc

    @staticmethod
    def finish(proc):
        out, err = proc.stdout.read(), proc.stderr.read()
        if proc.wait():
            raise RuntimeError(err)
        return out.strip()

    def run(self, query, uid=None, role=None):
        return self.finish(self.start(query, uid, role))

    def reset(self):
        self.run('truncate public.chop_rounds, public.chop_progress, public.chop_deletions, public.profiles;'
                 f" insert into public.profiles values ('{A}'), ('{B}');")

    def progress(self, uid=A):
        out = self.run(f"select to_jsonb(p) from public.chop_progress p where user_id = '{uid}';", uid, 'authenticated')
        return json.loads(out) if out else None

    def seed(self, uid=A, **cols):
        names, values = ', '.join(cols), ', '.join(str(v) for v in cols.values())
        self.run(f"insert into public.chop_progress (user_id, {names}) values ('{uid}', {values});")


@pytest.fixture(scope='session')
def cluster():
    found = sorted(glob.glob('/usr/lib/postgresql/*/bin'))
    bin_dir = found[-1] if found else os.path.dirname(shutil.which('initdb') or '')
    assert bin_dir, 'PostgreSQL binaries are required for these tests'
    work = tempfile.mkdtemp(prefix='chop-pg-')
    as_pg = []
    if os.geteuid() == 0:  # initdb refuses to run as root
        shutil.chown(work, 'postgres')
        as_pg = ['runuser', '-u', 'postgres', '--']
    data = f'{work}/data'
    quiet = {'check': True, 'stdout': subprocess.DEVNULL, 'cwd': work}
    subprocess.run(as_pg + [f'{bin_dir}/initdb', '-D', data, '-U', 'tester', '--auth=trust'], **quiet)
    subprocess.run(as_pg + [f'{bin_dir}/pg_ctl', '-D', data, '-w', '-l', f'{work}/log',
                            '-o', f"-k {work} -p 5499 -c listen_addresses=''", 'start'], **quiet)
    try:
        db = Db(bin_dir, work)
        db.run(ROLES)
        db.run(SUPABASE_STUB)
        db.run(MIGRATION.read_text())
        db.run(f"insert into auth.users values ('{A}'), ('{B}');")
        yield db
    finally:
        subprocess.run(as_pg + [f'{bin_dir}/pg_ctl', '-D', data, '-m', 'immediate', 'stop'], **quiet)
        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture
def db(cluster):
    cluster.reset()
    return cluster


def stats(**over):
    base = dict(score=100, sliced=8, good_seen=60, best_combo=3, chili_hits=1,
                gold_sliced=0, ice_sliced=0, boss_kills=0, missed_good=5)
    base.update(over)
    return base


def call(s=None, challenge=None, round_id=None, user=A, age=0):
    ch = f"'{challenge}'" if challenge else 'null'
    return (f"select public.record_chop_round('{user}', '{round_id or uuid.uuid4()}', "
            f"'{json.dumps(s or stats())}'::jsonb, {ch}, {age});")


def record(db, s=None, challenge=None, round_id=None, uid=A, user=None, age=0):
    return json.loads(db.run(call(s, challenge, round_id, user or uid, age), uid, 'authenticated'))


def erase(db, uid=A, user=None):
    db.run(f"select public.delete_chop_progress('{user or uid}');", uid, 'authenticated')


# ---------------------------------------------------------------- database

@pytest.mark.parametrize('score,combo,xp', [(0, 0, 10), (19, 0, 10), (20, 1, 12), (999, 14, 73), (1000, 15, 75), (12000, 30, 75)])
def test_round_xp_formula_and_cap(db, score, combo, xp):
    r = record(db, stats(score=score, best_combo=combo, sliced=30))
    assert r['round_xp'] == r['xp_earned'] == r['progress']['total_xp'] == xp


@pytest.mark.parametrize('start,level', [(89, 1), (90, 2), (289, 2), (290, 3), (640, 4), (1090, 5), (1790, 6)])
def test_server_level_thresholds(db, start, level):
    db.seed(total_xp=start)
    assert record(db, stats(score=0, best_combo=0))['level_after'] == level


CONDITIONS = [
    ('starter_shift', 0, dict(score=299), dict(score=300), 50),
    ('combo_trial', 100, dict(best_combo=9, sliced=20), dict(best_combo=10, sliced=20), 75),
    ('precision_chef', 300, dict(score=500, chili_hits=1), dict(score=500, chili_hits=0), 100),
    ('pumpkin_patrol', 650, dict(boss_kills=1), dict(boss_kills=2), 150),
    ('golden_harvest', 1100, dict(score=800, gold_sliced=2), dict(score=800, gold_sliced=3), 200),
]


@pytest.mark.parametrize('name,xp,fail,win,reward', CONDITIONS)
def test_challenge_conditions_and_reward_paid_once(db, name, xp, fail, win, reward):
    db.seed(total_xp=xp)
    assert record(db, stats(**fail), name)['challenge_completed'] is None
    first = record(db, stats(**win), name)
    assert (first['challenge_completed'], first['challenge_xp']) == (name, reward)
    again = record(db, stats(**win), name)
    assert again['challenge_completed'] is None and again['challenge_xp'] == 0
    assert list(again['progress']['completed_challenges']) == [name]


@pytest.mark.parametrize('name,xp,fail,win,reward', CONDITIONS[1:])
def test_locked_challenge_pays_nothing(db, name, xp, fail, win, reward):
    db.seed(total_xp=xp - 1)
    assert record(db, stats(**win), name)['challenge_xp'] == 0


def test_challenge_needs_to_be_started_and_known(db):
    assert record(db, stats(score=900))['challenge_completed'] is None
    with pytest.raises(RuntimeError, match='22023'):
        record(db, challenge='free_xp')


def test_all_eight_achievements_unlock_once_with_dates(db):
    db.seed(rounds_played=23)
    big = stats(score=1500, sliced=40, best_combo=16, chili_hits=0, gold_sliced=3, boss_kills=1)
    first = record(db, big)
    assert set(first['new_achievements']) == {'first_chop', 'combo_starter', 'combo_master', 'gold_collector',
                                              'pumpkin_slayer', 'chili_dodger', 'high_scorer'}
    second = record(db, big)
    assert second['new_achievements'] == ['veteran']  # round 25
    assert len(second['progress']['achievements']) == 8
    assert second['progress']['achievements']['first_chop'] == first['progress']['achievements']['first_chop']


def test_achievement_thresholds_are_not_early(db):
    r = record(db, stats(score=999, sliced=30, best_combo=9, gold_sliced=2))
    assert r['new_achievements'] == ['first_chop']


def test_lifetime_counters_and_bests(db):
    record(db, stats(score=500, sliced=20, best_combo=12, gold_sliced=2, boss_kills=1, chili_hits=2))
    p = record(db, stats(score=100, sliced=5, best_combo=2, gold_sliced=1, boss_kills=2, chili_hits=1))['progress']
    assert (p['rounds_played'], p['total_sliced'], p['best_score'], p['best_combo']) == (2, 25, 500, 12)
    assert (p['total_gold_slices'], p['total_bosses_defeated'], p['total_chili_hits']) == (3, 3, 3)


def test_idle_round_earns_nothing(db):
    r = record(db, stats(score=0, sliced=0, best_combo=0, chili_hits=0))
    assert r['counted'] is False
    assert r['progress']['rounds_played'] == 0 and r['progress']['achievements'] == {}


@pytest.mark.parametrize('bad', [dict(score=-1), dict(score=12001), dict(score='900'), dict(sliced=1.5),
                                 dict(sliced=70), dict(gold_sliced=9), dict(best_combo=100), dict(boss_kills=None)])
def test_invalid_statistics_are_rejected(db, bad):
    with pytest.raises(RuntimeError, match='22023'):
        record(db, stats(**bad))
    assert db.progress() is None


def test_duplicate_round_id_awards_nothing_more(db):
    rid = uuid.uuid4()
    first = record(db, stats(score=400), 'starter_shift', rid)
    again = record(db, stats(score=400), 'starter_shift', rid)
    assert again['duplicate'] is True and again['xp_earned'] == first['xp_earned']
    assert again['progress']['total_xp'] == first['progress']['total_xp']
    assert again['progress']['rounds_played'] == 1


def together(db, queries):
    """Holds the player's row lock so that every query is in flight at the same moment."""
    db.run(f"insert into public.chop_progress (user_id) values ('{A}') on conflict do nothing;")
    hold = db.start(f"begin; select 1 from public.chop_progress where user_id = '{A}' for update;"
                    ' select pg_sleep(3); commit;')
    procs = [db.start(q, A, 'authenticated') for q in queries]
    db.finish(hold)
    return [json.loads(db.finish(p)) for p in procs]


def test_concurrent_rounds_lose_nothing_and_pay_the_challenge_once(db):
    out = together(db, [call(stats(score=400), 'starter_shift') for _ in range(12)])
    assert sum(r['challenge_xp'] for r in out) == 50
    p = db.progress()
    assert p['rounds_played'] == 12
    assert p['total_xp'] == 12 * (10 + 20 + 3) + 50


def test_concurrent_retries_of_one_round_count_once(db):
    rid = uuid.uuid4()
    out = together(db, [call(round_id=rid) for _ in range(8)])
    assert sum(not r['duplicate'] for r in out) == 1
    assert db.progress()['rounds_played'] == 1


def test_accounts_cannot_see_or_write_each_other(db):
    record(db, uid=A)
    record(db, uid=B)
    seen = db.run('select user_id from public.chop_progress;', B, 'authenticated')
    assert seen == B
    with pytest.raises(RuntimeError, match='42501'):  # A's queued round sent from B's session
        record(db, uid=B, user=A)
    assert db.progress(A)['rounds_played'] == 1


@pytest.mark.parametrize('statement', [
    f"insert into public.chop_progress (user_id, total_xp) values ('{A}', 9999);",
    'update public.chop_progress set total_xp = 9999;',
    'delete from public.chop_progress;',
    'select * from public.chop_rounds;',
    f"insert into public.chop_rounds values ('{A}', gen_random_uuid(), '{{}}', null, '{{}}');",
])
def test_clients_cannot_touch_tables_directly(db, statement):
    with pytest.raises(RuntimeError, match='42501'):
        db.run(statement, A, 'authenticated')


def test_anonymous_and_signed_out_callers_are_refused(db):
    for query in ('select * from public.chop_progress;', call()):
        with pytest.raises(RuntimeError, match='42501'):
            db.run(query, None, 'anon')
    with pytest.raises(RuntimeError, match='authentication required'):
        db.run(call(), None, 'authenticated')


def test_function_is_definer_with_empty_search_path_and_rls_is_on(db):
    assert db.run("select prosecdef, proconfig from pg_proc where proname = 'record_chop_round';") == 't|{"search_path=\\"\\""}'
    assert db.run("select count(*) from pg_class where relname in ('chop_progress','chop_rounds') and relrowsecurity;") == '2'


def test_migration_can_be_run_twice(db):
    db.run(MIGRATION.read_text())


# ---------------------------------------------------------------- browser

MOCK = """
(() => {
  window.__uid = %s;
  window.__offline = false; window.__hang = false; window.__loseReply = false; window.__calls = [];
  window.__hangRead = false;
  window.__failProfileDelete = false; window.__noMigration = false;
  window.__duels = [];
  let listener = () => {};
  const session = () => window.__uid ? { user: { id: window.__uid } } : null;
  const query = table => {
    const f = {};
    let one = false, removing = false;
    const api = {
      select: () => api, order: () => api, limit: () => api, in: () => api,
      insert: () => api, update: () => api, delete: () => { removing = true; return api; },
      eq: (k, v) => { f[k] = v; return api; },
      maybeSingle: () => { one = true; return api; }, single: () => { one = true; return api; },
      then(ok, bad) {
        return (async () => {
          if (table === 'profiles' && removing) {
            if (window.__failProfileDelete) return { error: { message: 'no' } };
            await window.__db('dropProfile', { uid: window.__uid });
            return { error: null };
          }
          if (table === 'profiles') return { data: one ? { id: f.id, username: 'chef', display_name: 'Chef', avatar_emoji: '', color: 'orange', bio: '' } : [] };
          if (table === 'duels') return { data: one ? window.__duels[0] : window.__duels };
          if (table === 'chop_progress') {
            if (window.__hangRead) return new Promise(() => {});
            if (window.__offline) return { data: null, error: { message: 'offline' } };
            return { data: await window.__db('progress', { uid: window.__uid }) };
          }
          return { data: [] };
        })().then(ok, bad);
      }
    };
    return api;
  };
  const client = {
    from: query,
    async rpc(name, args) {
      window.__calls.push({ name, args });
      if (name !== 'record_chop_round' && name !== 'delete_chop_progress') return { data: [], error: null };
      if (window.__noMigration) return { data: null, error: { code: 'PGRST202', message: 'no such function' } };
      if (window.__offline) return { data: null, error: { message: 'Failed to fetch' } };
      if (window.__hang) return new Promise(() => {});
      const res = await window.__db(name === 'record_chop_round' ? 'record' : 'erase', { uid: window.__uid, args });
      if (window.__loseReply) { window.__loseReply = false; throw new Error('connection dropped'); }
      return res;
    },
    auth: {
      getSession: async () => ({ data: { session: session() } }),
      onAuthStateChange: cb => { listener = cb; },
      signOut: async () => window.__switch(null)
    }
  };
  window.supabase = { createClient: () => client };
  window.__switch = uid => { window.__uid = uid; listener(uid ? 'SIGNED_IN' : 'SIGNED_OUT', session()); };
})();
"""

# Slices what is on the board, the way a finger would: pointer events on the arena.
AUTOPILOT = """
(opts) => {
  window.__frenzy = 0; window.__slow = 0;
  new MutationObserver(list => list.forEach(m => m.addedNodes.forEach(n => {
    if (n.textContent === 'FRENZY! x2') window.__frenzy++;
    if (n.textContent === 'SLOW-MO') window.__slow++;
  }))).observe(document.getElementById('arena'), { childList: true });
  setInterval(() => {
    const arena = document.getElementById('arena'), r = arena.getBoundingClientRect();
    const items = [...arena.querySelectorAll('.items .it')].map(el => {
      const m = /translate\\((-?[\\d.]+)px,\\s*(-?[\\d.]+)px\\)/.exec(el.style.transform);
      return m && { type: el.classList[1], x: +m[1], y: +m[2], hp: (el.querySelector('.hp') || {}).textContent };
    }).filter(Boolean);
    items.forEach(it => {
      if (opts.only && !opts.only.includes(it.type)) return;
      if (it.type === 'bad' || it.y < 0 || it.y > r.height * 0.85) return;
      // never let any pumpkin take its final hit
      if (opts.spareBoss && items.some(o => o.type === 'boss' && o.hp === '1' && Math.hypot(o.x - it.x, o.y - it.y) < 60)) return;
      const at = { clientX: r.left + it.x, clientY: r.top + it.y, pointerId: 1, bubbles: true };
      arena.dispatchEvent(new PointerEvent('pointerdown', at));
      arena.dispatchEvent(new PointerEvent('pointerup', at));
    });
  }, 200);
}
"""


@contextmanager
def app(db, uid=A, width=390, init=''):
    def bridge(op, arg):
        who = arg['uid']
        if op == 'progress':
            return db.progress(who)
        if op == 'dropProfile':
            db.run(f"delete from public.profiles where id = '{who}';")
            return None
        a = arg['args']
        try:
            if op == 'erase':
                erase(db, who, a['p_user_id'])
                return {'data': None, 'error': None}
            return {'data': record(db, a['p_stats'], a['p_challenge'], a['p_round_id'], who, a['p_user_id'],
                                   a['p_age_seconds']), 'error': None}
        except RuntimeError as e:
            code = str(e).split('ERROR:  ')[1][:5]
            return {'data': None, 'error': {'code': code, 'message': str(e)}}

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={'width': width, 'height': 800})
        page.errors = []
        page.on('pageerror', lambda e: page.errors.append(str(e)))
        page.route('**/*', lambda r: r.continue_() if r.request.url.startswith('file:') else r.abort())
        page.expose_function('__db', bridge)
        page.clock.install()
        page.add_init_script(MOCK % json.dumps(uid) + init)
        page.goto(INDEX)
        page.clock.run_for(1000)
        try:
            yield page
            assert not page.errors, page.errors
        finally:
            browser.close()


def settle(page, condition):
    for _ in range(100):
        if page.evaluate(condition):
            return
        page.clock.run_for(100)
        page.wait_for_timeout(30)
    raise AssertionError('timed out waiting for ' + condition)


def lobby(page):
    page.evaluate("[...document.querySelectorAll('.nav-group .btn')].find(b => b.textContent === 'Play').click()")
    settle(page, "!!document.querySelector('#gm-career .quest')")


def start(page, selector='#gm-practice', **auto):
    page.evaluate(f"document.querySelector(\"{selector}\").click()")
    settle(page, "!!document.querySelector('#arena .items')")
    page.evaluate(AUTOPILOT, auto)


def finish(page):
    page.clock.run_for(32000)
    settle(page, "!!document.querySelector('#g-career .career-result')")


def test_practice_round_reaches_the_server_and_the_result_screen(db):
    with app(db) as page:
        lobby(page)
        start(page)
        finish(page)
        text = page.inner_text('#g-career')
        p = db.progress()
        assert p['rounds_played'] == 1 and p['total_xp'] > 0
        assert f"+{p['total_xp']} XP" in text and 'Achievement unlocked: First Chop' in text
        sent = [c for c in page.evaluate('window.__calls') if c['name'] == 'record_chop_round']
        assert len(sent) == 1 and sent[0]['args']['p_challenge'] is None
        lobby(page)
        assert '1' in page.inner_text('#gm-career .career .stats')
        assert page.get_attribute('.trophy[data-id=first_chop]', 'class') == 'trophy on'


def test_browser_formulas_match_the_server(db):
    with app(db) as page:
        for score, combo in [(0, 0), (19, 1), (999, 14), (5000, 40)]:
            js = page.evaluate(f'ChopCareer.roundXp({{score:{score},bestCombo:{combo}}})')
            assert js == record(db, stats(score=score, best_combo=combo, sliced=30))['round_xp']
        levels = page.evaluate('[0,99,100,299,300,649,650,1099,1100,1799,1800].map(x => ChopCareer.levelFor(x).level)')
        assert levels == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6]


@pytest.mark.parametrize('xp,open_count', [(0, 1), (100, 2), (300, 3), (650, 4), (1100, 5)])
def test_ladder_lock_states(db, xp, open_count):
    db.seed(total_xp=xp)
    with app(db) as page:
        lobby(page)
        states = page.eval_on_selector_all('.quest', 'els => els.map(e => [e.dataset.state, e.querySelector("button").disabled])')
        assert states == [['available', False]] * open_count + [['locked', True]] * (5 - open_count)


def test_challenge_starts_from_its_card_and_shows_completed(db):
    with app(db) as page:
        lobby(page)
        start(page, '.quest[data-id=starter_shift] button')
        assert 'Starter Shift' in page.inner_text('#g-quest')
        finish(page)
        assert 'Challenge complete: Starter Shift (+50 XP)' in page.inner_text('#g-career')
        lobby(page)
        assert page.get_attribute('.quest[data-id=starter_shift]', 'data-state') == 'completed'
        assert page.is_enabled('.quest[data-id=starter_shift] button')


def test_challenge_seeds_contain_spare_targets(db):
    with app(db) as page:
        low = page.evaluate("""() => ['pumpkin_patrol', 'golden_harvest'].map(id => {
          const type = id === 'pumpkin_patrol' ? 'boss' : 'gold';
          let min = 99;
          for (let i = 0; i < 100; i++)
            min = Math.min(min, ChopEngine.makePlan(ChopCareer.seedFor(id)).filter(p => p.type === type && p.t0 < 26).length);
          return min;
        })""")
        assert low[0] >= 3 and low[1] >= 5


def engine_round(page, seed, **auto):
    page.evaluate(f"""() => {{
      document.querySelectorAll('.screen').forEach(s => s.classList.toggle('active', s.id === 'game'));
      window.__out = null;
      ChopEngine.play({seed}, (score, stats) => window.__out = {{ score, stats }});
    }}""")
    page.evaluate(AUTOPILOT, auto)
    page.clock.run_for(32000)
    return page.evaluate('window.__out')


def seed_with(page, kind, n):
    return page.evaluate(f"""() => {{ for (let s = 1; ; s++)
      if (ChopEngine.makePlan(s).filter(p => p.type === '{kind}' && p.t0 < 26).length >= {n}) return s; }}""")


def test_boss_kill_counts_only_on_defeat(db):
    with app(db) as page:
        seed = seed_with(page, 'boss', 3)
        spared = engine_round(page, seed, only=['boss'], spareBoss=True)
        assert spared['score'] > 0 and spared['stats']['bossKills'] == 0
        killed = engine_round(page, seed, only=['boss'])
        assert killed['stats']['bossKills'] >= 1


def test_golden_and_ice_counters_and_full_stats(db):
    with app(db) as page:
        seed = page.evaluate("""() => { for (let s = 1; ; s++) { const p = ChopEngine.makePlan(s).filter(x => x.t0 < 26);
          if (p.filter(x => x.type === 'gold').length >= 2 && p.filter(x => x.type === 'ice').length >= 2) return s; } }""")
        out = engine_round(page, seed)
        s = out['stats']
        assert s['goldSliced'] >= 1 and s['iceSliced'] >= 1
        assert (s['goldSliced'], s['iceSliced']) == tuple(page.evaluate('[window.__frenzy, window.__slow]'))
        assert s['score'] == out['score'] and s['interrupted'] is False
        assert s['sliced'] + s['missedGood'] <= s['goodSeen']
        assert s['accuracy'] == min(100, round(s['sliced'] / s['goodSeen'] * 100))


def test_old_one_argument_callback_still_works(db):
    with app(db) as page:
        page.evaluate("""() => {
          document.querySelectorAll('.screen').forEach(s => s.classList.toggle('active', s.id === 'game'));
          window.__score = null;
          ChopEngine.play(5, score => window.__score = score);
        }""")
        page.clock.run_for(32000)
        assert page.evaluate('window.__score') == 0


def test_abandoned_round_is_not_recorded(db):
    with app(db) as page:
        lobby(page)
        start(page)
        page.clock.run_for(5000)
        lobby(page)  # leave mid-round
        page.clock.run_for(40000)
        assert db.progress() is None
        assert not [c for c in page.evaluate('window.__calls') if c['name'] == 'record_chop_round']


def test_frozen_round_is_not_recorded(db):
    with app(db) as page:
        lobby(page)
        start(page)
        page.clock.run_for(5000)
        page.clock.fast_forward(40000)  # phone locked, then woken up
        finish(page)
        assert 'No XP' in page.inner_text('#g-career')
        assert db.progress() is None


def test_offline_round_is_kept_and_counted_once(db):
    with app(db) as page:
        lobby(page)
        page.evaluate('window.__offline = true')
        start(page)
        finish(page)
        assert 'Saved on this device' in page.inner_text('#g-career')
        key = f'fridgechef_chop_pending_v1:{A}'
        assert len(json.loads(page.evaluate(f"localStorage.getItem('{key}')"))) == 1
        page.evaluate("window.__offline = false; dispatchEvent(new Event('online'))")
        settle(page, f"localStorage.getItem('{key}') === '[]'")
        assert db.progress()['rounds_played'] == 1


def test_hanging_connection_does_not_freeze_the_screens(db):
    with app(db) as page:
        lobby(page)
        page.evaluate('window.__hang = true')
        start(page)
        finish(page)
        page.clock.run_for(8000)
        settle(page, "document.querySelector('#g-career').innerText.includes('Saved on this device')")
        lobby(page)  # settle() waits for the challenge cards
        assert '1 round(s) saved on this device' in page.inner_text('#gm-career')


def test_lost_reply_is_retried_without_double_xp(db):
    with app(db) as page:
        lobby(page)
        page.evaluate('window.__loseReply = true')
        start(page)
        finish(page)
        xp = db.progress()['total_xp']  # the server saved it, the browser never heard back
        lobby(page)
        settle(page, f"localStorage.getItem('fridgechef_chop_pending_v1:{A}') === '[]'")
        assert (db.progress()['total_xp'], db.progress()['rounds_played']) == (xp, 1)


def test_switching_accounts_leaks_nothing(db):
    db.seed(A, total_xp=700, rounds_played=9, best_score=4321)
    old = "localStorage.setItem('fridgechef_chop_best', '9999');"
    pending = [{'id': str(uuid.uuid4()), 'stats': stats(), 'challenge': None}]
    old += f"localStorage.setItem('fridgechef_chop_pending_v1:{A}', {json.dumps(json.dumps(pending))});"
    with app(db, uid=B, init=old) as page:
        lobby(page)
        text = page.inner_text('#games')
        assert '4321' not in text and '9999' not in text and 'Level 1' in text
        assert db.progress(B) is None  # A's waiting round was not sent as B
        page.evaluate(f"window.__switch('{A}')")
        settle(page, f"localStorage.getItem('fridgechef_chop_pending_v1:{A}') === '[]'")
        assert db.progress(A)['rounds_played'] == 10
        lobby(page)
        assert '4321' in page.inner_text('#games')
        page.evaluate('window.__switch(null)')
        settle(page, "document.querySelector('#games').innerHTML === ''")
        assert page.evaluate("document.querySelector('#home').classList.contains('active')")


def test_duel_round_submits_the_same_score_call(db):
    duel = {'id': DUEL, 'seed': 12345, 'challenger': B, 'opponent': A, 'challenger_score': None,
            'opponent_score': None, 'created_at': '2026-12-01T00:00:00Z'}
    with app(db, init=f'window.addEventListener("DOMContentLoaded", () => window.__duels = [{json.dumps(duel)}]);') as page:
        lobby(page)
        start(page, '#gm-list [data-play]')
        finish(page)
        shown = int(page.inner_text('#g-career .career-result b'))
        sent = [c for c in page.evaluate('window.__calls') if c['name'] == 'submit_duel_score']
        assert sent == [{'name': 'submit_duel_score', 'args': {'duel_id': DUEL, 'score': shown}}]
        assert db.progress()['completed_challenges'] == {}


# Fingerprints of makePlan() output taken from the base commit aaa20be.
BASE_PLANS = {
    "1": "c2a8a44c6cb3740216408f5fd276ec466c2b142c507efd544e9f37ae8944614a",
    "42": "e4f1d860d218b9508ae6022e5d1e9e0ec6a96dbd87458d1b7cb1e3ef617078c6",
    "12345": "9d47fe64c2435fae3e2481e1fb4b76d3cfc31084dd3afa24a368a07e33ed1a11",
    "987654321": "84f801de4d2f4ac6f4a1506aa9543572f456bef6a80521e2a7dfb6748cd53c06",
    "1999999999": "13338158c60bb135e9e3ee7b7d0137603928ee023adea879a7f9cf4f97a58395"
}


def test_duel_schedules_and_points_rule_are_unchanged(db):
    with app(db) as page:
        got = page.evaluate("""(seeds) => Promise.all(seeds.map(async s => {
          const bytes = new TextEncoder().encode(JSON.stringify(ChopEngine.makePlan(+s)));
          const hash = await crypto.subtle.digest('SHA-256', bytes);
          return [...new Uint8Array(hash)].map(b => b.toString(16).padStart(2, '0')).join('');
        }))""", list(BASE_PLANS))
        assert got == list(BASE_PLANS.values())
    source = (ROOT / 'index.html').read_text(encoding='utf-8')
    assert 'const duelPoints = (mine, theirs) => (mine == null || theirs == null) ? 0 : (mine > theirs ? 20 : (mine < theirs ? 5 : 10));' in source


@pytest.mark.parametrize('width', [320, 390])
def test_mobile_layout_has_no_overflow(db, width):
    db.seed(total_xp=1100, rounds_played=1234, best_score=11999)
    with app(db, width=width) as page:
        lobby(page)
        page.eval_on_selector_all('#gm-career details', 'els => els.forEach(e => e.open = true)')
        fits = """() => document.documentElement.scrollWidth <= innerWidth &&
          [...document.querySelectorAll('.screen.active .panel, .screen.active .quest, .screen.active .quest .btn')]
            .every(e => { const r = e.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && e.scrollWidth <= e.clientWidth + 1; })"""
        assert page.evaluate(fits)
        if os.environ.get('CHOP_SHOTS'):
            page.screenshot(path=f"{os.environ['CHOP_SHOTS']}/lobby-{width}.png", full_page=True)
        start(page, '.quest[data-id=golden_harvest] button')
        finish(page)
        assert page.evaluate(fits)
        if os.environ.get('CHOP_SHOTS'):
            page.screenshot(path=f"{os.environ['CHOP_SHOTS']}/result-{width}.png", full_page=True)


def test_new_device_shows_one_best_score_everywhere(db):
    db.seed(total_xp=100, best_score=4321)
    with app(db) as page:
        lobby(page)
        assert page.inner_text('#gm-best') == '4321'
        assert '4321' in page.inner_text('#gm-practice')


def test_hud_numbers_do_not_overlap_at_320px(db):
    db.seed(best_score=11999)
    with app(db, width=320) as page:
        lobby(page)
        start(page)
        page.evaluate("document.getElementById('g-score').textContent = '11999'")
        assert page.evaluate("""() => {
          const s = [...document.querySelectorAll('#game .game-hud > span')];
          return s.every(e => e.scrollWidth <= e.clientWidth + 1) &&
            s.slice(1).every((e, i) => e.getBoundingClientRect().left >= s[i].getBoundingClientRect().right - 1);
        }""")


def test_syncing_recovers_after_a_request_that_never_answers(db):
    key = f'fridgechef_chop_pending_v1:{A}'
    with app(db) as page:
        lobby(page)
        page.evaluate('window.__hang = true')
        start(page)
        finish(page)
        page.clock.run_for(30000)
        page.evaluate("window.__hang = false; dispatchEvent(new Event('online'))")
        settle(page, f"localStorage.getItem('{key}') === '[]'")
        assert db.progress()['rounds_played'] == 1


def test_hanging_progress_read_still_shows_the_career_card(db):
    with app(db) as page:
        page.evaluate('window.__hangRead = true')
        page.evaluate("[...document.querySelectorAll('.nav-group .btn')].find(b => b.textContent === 'Play').click()")
        page.clock.run_for(30000)
        settle(page, "!!document.querySelector('#gm-career .quest')")
        assert 'Could not load your progress' in page.inner_text('#gm-career')


# ---------------------------------------------------------------- profile deletion

def test_delete_removes_only_the_callers_progress(db):
    record(db, uid=A)
    record(db, uid=B)
    with pytest.raises(RuntimeError, match='42501'):  # naming someone else's account
        erase(db, uid=B, user=A)
    with pytest.raises(RuntimeError, match='42501'):
        db.run(f"select public.delete_chop_progress('{A}');", None, 'anon')
    erase(db, uid=A)
    assert db.progress(A) is None and db.progress(B)['rounds_played'] == 1
    assert db.run('select user_id from public.chop_rounds;') == B


def test_rounds_from_before_a_deletion_cannot_bring_progress_back(db):
    erase(db)
    assert record(db)['reason'] == 'deleted'  # a request still in flight
    db.run("update public.chop_deletions set deleted_at = now() - interval '1 hour';")
    assert record(db, age=7200)['reason'] == 'deleted'  # queued on another device
    assert db.progress() is None
    assert record(db, age=60)['counted'] is True  # played after the deletion


def test_no_profile_means_no_progress(db):
    db.run(f"delete from public.profiles where id = '{A}';")
    with pytest.raises(RuntimeError, match='22023'):
        record(db)
    assert db.progress() is None


@pytest.mark.parametrize('statement', ['select * from public.chop_deletions;', 'delete from public.chop_deletions;'])
def test_clients_cannot_touch_the_deletion_marker(db, statement):
    with pytest.raises(RuntimeError, match='42501'):
        db.run(statement, A, 'authenticated')


KEYS = ('fridgechef_chop_pending_v1:', 'fridgechef_chop_progress:', 'fridgechef_chop_best:')


def local(page, uid):
    return [page.evaluate(f"localStorage.getItem('{k}{uid}')") for k in KEYS]


def fill_local(page, uid):
    for key in KEYS:
        page.evaluate(f"localStorage.setItem('{key}{uid}', '{'[]' if 'pending' in key else 5}')")


def delete_profile(page):
    page.on('dialog', lambda d: d.accept())
    page.evaluate("[...document.querySelectorAll('.nav-group .btn, .tabbar button')].find(b => b.textContent.includes('Chef')).click()")
    settle(page, "!!document.querySelector('#fr-edit')")
    page.evaluate("document.querySelector('#fr-edit').click()")
    page.evaluate("document.querySelector('#pf-del').click()")


def profiles(db):
    return db.run('select id from public.profiles order by id;').split()


def test_delete_my_profile_clears_server_and_this_accounts_local_data(db):
    record(db, uid=A)
    record(db, uid=B)
    with app(db) as page:
        fill_local(page, B)
        lobby(page)
        page.evaluate('window.__offline = true')
        start(page)
        finish(page)  # one round is now waiting on the device
        page.evaluate('window.__offline = false')
        delete_profile(page)
        settle(page, "!window.__uid")
        assert local(page, A) == [None, None, None]
        assert None not in local(page, B)
        assert db.progress(A) is None and db.progress(B)['rounds_played'] == 1
        assert profiles(db) == [B]


def test_profile_is_kept_when_progress_cannot_be_deleted(db):
    record(db)
    with app(db) as page:
        fill_local(page, A)
        page.evaluate('window.__offline = true')
        delete_profile(page)
        settle(page, "document.querySelector('#pf-error').textContent !== ''")
        assert profiles(db) == [A, B] and db.progress()['rounds_played'] == 1
        assert page.evaluate('window.__uid') == A and None not in local(page, A)


def test_failed_profile_delete_is_reported(db):
    record(db)
    with app(db) as page:
        page.evaluate('window.__failProfileDelete = true')
        delete_profile(page)
        settle(page, "document.querySelector('#pf-error').textContent.includes('profile was not')")
        assert page.evaluate('window.__uid') == A


def test_profile_is_kept_when_the_delete_function_is_missing(db):
    record(db)
    with app(db) as page:
        fill_local(page, A)
        page.evaluate('window.__noMigration = true')  # PGRST202
        delete_profile(page)
        settle(page, "document.querySelector('#pf-error').textContent.includes('profile was not')")
        assert profiles(db) == [A, B] and db.progress()['rounds_played'] == 1
        assert page.evaluate('window.__uid') == A and None not in local(page, A)


@pytest.mark.parametrize('broken', ['delete window.ChopCareer.erase', 'window.ChopCareer = undefined'])
def test_profile_is_kept_when_progress_deletion_is_unavailable(db, broken):
    with app(db) as page:
        page.evaluate(broken)
        delete_profile(page)
        settle(page, "document.querySelector('#pf-error').textContent.includes('unavailable')")
        assert profiles(db) == [A, B] and page.evaluate('window.__uid') == A


def test_delete_is_not_blocked_by_a_hanging_sync(db):
    with app(db) as page:
        lobby(page)
        page.evaluate('window.__hang = true')
        start(page)
        finish(page)
        page.evaluate('window.__hang = false')
        delete_profile(page)
        page.clock.run_for(15000)
        settle(page, "!window.__uid")
        assert local(page, A) == [None, None, None] and db.progress() is None


@pytest.mark.parametrize('played_again', [False, True])
def test_other_device_drops_its_copy_after_a_deletion(db, played_again):
    record(db, stats(score=4321))
    with app(db) as page:
        lobby(page)
        page.evaluate(f"localStorage.setItem('fridgechef_chop_best:{A}', '4321')")
        erase(db)  # done on another device
        if played_again:
            db.run("update public.chop_deletions set deleted_at = now() - interval '1 hour';")
            record(db, stats(score=200))
        lobby(page)
        best = '200' if played_again else '0'
        settle(page, f"document.querySelector('#gm-best').textContent === '{best}'")
        assert '4321' not in page.inner_text('#games')


def test_delete_function_is_definer_with_empty_search_path(db):
    query = "select prosecdef, proconfig from pg_proc where proname = 'delete_chop_progress';"
    assert db.run(query) == 't|{"search_path=\\"\\""}'


# ---------------------------------------------------------------- migration preflight

# Everything the migration could leave behind
CREATED = ("select count(*) from (select relname n from pg_class where relname like 'chop%' "
           "union all select proname from pg_proc where proname in ('record_chop_round', 'delete_chop_progress')) x;")


@contextmanager
def fresh_database(cluster, profiles_sql):
    name = 'pre_' + uuid.uuid4().hex[:8]
    cluster.run(f'create database {name};')
    try:
        other = Db(cluster.bin_dir, cluster.sock, name)
        other.run(SUPABASE_STUB.replace('create table public.profiles (id uuid primary key);', profiles_sql))
        yield other
    finally:
        cluster.run(f'drop database {name};')


BAD_SCHEMAS = [
    ('', 'public.profiles does not exist'),
    ('create table public.profiles (user_id uuid);', 'public.profiles.id does not exist'),
    ('create table public.profiles (id text);', 'must be UUID; found text'),
    ('create table public.profiles (id integer);', 'must be UUID; found integer'),
]


@pytest.mark.parametrize('stop_on_error', [True, False])
@pytest.mark.parametrize('profiles_sql,message', BAD_SCHEMAS, ids=['no_table', 'no_id', 'text_id', 'integer_id'])
def test_preflight_aborts_before_any_change(cluster, profiles_sql, message, stop_on_error):
    with fresh_database(cluster, profiles_sql) as other:
        if stop_on_error:
            with pytest.raises(RuntimeError, match=message):
                other.run(MIGRATION.read_text())
        else:  # a runner that carries on after an error must not create anything either
            command = list(other.psql)
            command[command.index('ON_ERROR_STOP=1')] = 'ON_ERROR_STOP=0'
            done = subprocess.run(command, input=MIGRATION.read_text(), capture_output=True, text=True)
            assert message in done.stderr
        assert other.run(CREATED) == '0'


def test_preflight_lets_a_uuid_profiles_table_through(cluster):
    with fresh_database(cluster, 'create table public.profiles (id uuid primary key);') as other:
        other.run(MIGRATION.read_text())
        assert other.run("select count(*) from pg_proc where proname in ('record_chop_round', 'delete_chop_progress');") == '2'
