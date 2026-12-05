"""Games library on the local Postgres (role authenticated + RLS)."""

import asyncio
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import asyncpg
import pytest

from app.modules.games.catalog import embed_url, thumbnail_url
from tests.db.fixtures import requires_db


# ------------------------------------------------------------- pure
def test_embed_url_is_built_for_wordwall_only():
    url = embed_url("wordwall", "6b5c26b33bbc49349a0c8b4c4f61c5bd", 25, 2)
    parts = urlparse(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "wordwall.net", "/ar/embed/6b5c26b33bbc49349a0c8b4c4f61c5bd")
    assert parse_qs(parts.query) == {"themeId": ["2"], "templateId": ["25"], "fontStackId": ["0"]}
    with pytest.raises(ValueError):
        embed_url("evil", "6b5c26b33bbc49349a0c8b4c4f61c5bd", 25, 2)
    assert thumbnail_url("wordwall", "137d7ec872884b0b99d41d8c9c75f71b", "_26b") == \
        "https://screens.cdn.wordwall.net/400/137d7ec872884b0b99d41d8c9c75f71b_26b"


# ------------------------------------------------------------- API
@pytest.fixture
def headers(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


def _sql(dsn, query, *args):
    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            return await conn.execute(query, *args)
        finally:
            await conn.close()

    return asyncio.run(go())


@pytest.mark.integration
@requires_db
def test_library_lists_the_17_games_in_order(db_client, headers):
    r = db_client.get("/api/v1/games", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 17 and len(body["items"]) == 17
    first = body["items"][0]
    assert (first["title"], first["category"], first["category_label"]) == ("لعبة الصور", "memory", "الذاكرة")
    assert first["embed_url"].startswith("https://wordwall.net/ar/embed/6b5c26b33bbc49349a0c8b4c4f61c5bd?")
    assert "embed_key" not in first  # only the built URL leaves the server
    assert first["thumbnail_url"] == "https://screens.cdn.wordwall.net/400/6b5c26b33bbc49349a0c8b4c4f61c5bd_2"
    assert all(g["thumbnail_url"].startswith("https://screens.cdn.wordwall.net/400/") for g in body["items"])
    assert all(urlparse(g["embed_url"]).netloc == "wordwall.net" for g in body["items"])
    counts = {c["key"]: c["count"] for c in body["categories"]}
    assert counts == {"letters": 5, "numbers": 1, "colors": 1, "animals_food": 4, "memory": 1, "homeland": 2, "general": 3}
    assert sum(counts.values()) == 17


@pytest.mark.integration
@requires_db
def test_category_filter_and_detail(db_client, headers):
    r = db_client.get("/api/v1/games?category=letters", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body["items"]) == 5 and {g["category"] for g in body["items"]} == {"letters"}
    assert body["total"] == 17  # counts still cover the whole library («الكل»)
    assert db_client.get("/api/v1/games?category=sports", headers=headers).status_code == 422

    game = body["items"][0]
    r = db_client.get(f"/api/v1/games/{game['id']}", headers=headers)
    assert r.status_code == 200 and r.json() == game
    assert db_client.get(f"/api/v1/games/{uuid4()}", headers=headers).status_code == 404


@pytest.mark.integration
@requires_db
def test_inactive_games_are_hidden_and_writes_are_refused(db_client, headers, migrated_dsn):
    key = "3dfe3bd77d084134a67b9c338d98e4af"
    game_id = next(g["id"] for g in db_client.get("/api/v1/games", headers=headers).json()["items"] if key in g["embed_url"])
    _sql(migrated_dsn, "update public.games set is_active = false where embed_key = $1", key)
    try:
        assert db_client.get("/api/v1/games", headers=headers).json()["total"] == 16
        assert db_client.get(f"/api/v1/games/{game_id}", headers=headers).status_code == 404
    finally:
        _sql(migrated_dsn, "update public.games set is_active = true where embed_key = $1", key)

    # teachers can read but never write the shared library
    async def try_insert():
        conn = await asyncpg.connect(migrated_dsn)
        try:
            async with conn.transaction():
                await conn.execute("set local role authenticated")
                await conn.execute(
                    "insert into public.games (title, category, embed_key, template_id) "
                    "values ('x', 'general', '00000000000000000000000000000000', 3)"
                )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        asyncio.run(try_insert())


@pytest.mark.integration
@requires_db
def test_bad_keys_are_rejected_by_the_database(migrated_dsn):
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(migrated_dsn, "insert into public.games (title, category, embed_key, template_id) "
                           "values ('x', 'general', 'https://evil.example/x', 3)")


def test_games_need_a_token(client):
    assert client.get("/api/v1/games").status_code == 401


@pytest.mark.integration
@requires_db
def test_bad_thumb_suffix_is_rejected(migrated_dsn):
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(migrated_dsn, "update public.games set thumb_suffix = '/../x' where sort_order = 1")
