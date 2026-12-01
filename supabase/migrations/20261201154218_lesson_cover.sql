-- Lesson cover picture (approved 2026-12-01).
-- One of the teacher's own image files (uploaded, from the free library or
-- made by AI). Deleting the file clears the cover; the library then shows
-- the first slide instead.

alter table public.lessons
  add column cover_asset_id uuid,
  add constraint lessons_cover_asset_fkey
    foreign key (cover_asset_id, teacher_id)
    references public.assets (id, teacher_id)
    on delete set null (cover_asset_id);

create index lessons_cover_asset_fk_idx
  on public.lessons (cover_asset_id, teacher_id);

-- Same view, one more column at the end.
create or replace view public.lessons_with_status
with (security_invoker = true)
as
select
  l.id,
  l.teacher_id,
  l.title,
  l.topic,
  l.age_group,
  l.copied_from_lesson_id,
  l.created_at,
  l.updated_at,
  case when public.lesson_is_ready(l.id) then 'ready' else 'draft' end as status,
  l.cover_asset_id
from public.lessons l;
