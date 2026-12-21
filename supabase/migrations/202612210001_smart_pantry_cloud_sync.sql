-- Smart Pantry cloud storage.
-- Additive change: existing cookbook, shopping_list, deleted_items and RLS policies remain unchanged.
ALTER TABLE public.smart_kitchen_data
  ADD COLUMN IF NOT EXISTS pantry jsonb NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE public.smart_kitchen_data
  ALTER COLUMN pantry SET DEFAULT '[]'::jsonb;

UPDATE public.smart_kitchen_data
  SET pantry = '[]'::jsonb
  WHERE pantry IS NULL;

ALTER TABLE public.smart_kitchen_data
  ALTER COLUMN pantry SET NOT NULL;

ALTER TABLE public.smart_kitchen_data
  DROP CONSTRAINT IF EXISTS smart_kitchen_pantry_is_array;

ALTER TABLE public.smart_kitchen_data
  ADD CONSTRAINT smart_kitchen_pantry_is_array
  CHECK (jsonb_typeof(pantry) = 'array');
