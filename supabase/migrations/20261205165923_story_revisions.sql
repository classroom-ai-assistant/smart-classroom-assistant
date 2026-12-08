-- =====================================================================
-- J-9: editing a story by conversation, with undo.
-- Before every applied AI change (and before a restore) the app saves a
-- snapshot of the story's content: title, moral, age, closing questions,
-- plan (bible), scenes and video cues. The teacher can restore any of the
-- last 20. Restoring is itself a content change, so an approved story goes
-- back to «مقترحة» through the existing J-4 triggers.
-- Snapshots hold only the teacher's own story text and layouts, never
-- children's data.
-- =====================================================================

create table public.story_revisions (
  id          uuid primary key default gen_random_uuid(),
  story_id    uuid not null references public.stories (id) on delete cascade,
  teacher_id  uuid not null references public.teachers (id) on delete cascade,
  source      text not null check (source in ('assistant', 'restore')),
  summary     text not null check (char_length(summary) between 1 and 300),
  snapshot    jsonb not null check (jsonb_typeof(snapshot) = 'object' and pg_column_size(snapshot) <= 524288),
  created_at  timestamptz not null default now()
);

create index story_revisions_story_idx on public.story_revisions (story_id, created_at desc);
create index story_revisions_teacher_idx on public.story_revisions (teacher_id);

alter table public.story_revisions enable row level security;
grant select, insert, delete on public.story_revisions to authenticated;

create policy story_revisions_select_own on public.story_revisions
  for select to authenticated using (teacher_id = (select auth.uid()));
create policy story_revisions_insert_own on public.story_revisions
  for insert to authenticated
  with check (
    teacher_id = (select auth.uid())
    and exists (select 1 from public.stories s where s.id = story_id and s.teacher_id = (select auth.uid()))
  );
create policy story_revisions_delete_own on public.story_revisions
  for delete to authenticated using (teacher_id = (select auth.uid()));
