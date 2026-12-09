-- =====================================================================
-- Daily schedule: weekly repeat (decision 2026-12-08).
-- A repeating activity is saved once per day it happens (same series_id),
-- so alerts, conflicts and per-day edits keep working unchanged; editing
-- or deleting can apply to one day or to that day and the following ones.
-- =====================================================================

alter table public.schedule_items add column series_id uuid;
create index schedule_items_series_idx on public.schedule_items (series_id, date) where series_id is not null;
