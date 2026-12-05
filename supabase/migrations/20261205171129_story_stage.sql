-- =====================================================================
-- J-5/J-6: the living stage. Per scene:
--   camera      a slow Ken Burns move during the scene
--   transition  how the page changes to this scene (page_turn = a book page)
--   beats       when each picture appears: [{element_id, part}], part = the
--               narration part (0 = start, 1 = after the first [وقفة], ...)
-- Six more mood effects. Camera, transition and beats are presentation
-- (like layout) so they do not reset an approved story; the effect still
-- does (unchanged J-4 trigger).
-- =====================================================================

alter table public.story_scenes drop constraint story_scenes_effect_check;
alter table public.story_scenes add constraint story_scenes_effect_check check (effect in (
  'none', 'rain', 'snow', 'stars', 'leaves', 'bubbles', 'hearts', 'sparkles',
  'fireflies', 'confetti', 'clouds', 'wind', 'magic', 'night'));

alter table public.story_scenes
  add column camera text not null default 'none'
    check (camera in ('none', 'zoom_in', 'zoom_out', 'pan_left', 'pan_right')),
  add column transition text not null default 'fade'
    check (transition in ('none', 'fade', 'page_turn', 'slide')),
  add column beats jsonb not null default '[]'::jsonb
    check (jsonb_typeof(beats) = 'array' and jsonb_array_length(beats) <= 40);
