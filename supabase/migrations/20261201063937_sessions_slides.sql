-- Sessions on slides (approved 2026-12-01).
--
-- 1) A session now follows the slide on screen, so it can resume at the
--    same place after a refresh or a lost connection. Positions only, no
--    content. If the slide is deleted, the position is cleared.
-- 2) Session events are kept 90 days (DR-13). Instead of a cron job, the
--    API removes the teacher's own events older than 90 days when she
--    starts a session; RLS allows deleting only those old rows.

alter table public.sessions
  add column current_slide_id uuid,
  add constraint sessions_current_slide_fkey
    foreign key (current_slide_id, teacher_id)
    references public.slides (id, teacher_id)
    on delete set null (current_slide_id);

create index sessions_current_slide_fk_idx
  on public.sessions (current_slide_id, teacher_id);

grant delete on public.session_events to authenticated;

create policy session_events_delete_expired_own on public.session_events
  for delete to authenticated
  using (teacher_id = (select auth.uid()) and occurred_at < now() - interval '90 days');
