alter table public.smart_kitchen_data
  add column if not exists deleted_items jsonb not null default '[]'::jsonb;

alter table public.smart_kitchen_data
  drop constraint if exists smart_kitchen_deleted_items_is_array;

alter table public.smart_kitchen_data
  add constraint smart_kitchen_deleted_items_is_array
  check (jsonb_typeof(deleted_items) = 'array');
