-- =====================================================================
-- Games library (الألعاب), approved by Lama 2026-12-05.
--
-- A shared, ready-made library: every teacher sees the same games.
-- Games are not built here; they are existing Wordwall activities shown
-- in a sandboxed iframe. Only the provider and the activity key are
-- stored; the backend builds the embed URL itself, so no free URL can
-- ever reach the page.
-- Teachers can only read. New games are added by a migration (no admin
-- screen in this unit). Nothing here is about children: no scores, no
-- progress (BRS 1.5.2-4).
-- =====================================================================

create table public.games (
  id           uuid primary key default gen_random_uuid(),
  title        text not null check (char_length(btrim(title)) between 1 and 80),
  category     text not null
               check (category in ('letters', 'numbers', 'colors', 'animals_food', 'memory', 'homeland', 'general')),
  provider     text not null default 'wordwall' check (provider in ('wordwall')),
  embed_key    text not null check (embed_key ~ '^[0-9a-f]{32}$'),
  template_id  integer not null check (template_id between 1 and 999),
  theme_id     integer not null default 1 check (theme_id between 0 and 999),
  sort_order   integer not null default 0 check (sort_order >= 0),
  is_active    boolean not null default true,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  constraint games_provider_key unique (provider, embed_key)
);

create index games_active_order_idx on public.games (sort_order, id) where is_active;

create trigger games_set_updated_at before update on public.games
  for each row execute function public.set_updated_at();

-- Row level security: any signed-in teacher reads active games; nobody
-- writes through the API.
alter table public.games enable row level security;
grant select on public.games to authenticated;

create policy games_select_active on public.games
  for select to authenticated using (is_active);

-- ---------------------------------------------------------------------
-- The 17 games Lama picked (2026-12-05), kept exactly as chosen.
-- ---------------------------------------------------------------------
insert into public.games (title, category, embed_key, template_id, theme_id, sort_order) values
  ('لعبة الصور',          'memory',       '6b5c26b33bbc49349a0c8b4c4f61c5bd', 25,  2,  1),
  ('مطابقة الحيوانات',    'animals_food', '04eba3c69feb4749814fbd2631b68d4d', 46, 52,  2),
  ('مراجعة الحروف',       'letters',      '3a6be6fb0b7447f1b9f7b4cb1d086d3a', 30, 65,  3),
  ('صندوق الحروف',        'letters',      'bca1ac1296d944448a43099e6a161018', 30, 21,  4),
  ('مطابقة الصور',        'animals_food', '5edab937203c4e68ad190f959b082965',  3, 41,  5),
  ('حيوانات',             'animals_food', '137d7ec872884b0b99d41d8c9c75f71b', 30, 26,  6),
  ('الألوان',             'colors',       '3c6b7edf01bc4ef89ef186f35fdb1315',  5,  1,  7),
  ('أسئلة ممتعة',         'general',      '0e91f167c89f4bbbba431280ad27408f', 75, 43,  8),
  ('الأرقام',             'numbers',      '72454bf2d16945ecbbed7ae49fbbb5b1', 30, 41,  9),
  ('أسئلة وأجوبة',        'general',      '6ca3872fafbd490c99ed548d78278ed1',  5,  1, 10),
  ('عن الدين والوطن',     'homeland',     '03e760fa8b5a4267acb291a510d34e8a',  8, 65, 11),
  ('لعبة المطابقة',       'general',      '9a6ea5e26c9c4143a462927f497b0d80',  3,  1, 12),
  ('مفاهيم وطنية',        'homeland',     '4e4f7ef4d5c448bc8362d75c4898923b',  5,  1, 13),
  ('بماذا أبدأ؟',         'letters',      '61699a244e844d63866cc697ef13fc2c', 35,  1, 14),
  ('حرف الدال',           'letters',      '970834ac97064ee698f2b6490f935561',  5,  1, 15),
  ('الحروف من أ إلى خ',   'letters',      'e5ffd5a95ea0498da77d4ceed2c979b0',  3,  1, 16),
  ('فواكه وخضار',         'animals_food', '3dfe3bd77d084134a67b9c338d98e4af',  2,  2, 17);
