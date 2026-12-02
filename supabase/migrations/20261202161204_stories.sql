-- =====================================================================
-- Stories (الحكايات), approved by Lama 2026-12-02.
--
-- A story is either:
--   * animated: ordered scenes, each a slide-like layout (background +
--     moving stickers), the robot's narration, a mood effect and an
--     optional interaction at the end of the scene; or
--   * video: one of the teacher's video files plus cues (pause points)
--     where the robot asks, chants or asks for a movement.
-- Both end with editable closing questions («وش تعلمنا؟»).
-- A story is shown to children only when approved (FR-023, FR-025).
-- Nothing here is about children.
-- =====================================================================

create type public.story_kind as enum ('animated', 'video');

create table public.stories (
  id                uuid primary key default gen_random_uuid(),
  teacher_id        uuid not null references public.teachers (id) on delete cascade,
  title             text not null check (char_length(btrim(title)) between 1 and 150),
  moral             text check (moral is null or char_length(btrim(moral)) between 1 and 80),
  age_group         public.age_group not null default 'mixed_3_6',
  kind              public.story_kind not null,
  video_asset_id    uuid,
  cover_asset_id    uuid,
  approval_status   public.approval_status not null default 'proposed',
  origin            public.content_origin not null default 'manual',
  approved_at       timestamptz,
  closing_questions jsonb not null default '[]'::jsonb
                    check (jsonb_typeof(closing_questions) = 'array'
                           and jsonb_array_length(closing_questions) <= 5
                           and pg_column_size(closing_questions) <= 16384),
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  constraint stories_id_teacher_key unique (id, teacher_id),
  constraint stories_video_only_for_video check (kind = 'video' or video_asset_id is null),
  constraint stories_approved_at_matches check ((approval_status = 'approved') = (approved_at is not null)),
  constraint stories_video_asset_fkey
    foreign key (video_asset_id, teacher_id) references public.assets (id, teacher_id)
    on delete set null (video_asset_id),
  constraint stories_cover_asset_fkey
    foreign key (cover_asset_id, teacher_id) references public.assets (id, teacher_id)
    on delete set null (cover_asset_id)
);

create index stories_teacher_updated_idx on public.stories (teacher_id, updated_at desc);
create index stories_video_asset_fk_idx on public.stories (video_asset_id, teacher_id);
create index stories_cover_asset_fk_idx on public.stories (cover_asset_id, teacher_id);

create table public.story_scenes (
  id           uuid primary key default gen_random_uuid(),
  story_id     uuid not null,
  teacher_id   uuid not null references public.teachers (id) on delete cascade,
  order_index  integer not null check (order_index >= 0),
  layout       jsonb not null default '{"background": "#FAEFE9", "elements": []}'::jsonb
               check (jsonb_typeof(layout) = 'object' and pg_column_size(layout) <= 262144),
  narration    text check (char_length(narration) <= 2000),
  effect       text not null default 'none'
               check (effect in ('none', 'rain', 'snow', 'stars', 'leaves', 'bubbles', 'hearts', 'sparkles')),
  interaction  jsonb check (interaction is null
                            or (jsonb_typeof(interaction) = 'object' and pg_column_size(interaction) <= 8192)),
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  constraint story_scenes_story_fkey
    foreign key (story_id, teacher_id) references public.stories (id, teacher_id) on delete cascade,
  constraint story_scenes_order_key unique (story_id, order_index) deferrable initially immediate
);

create index story_scenes_story_teacher_idx on public.story_scenes (story_id, teacher_id);
create index story_scenes_teacher_idx on public.story_scenes (teacher_id);

create table public.story_cues (
  id               uuid primary key default gen_random_uuid(),
  story_id         uuid not null,
  teacher_id       uuid not null references public.teachers (id) on delete cascade,
  at_seconds       numeric(7, 2) not null check (at_seconds >= 0 and at_seconds <= 36000),
  kind             text not null check (kind in ('question', 'chant', 'action')),
  prompt           text not null check (char_length(btrim(prompt)) between 1 and 300),
  expected_answers jsonb not null default '[]'::jsonb
                   check (jsonb_typeof(expected_answers) = 'array' and jsonb_array_length(expected_answers) <= 10),
  hint             text check (hint is null or char_length(hint) <= 300),
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  constraint story_cues_story_fkey
    foreign key (story_id, teacher_id) references public.stories (id, teacher_id) on delete cascade,
  constraint story_cues_time_key unique (story_id, at_seconds)
);

create index story_cues_teacher_idx on public.story_cues (teacher_id);

create trigger stories_set_updated_at before update on public.stories
  for each row execute function public.set_updated_at();
create trigger story_scenes_set_updated_at before update on public.story_scenes
  for each row execute function public.set_updated_at();
create trigger story_cues_set_updated_at before update on public.story_cues
  for each row execute function public.set_updated_at();

-- Row level security: each teacher sees and changes only her own rows.
alter table public.stories enable row level security;
alter table public.story_scenes enable row level security;
alter table public.story_cues enable row level security;
grant select, insert, update, delete on public.stories, public.story_scenes, public.story_cues to authenticated;

create policy stories_select_own on public.stories
  for select to authenticated using (teacher_id = (select auth.uid()));
create policy stories_insert_own on public.stories
  for insert to authenticated with check (teacher_id = (select auth.uid()));
create policy stories_update_own on public.stories
  for update to authenticated
  using (teacher_id = (select auth.uid())) with check (teacher_id = (select auth.uid()));
create policy stories_delete_own on public.stories
  for delete to authenticated using (teacher_id = (select auth.uid()));

create policy story_scenes_select_own on public.story_scenes
  for select to authenticated using (teacher_id = (select auth.uid()));
create policy story_scenes_insert_own on public.story_scenes
  for insert to authenticated with check (teacher_id = (select auth.uid()));
create policy story_scenes_update_own on public.story_scenes
  for update to authenticated
  using (teacher_id = (select auth.uid())) with check (teacher_id = (select auth.uid()));
create policy story_scenes_delete_own on public.story_scenes
  for delete to authenticated using (teacher_id = (select auth.uid()));

create policy story_cues_select_own on public.story_cues
  for select to authenticated using (teacher_id = (select auth.uid()));
create policy story_cues_insert_own on public.story_cues
  for insert to authenticated with check (teacher_id = (select auth.uid()));
create policy story_cues_update_own on public.story_cues
  for update to authenticated
  using (teacher_id = (select auth.uid())) with check (teacher_id = (select auth.uid()));
create policy story_cues_delete_own on public.story_cues
  for delete to authenticated using (teacher_id = (select auth.uid()));
