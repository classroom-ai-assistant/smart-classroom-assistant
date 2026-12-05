-- =====================================================================
-- J-3 (approved by Lama 2026-12-05): AI usage and a monthly budget guard.
--
-- One row per paid AI call: which feature, which provider and model, the
-- units it used (characters, seconds, tokens) and its estimated cost in
-- USD. Estimates only: the provider's own dashboard stays the reference.
-- Nothing here is about children: no text, no audio, no transcript.
--
-- The OpenAI key is shared by every teacher, so the budget is checked
-- against the total of all rows. ai_spend_this_month() returns only that
-- one number, never another teacher's rows.
-- =====================================================================

create table public.ai_usage (
  id          uuid primary key default gen_random_uuid(),
  teacher_id  uuid not null references public.teachers (id) on delete cascade,
  feature     text not null check (feature in ('speech', 'transcribe', 'live_call', 'cover_image')),
  provider    text not null check (provider in ('openai', 'gemini')),
  model       text not null check (char_length(model) between 1 and 80),
  units       jsonb not null default '{}'::jsonb
              check (jsonb_typeof(units) = 'object' and pg_column_size(units) <= 2048),
  cost_usd    numeric(10, 5) not null default 0 check (cost_usd >= 0 and cost_usd < 100),
  created_at  timestamptz not null default now()
);

create index ai_usage_teacher_created_idx on public.ai_usage (teacher_id, created_at desc);
create index ai_usage_provider_created_idx on public.ai_usage (provider, created_at);

alter table public.ai_usage enable row level security;
grant select, insert on public.ai_usage to authenticated;

-- A teacher sees and adds only her own rows; rows are never edited or deleted by her.
create policy ai_usage_select_own on public.ai_usage
  for select to authenticated using (teacher_id = (select auth.uid()));
create policy ai_usage_insert_own on public.ai_usage
  for insert to authenticated with check (teacher_id = (select auth.uid()));

-- Total estimated spend this calendar month (Riyadh time) for one provider, across all teachers.
create function public.ai_spend_this_month(p_provider text default 'openai')
returns numeric
language sql
stable
security definer
set search_path = ''
as $$
  select coalesce(sum(u.cost_usd), 0)
  from public.ai_usage u
  where u.provider = p_provider
    and u.created_at >= (date_trunc('month', now() at time zone 'Asia/Riyadh') at time zone 'Asia/Riyadh');
$$;

revoke all on function public.ai_spend_this_month(text) from public, anon;
grant execute on function public.ai_spend_this_month(text) to authenticated;
