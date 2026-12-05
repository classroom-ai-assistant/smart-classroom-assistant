-- =====================================================================
-- J-2 (approved by Lama 2026-12-05): keep the robot's spoken clips.
--
-- A clip is generated once from the teacher's own text (lesson or story
-- narration) and stored, so replaying a story costs nothing and survives
-- the API host going to sleep. The browser stores and reads clips with the
-- teacher's own session, like teacher-assets (no service key).
-- Path convention: <teacher_id>/<sha256 of voice + text>.<mp3|wav>
--
-- Only the robot's voice reading teacher-written text. Never children's
-- voices (NFR-011, decision: children's voices are never stored).
-- =====================================================================

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'robot-speech',
  'robot-speech',
  false,     -- private: read with the teacher's session only
  10485760,  -- 10 MB: the longest clip (3000 characters) as WAV
  array['audio/mpeg', 'audio/wav', 'audio/x-wav']
)
on conflict (id) do nothing;

-- A teacher can only read, add or delete clips in her own folder.
-- No update: a clip's name is the hash of its text, so it never changes.
create policy robot_speech_select_own on storage.objects
  for select to authenticated
  using (bucket_id = 'robot-speech' and (storage.foldername(name))[1] = (select auth.uid())::text);

create policy robot_speech_insert_own on storage.objects
  for insert to authenticated
  with check (bucket_id = 'robot-speech' and (storage.foldername(name))[1] = (select auth.uid())::text);

create policy robot_speech_delete_own on storage.objects
  for delete to authenticated
  using (bucket_id = 'robot-speech' and (storage.foldername(name))[1] = (select auth.uid())::text);
