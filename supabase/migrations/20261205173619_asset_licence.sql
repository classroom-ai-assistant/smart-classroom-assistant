-- =====================================================================
-- J-14: where every picture came from and under which licence, so we can
-- credit authors and answer "can we use this?" for any slide or story.
--   license     own (teacher upload) | pixabay (Pixabay Content License)
--               | ai_generated (made for the teacher by the AI cover tool)
--   source_ref  provider id, e.g. 'pixabay:123456'
--   source_url  the picture's page at the provider (https, pixabay.com only for now)
--   author      the creator's name as the provider gives it
-- Existing rows are filled from what we already stored (source, file name,
-- attribution); nothing is deleted.
-- =====================================================================

alter table public.assets
  -- always derived from where the file came from, so it can never disagree with `source`
  add column license text generated always as (
    case source when 'library' then 'pixabay' when 'ai' then 'ai_generated' else 'own' end) stored,
  add column source_ref text check (source_ref ~ '^pixabay:[0-9]{1,12}$'),
  add column source_url text check (char_length(source_url) <= 500 and source_url ~ '^https://(www\.)?pixabay\.com/'),
  add column author text check (char_length(author) <= 120);

update public.assets
   set source_ref = 'pixabay:' || substring(file_name from '^pixabay-([0-9]{1,12})\.')
 where source = 'library' and source_ref is null and file_name ~ '^pixabay-[0-9]{1,12}\.';

update public.assets
   set author = left(btrim(split_part(attribution, ' — Pixabay', 1)), 120)
 where source = 'library' and author is null and attribution like '% — Pixabay';
