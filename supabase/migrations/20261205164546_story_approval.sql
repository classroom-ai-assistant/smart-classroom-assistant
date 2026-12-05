-- =====================================================================
-- J-4 (approved by Lama 2026-12-05, decision Q-3): keep FR-023's three
-- states (proposed / approved / rejected) and add archiving.
--
-- FR-025: no story reaches children unless the teacher approved it. An
-- approved story whose content changes goes back to "proposed" until she
-- approves it again. Content = what is read, asked or shown in order:
--   stories      title, moral, age_group, video, closing questions
--   story_scenes narration, interaction, effect, order, added or removed scenes
--   story_cues   any change (pause points of a video story)
-- Moving or resizing pictures in a scene (layout) and the cover do not
-- reset the approval.
--
-- Archived stories keep their data and status but are hidden from the
-- library and cannot be played until restored.
-- =====================================================================

alter table public.stories add column archived_at timestamptz;

-- Edits to the story row itself: decided before the row is written.
create function public.stories_reset_approval()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if old.approval_status = 'approved'
     and new.approval_status = 'approved'  -- not the approve/reject action itself
     and (new.title is distinct from old.title
          or new.moral is distinct from old.moral
          or new.age_group is distinct from old.age_group
          or new.video_asset_id is distinct from old.video_asset_id
          or new.closing_questions is distinct from old.closing_questions) then
    new.approval_status := 'proposed';
    new.approved_at := null;
  end if;
  return new;
end;
$$;

create trigger stories_reset_approval before update on public.stories
  for each row execute function public.stories_reset_approval();

-- Edits to a story's scenes or cues: the parent goes back to "proposed".
-- Runs with the caller's rights, so RLS still limits it to her own story.
create function public.story_reset_approval_of(p_story_id uuid)
returns void
language sql
set search_path = ''
as $$
  update public.stories
     set approval_status = 'proposed', approved_at = null
   where id = p_story_id and approval_status = 'approved';
$$;

revoke all on function public.story_reset_approval_of(uuid) from public, anon;
grant execute on function public.story_reset_approval_of(uuid) to authenticated;

create function public.story_scenes_reset_approval()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE'
     and new.narration is not distinct from old.narration
     and new.interaction is not distinct from old.interaction
     and new.effect is not distinct from old.effect
     and new.order_index is not distinct from old.order_index then
    return null;  -- only the layout changed
  end if;
  perform public.story_reset_approval_of(coalesce(new.story_id, old.story_id));
  return null;
end;
$$;

create function public.story_cues_reset_approval()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  perform public.story_reset_approval_of(coalesce(new.story_id, old.story_id));
  return null;
end;
$$;

create trigger story_scenes_reset_approval after insert or update or delete on public.story_scenes
  for each row execute function public.story_scenes_reset_approval();

create trigger story_cues_reset_approval after insert or update or delete on public.story_cues
  for each row execute function public.story_cues_reset_approval();
