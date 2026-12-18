create table if not exists public.smart_kitchen_data (
  user_id uuid primary key references auth.users(id) on delete cascade,
  cookbook jsonb not null default '[]'::jsonb,
  shopping_list jsonb not null default '[]'::jsonb,
  updated_at timestamptz not null default now(),
  constraint smart_kitchen_cookbook_is_array check (jsonb_typeof(cookbook) = 'array'),
  constraint smart_kitchen_shopping_is_array check (jsonb_typeof(shopping_list) = 'array')
);

alter table public.smart_kitchen_data enable row level security;

grant select, insert, update on public.smart_kitchen_data to authenticated;

create policy smart_kitchen_select_own
  on public.smart_kitchen_data
  for select to authenticated
  using ((select auth.uid()) = user_id);

create policy smart_kitchen_insert_own
  on public.smart_kitchen_data
  for insert to authenticated
  with check ((select auth.uid()) = user_id);

create policy smart_kitchen_update_own
  on public.smart_kitchen_data
  for update to authenticated
  using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);
