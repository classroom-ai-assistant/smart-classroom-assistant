-- =====================================================================
-- Games: real Wordwall preview pictures on the cards (Lama, 2026-12-05).
-- Wordwall's picture is https://screens.cdn.wordwall.net/400/<key><suffix>
-- and the suffix differs per activity (read from each embed's og:image),
-- so it is stored; the backend builds the URL.
-- =====================================================================

alter table public.games
  add column thumb_suffix text not null default ''
  check (thumb_suffix ~ '^(_[0-9a-z]{1,4})?$');

update public.games g set thumb_suffix = v.suffix
from (values
  ('6b5c26b33bbc49349a0c8b4c4f61c5bd', '_2'),
  ('04eba3c69feb4749814fbd2631b68d4d', '_52'),
  ('3a6be6fb0b7447f1b9f7b4cb1d086d3a', '_65'),
  ('bca1ac1296d944448a43099e6a161018', '_21'),
  ('5edab937203c4e68ad190f959b082965', ''),
  ('137d7ec872884b0b99d41d8c9c75f71b', '_26b'),
  ('3c6b7edf01bc4ef89ef186f35fdb1315', '_1'),
  ('0e91f167c89f4bbbba431280ad27408f', '_43'),
  ('72454bf2d16945ecbbed7ae49fbbb5b1', '_41'),
  ('6ca3872fafbd490c99ed548d78278ed1', '_1'),
  ('03e760fa8b5a4267acb291a510d34e8a', '_28'),
  ('9a6ea5e26c9c4143a462927f497b0d80', ''),
  ('4e4f7ef4d5c448bc8362d75c4898923b', '_1'),
  ('61699a244e844d63866cc697ef13fc2c', '_0'),
  ('970834ac97064ee698f2b6490f935561', '_1'),
  ('e5ffd5a95ea0498da77d4ceed2c979b0', '_1'),
  ('3dfe3bd77d084134a67b9c338d98e4af', '_2')
) as v(embed_key, suffix)
where g.embed_key = v.embed_key;
