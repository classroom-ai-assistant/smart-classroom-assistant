-- =====================================================================
-- Daily schedule (M-09, UC-04, UC-12), decisions of 2026-12-05:
--   * an item links to a lesson OR a story (FR-057, extended to stories)
--   * children's alert at start and end, chosen per item (FR-060..062):
--       none | tone | voice (the robot says kids_phrase, or a default line)
--   * a fun look per item: emoji or one of the app's characters, and a
--     brand colour key (palette lives in the frontend stylesheet)
-- Teacher alert lead (alert_lead_minutes) already exists; default 5.
-- No children's data is stored.
-- =====================================================================

alter table public.schedule_items
  add column story_id uuid,
  add column kids_alert text not null default 'tone' check (kids_alert in ('none', 'tone', 'voice')),
  add column kids_phrase text check (char_length(btrim(kids_phrase)) between 1 and 120),
  add column icon text check (char_length(icon) between 1 and 16),
  add column character text check (character in ('arnoub', 'dobdoub', 'qotqot', 'boumah', 'layan', 'fahad')),
  add column color text not null default 'sky'
    check (color in ('peach', 'butter', 'mint', 'sky', 'pink', 'lavender', 'cream')),
  add constraint schedule_items_story_fkey
    foreign key (story_id, teacher_id) references public.stories (id, teacher_id) on delete set null (story_id),
  add constraint schedule_items_one_link check (lesson_id is null or story_id is null);

alter table public.schedule_items alter column alert_lead_minutes set default 5;

create index schedule_items_story_idx on public.schedule_items (story_id) where story_id is not null;
