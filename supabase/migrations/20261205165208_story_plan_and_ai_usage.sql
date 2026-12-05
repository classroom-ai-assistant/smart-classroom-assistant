-- =====================================================================
-- J-8 (approved by Lama 2026-12-05, decision Q-2: gpt-6-luna).
--
-- stories.bible: the plan the teacher reviewed (title, moral, goals,
-- setting, characters with fixed looks and voices, one line per scene).
-- Later AI edits and «كلّمي» get this short summary instead of the whole
-- story. Teacher-written content only; nothing about children.
-- It is not content children see, so editing it does not reset approval.
--
-- ai_usage: story writing and editing are logged as 'story_ai'.
-- =====================================================================

alter table public.stories
  add column bible jsonb
  check (bible is null or (jsonb_typeof(bible) = 'object' and pg_column_size(bible) <= 16384));

alter table public.ai_usage drop constraint ai_usage_feature_check;
alter table public.ai_usage add constraint ai_usage_feature_check
  check (feature in ('speech', 'transcribe', 'live_call', 'cover_image', 'story_ai'));
