-- One transaction: if the preflight or anything else fails, nothing is changed, even in a tool
-- that carries on after an error.
begin;

-- PR11 preflight: verify the existing profiles schema before changing anything.
DO $pr11_preflight$
DECLARE
    v_profiles_oid oid;
    v_id_type oid;
BEGIN
    v_profiles_oid := pg_catalog.to_regclass('public.profiles');

    IF v_profiles_oid IS NULL THEN
        RAISE EXCEPTION
            'PR11 migration aborted: public.profiles does not exist. Check the existing Supabase schema.';
    END IF;

    SELECT a.atttypid
      INTO v_id_type
      FROM pg_catalog.pg_attribute AS a
     WHERE a.attrelid = v_profiles_oid
       AND a.attname = 'id'
       AND a.attnum > 0
       AND NOT a.attisdropped;

    IF v_id_type IS NULL THEN
        RAISE EXCEPTION
            'PR11 migration aborted: public.profiles.id does not exist.';
    END IF;

    IF v_id_type <> 'uuid'::pg_catalog.regtype THEN
        RAISE EXCEPTION
            'PR11 migration aborted: public.profiles.id must be UUID; found %.',
            pg_catalog.format_type(v_id_type, NULL);
    END IF;
END
$pr11_preflight$;

-- Veggie Chop career progression (PR11).
-- Additive only: profiles, duels, game_points and smart_kitchen_data are not touched.
-- Round statistics come from the browser, so this validates ranges but cannot prove a round
-- was really played. Do not use total_xp for anything competitive or valuable.

create table if not exists public.chop_progress (
  user_id uuid primary key references auth.users(id) on delete cascade,
  total_xp integer not null default 0 check (total_xp >= 0),
  rounds_played integer not null default 0 check (rounds_played >= 0),
  total_sliced integer not null default 0 check (total_sliced >= 0),
  best_score integer not null default 0 check (best_score >= 0),
  best_combo integer not null default 0 check (best_combo >= 0),
  total_gold_slices integer not null default 0 check (total_gold_slices >= 0),
  total_bosses_defeated integer not null default 0 check (total_bosses_defeated >= 0),
  total_chili_hits integer not null default 0 check (total_chili_hits >= 0),
  achievements jsonb not null default '{}'::jsonb check (jsonb_typeof(achievements) = 'object'),
  completed_challenges jsonb not null default '{}'::jsonb check (jsonb_typeof(completed_challenges) = 'object'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
-- For databases that ran an earlier draft of this file.
alter table public.chop_progress add column if not exists created_at timestamptz not null default now();
drop function if exists public.record_chop_round(uuid, uuid, jsonb, text);

create table if not exists public.chop_rounds (
  user_id uuid not null references auth.users(id) on delete cascade,
  round_id uuid not null,
  stats jsonb not null,
  challenge text,
  result jsonb not null,
  created_at timestamptz not null default now(),
  unique (user_id, round_id)
);

-- When a player deletes their profile: stops older rounds, still queued on another device, from returning.
create table if not exists public.chop_deletions (
  user_id uuid primary key references auth.users(id) on delete cascade,
  deleted_at timestamptz not null
);

alter table public.chop_deletions enable row level security;
alter table public.chop_progress enable row level security;
alter table public.chop_rounds enable row level security;

-- Supabase grants everything on new public tables by default, so revoke first.
revoke all on public.chop_progress from public, anon, authenticated;
revoke all on public.chop_rounds from public, anon, authenticated;
revoke all on public.chop_deletions from public, anon, authenticated;
grant select on public.chop_progress to authenticated;

drop policy if exists chop_progress_select_own on public.chop_progress;
create policy chop_progress_select_own
  on public.chop_progress
  for select to authenticated
  using ((select auth.uid()) = user_id);

create or replace function public.record_chop_round(
  p_user_id uuid,
  p_round_id uuid,
  p_stats jsonb,
  p_challenge text default null,
  p_age_seconds integer default 0
) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_row public.chop_progress%rowtype;
  v_prev jsonb;
  v_result jsonb;
  v_key text;
  v_max integer;
  v_num numeric;
  s_score integer; s_sliced integer; s_seen integer; s_combo integer; s_chili integer;
  s_gold integer; s_ice integer; s_boss integer; s_missed integer;
  v_round_xp integer;
  v_challenge_xp integer := 0;
  v_level_before integer;
  v_need_level integer;
  v_reward integer;
  v_met boolean;
  v_done text := null;
  v_new jsonb := '[]'::jsonb;
  v_id text;
  v_earned boolean;
begin
  if v_uid is null then
    raise exception 'authentication required' using errcode = '42501';
  end if;
  -- The browser says whose round this is; a queued round must never land on another account.
  if p_user_id is distinct from v_uid then
    raise exception 'round belongs to another account' using errcode = '42501';
  end if;
  if p_round_id is null or jsonb_typeof(p_stats) is distinct from 'object' then
    raise exception 'invalid round' using errcode = '22023';
  end if;
  if p_challenge is not null and p_challenge not in
     ('starter_shift', 'combo_trial', 'precision_chef', 'pumpkin_patrol', 'golden_harvest') then
    raise exception 'unknown challenge' using errcode = '22023';
  end if;

  for v_key, v_max in
    select * from (values ('score', 12000), ('sliced', 120), ('good_seen', 120), ('best_combo', 144),
      ('chili_hits', 40), ('gold_sliced', 20), ('ice_sliced', 20), ('boss_kills', 12), ('missed_good', 120)) as limits(k, m)
  loop
    if jsonb_typeof(p_stats -> v_key) is distinct from 'number' then
      raise exception 'invalid statistic: %', v_key using errcode = '22023';
    end if;
    v_num := (p_stats ->> v_key)::numeric;
    if v_num < 0 or v_num > v_max or v_num <> trunc(v_num) then
      raise exception 'statistic out of range: %', v_key using errcode = '22023';
    end if;
  end loop;

  s_score := (p_stats ->> 'score')::numeric;
  s_sliced := (p_stats ->> 'sliced')::numeric;
  s_seen := (p_stats ->> 'good_seen')::numeric;
  s_combo := (p_stats ->> 'best_combo')::numeric;
  s_chili := (p_stats ->> 'chili_hits')::numeric;
  s_gold := (p_stats ->> 'gold_sliced')::numeric;
  s_ice := (p_stats ->> 'ice_sliced')::numeric;
  s_boss := (p_stats ->> 'boss_kills')::numeric;
  s_missed := (p_stats ->> 'missed_good')::numeric;

  -- Boss hits raise the combo without slicing anything (2 per pumpkin, at most 12 pumpkins).
  if s_sliced + s_missed > s_seen
     or s_gold + s_ice + s_boss > s_sliced
     or s_combo > s_sliced + 24
     or s_score > s_seen * 800 then
    raise exception 'inconsistent statistics' using errcode = '22023';
  end if;

  -- One lock per player: rounds and deletions are applied one after another.
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_uid::text, 0));
  if not exists (select 1 from public.profiles p where p.id = v_uid) then
    raise exception 'no profile' using errcode = '22023';
  end if;
  -- The age is measured on the device's own clock, so a wrong clock does not matter. The 30 seconds
  -- cover requests still in flight; no new round can finish that soon after a deletion.
  if exists (select 1 from public.chop_deletions d where d.user_id = v_uid
      and now() - make_interval(secs => greatest(coalesce(p_age_seconds, 0), 0)) <= d.deleted_at + interval '30 seconds') then
    return jsonb_build_object('counted', false, 'reason', 'deleted', 'duplicate', false, 'progress', null);
  end if;
  insert into public.chop_progress (user_id) values (v_uid) on conflict (user_id) do nothing;
  select * into v_row from public.chop_progress where user_id = v_uid for update;

  select r.result into v_prev from public.chop_rounds r where r.user_id = v_uid and r.round_id = p_round_id;
  if found then
    return v_prev || jsonb_build_object('duplicate', true, 'progress', to_jsonb(v_row));
  end if;

  -- An idle round earns nothing (otherwise doing nothing unlocks Chili Dodger).
  if s_sliced < 1 or s_seen < 10 then
    return jsonb_build_object('counted', false, 'duplicate', false, 'progress', to_jsonb(v_row));
  end if;

  v_round_xp := 10 + least(50, s_score / 20) + least(15, s_combo);
  v_level_before := case
    when v_row.total_xp >= 1800 then 6 when v_row.total_xp >= 1100 then 5 when v_row.total_xp >= 650 then 4
    when v_row.total_xp >= 300 then 3 when v_row.total_xp >= 100 then 2 else 1 end;

  if p_challenge is not null and not (v_row.completed_challenges ? p_challenge) then
    v_need_level := case p_challenge when 'starter_shift' then 1 when 'combo_trial' then 2
      when 'precision_chef' then 3 when 'pumpkin_patrol' then 4 else 5 end;
    v_reward := case p_challenge when 'starter_shift' then 50 when 'combo_trial' then 75
      when 'precision_chef' then 100 when 'pumpkin_patrol' then 150 else 200 end;
    v_met := case p_challenge
      when 'starter_shift' then s_score >= 300
      when 'combo_trial' then s_combo >= 10
      when 'precision_chef' then s_score >= 500 and s_chili = 0
      when 'pumpkin_patrol' then s_boss >= 2
      else s_gold >= 3 and s_score >= 800 end;
    if v_level_before >= v_need_level and v_met then
      v_challenge_xp := v_reward;
      v_done := p_challenge;
      v_row.completed_challenges := v_row.completed_challenges || jsonb_build_object(p_challenge, now());
    end if;
  end if;

  for v_id, v_earned in
    select * from (values
      ('first_chop', true),
      ('combo_starter', s_combo >= 10),
      ('combo_master', s_combo >= 15),
      ('gold_collector', s_gold >= 3),
      ('pumpkin_slayer', s_boss >= 1),
      ('chili_dodger', s_chili = 0),
      ('high_scorer', s_score >= 1000),
      ('veteran', v_row.rounds_played + 1 >= 25)) as a(id, earned)
  loop
    if v_earned and not (v_row.achievements ? v_id) then
      v_row.achievements := v_row.achievements || jsonb_build_object(v_id, now());
      v_new := v_new || to_jsonb(v_id);
    end if;
  end loop;

  update public.chop_progress set
    total_xp = total_xp + v_round_xp + v_challenge_xp,
    rounds_played = rounds_played + 1,
    total_sliced = total_sliced + s_sliced,
    best_score = greatest(best_score, s_score),
    best_combo = greatest(best_combo, s_combo),
    total_gold_slices = total_gold_slices + s_gold,
    total_bosses_defeated = total_bosses_defeated + s_boss,
    total_chili_hits = total_chili_hits + s_chili,
    achievements = v_row.achievements,
    completed_challenges = v_row.completed_challenges,
    updated_at = now()
  where user_id = v_uid
  returning * into v_row;

  v_result := jsonb_build_object(
    'counted', true,
    'round_xp', v_round_xp,
    'challenge_xp', v_challenge_xp,
    'xp_earned', v_round_xp + v_challenge_xp,
    'challenge_completed', v_done,
    'new_achievements', v_new,
    'level_before', v_level_before,
    'level_after', case
      when v_row.total_xp >= 1800 then 6 when v_row.total_xp >= 1100 then 5 when v_row.total_xp >= 650 then 4
      when v_row.total_xp >= 300 then 3 when v_row.total_xp >= 100 then 2 else 1 end);

  insert into public.chop_rounds (user_id, round_id, stats, challenge, result)
  values (v_uid, p_round_id, p_stats, p_challenge, v_result);

  return v_result || jsonb_build_object('duplicate', false, 'progress', to_jsonb(v_row));
end;
$$;

revoke all on function public.record_chop_round(uuid, uuid, jsonb, text, integer) from public, anon, authenticated;
grant execute on function public.record_chop_round(uuid, uuid, jsonb, text, integer) to authenticated;

create or replace function public.delete_chop_progress(p_user_id uuid) returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or p_user_id is distinct from v_uid then
    raise exception 'not your account' using errcode = '42501';
  end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_uid::text, 0));
  delete from public.chop_rounds where user_id = v_uid;
  delete from public.chop_progress where user_id = v_uid;
  insert into public.chop_deletions (user_id, deleted_at) values (v_uid, clock_timestamp())
  on conflict (user_id) do update set deleted_at = excluded.deleted_at;
end;
$$;

revoke all on function public.delete_chop_progress(uuid) from public, anon, authenticated;
grant execute on function public.delete_chop_progress(uuid) to authenticated;

commit;
