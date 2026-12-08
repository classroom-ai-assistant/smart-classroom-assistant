-- =====================================================================
-- J-11: branching stories («وش يسوي البطل؟»).
--   A picture answer of a scene question may lead to a scene (goto, inside
--   the interaction jsonb). After a scene the story continues in order,
--   jumps to next_scene_id (paths meet again), or ends (ends_story).
-- Changing the path is content: an approved story goes back to «مقترحة».
-- =====================================================================

alter table public.story_scenes
  add column next_scene_id uuid references public.story_scenes (id) on delete set null,
  add column ends_story boolean not null default false,
  add constraint story_scenes_next_not_self check (next_scene_id is null or next_scene_id <> id);

create index story_scenes_next_idx on public.story_scenes (next_scene_id) where next_scene_id is not null;

create or replace function public.story_scenes_reset_approval()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE'
     and new.narration is not distinct from old.narration
     and new.interaction is not distinct from old.interaction
     and new.effect is not distinct from old.effect
     and new.order_index is not distinct from old.order_index
     and new.next_scene_id is not distinct from old.next_scene_id
     and new.ends_story is not distinct from old.ends_story then
    return null;  -- only presentation changed (layout, camera, transition, beats)
  end if;
  perform public.story_reset_approval_of(coalesce(new.story_id, old.story_id));
  return null;
end;
$$;
