# PR11: Veggie Chop progression

- Branch: feature/pr11-veggie-chop-progression (not pushed, not merged, not deployed)
- Base commit: aaa20bedd8df75ebeef3425c2243c947a25165e1
- Final commit: cdad52611d42bed1f31eb7d57ad6011e12b51ba0

## Apply and push
    git checkout feature/pr11-veggie-chop-progression
    git pull pr11-veggie-chop-progression.bundle feature/pr11-veggie-chop-progression
    git push origin feature/pr11-veggie-chop-progression
(Patch alternative: git am pr11-veggie-chop-progression.patch)

## Changed files
- .github/workflows/pr3-backend-tests.yml
- index.html
- supabase/migrations/20261228120000_veggie_chop_progression.sql
- tests/test_veggie_chop_progression.py

## Test results (local, run serially in batches)
- 269 passed: 172 existing + 97 new. JavaScript syntax checks passed.
- Database tests ran on local PostgreSQL 16 with a stub of Supabase auth, not on Supabase.
- Browser tests used a mocked Supabase client. CI has not run; it triggers on a pull request to main.

## Migration (apply BEFORE deploying the frontend)
1. Back up, or try it on a Supabase branch first.
2. Run only supabase/migrations/20261228120000_veggie_chop_progression.sql in the SQL Editor.
   Avoid "supabase db push" unless the migration history matches: it could rerun older files.
3. Check the Security Advisor. A warning that signed-in users can execute a SECURITY DEFINER
   function is expected for record_chop_round and delete_chop_progress.

The file runs as one transaction and first checks that public.profiles.id exists and is a UUID.
If the check fails, nothing is changed; fix the cause and run the whole file again.

If the frontend ships first, rounds wait on the device and profile deletion is blocked until the
migration is installed.

## Rollback
Revert the frontend FIRST (dropping the functions under the new frontend blocks profile deletion).
The database objects are additive and can stay. To remove them
(this deletes all career progress):

    drop function public.record_chop_round(uuid, uuid, jsonb, text, integer);
    drop function public.delete_chop_progress(uuid);
    drop table public.chop_rounds, public.chop_progress, public.chop_deletions;

## Still manual
- Real phone: swiping, sound, locking the screen mid-round.
- Signed-in sync across two real devices.
- game_points and submit_duel_score SQL is not in the repo and was not inspected.

## Known limits
- Stats come from the browser, so XP can be faked.
- "Delete my profile" also deletes career progress. A marker (account ID and deletion time) stays,
  so older rounds queued on another device cannot restore it.
- Another device keeps its local copy until it next opens Games.
- The real public.profiles schema is not in the repo; the preflight checks it when you run the migration.
  It does not check permissions or foreign keys on that table.
- Pumpkin Patrol and Golden Harvest pick seeds that contain enough targets.
- Duel rounds earn XP and achievements; challenges are solo only.
- Rounds with nothing sliced, or frozen or backgrounded, earn nothing.
