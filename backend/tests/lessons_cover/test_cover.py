"""Lesson cover: column + API (local Postgres) and the AI picture (mocked OpenAI)."""

import asyncio
import base64
import json
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from app.modules.images.ai_cover import OpenAiImageGenerator, cover_prompt
from app.shared.errors.exceptions import AiBusyError, AiRejectedError
from tests.db.fixtures import requires_db


def test_prompt_is_child_safe_and_has_no_text():
    p = cover_prompt("الألوان", "ألوان قوس قزح", "age_4_5", "فيها فراشة")
    assert "<<<الألوان>>>" in p and "<<<فيها فراشة>>>" in p and "aged 4-5" in p
    assert "no text" in p and "no real or recognisable people" in p and "Saudi Arabia" in p


def _gen(handler):
    return OpenAiImageGenerator("sk-test", "gpt-image-2.6-flare", "low", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_generator_request_and_decode():
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"RIFFwebp").decode()}], "usage": {"output_tokens": 400}})

    assert asyncio.run(_gen(handler).generate("p")) == b"RIFFwebp"
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.openai.com/v1/images/generations"
    assert body == {"model": "gpt-image-2.6-flare", "prompt": "p", "n": 1, "size": "1536x1024", "quality": "low",
                    "output_format": "webp", "output_compression": 80}


def test_generator_errors():
    with pytest.raises(AiRejectedError):
        asyncio.run(_gen(lambda r: httpx.Response(400, json={"error": {"code": "moderation_blocked"}})).generate("p"))
    with pytest.raises(AiBusyError):
        asyncio.run(_gen(lambda r: httpx.Response(503, json={})).generate("p"))


# ------------------------------------------------------------- API on the real schema
class FakeGen:
    def __init__(self):
        self.prompts = []

    async def generate(self, prompt):
        self.prompts.append(prompt)
        return b"RIFF....WEBP"


@pytest.fixture
def teacher(make_teacher, make_token):
    tid = make_teacher("أ. لمى")
    return {"id": tid, "headers": {"Authorization": f"Bearer {make_token(tid)}"}}


def _asset(dsn, teacher_id, kind="image"):
    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            path = f"{teacher_id}/{uuid4()}.webp"
            return await conn.fetchval(
                "insert into public.assets (teacher_id, kind, storage_path, file_name, mime_type, size_bytes, source) "
                "values ($1, $2::public.asset_kind, $3, 'cover.webp', 'image/webp', 1000, 'ai') returning id",
                UUID(str(teacher_id)), kind, path,
            ), path
        finally:
            await conn.close()

    return asyncio.run(go())


@pytest.mark.integration
@requires_db
def test_cover_set_shown_copied_and_cleared(db_client, teacher, migrated_dsn, make_teacher):
    h = teacher["headers"]
    lesson = db_client.post("/api/v1/lessons", headers=h, json={"title": "الألوان", "topic": "الألوان", "age_group": "age_4_5"}).json()
    assert lesson["cover_asset_id"] is None and lesson["cover_path"] is None
    asset_id, path = _asset(migrated_dsn, teacher["id"])
    url = f"/api/v1/lessons/{lesson['id']}"

    r = db_client.patch(url, headers=h, json={"cover_asset_id": str(asset_id)})
    assert r.status_code == 200 and r.json()["cover_asset_id"] == str(asset_id) and r.json()["cover_path"] == path
    listed = db_client.get("/api/v1/lessons", headers=h).json()["items"][0]
    assert listed["cover_path"] == path
    copy = db_client.post(f"{url}/copy", headers=h).json()
    assert copy["cover_asset_id"] == str(asset_id)

    # another teacher's file, or a missing one, is refused
    other_asset, _ = _asset(migrated_dsn, make_teacher("أ. هند"))
    for bad in (other_asset, uuid4()):
        r = db_client.patch(url, headers=h, json={"cover_asset_id": str(bad)})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["field"] == "cover_asset_id"

    # deleting the file clears the cover
    assert db_client.delete(f"/api/v1/assets/{asset_id}", headers=h).status_code == 200
    assert db_client.get(url, headers=h).json()["cover_asset_id"] is None
    assert db_client.patch(url, headers=h, json={"cover_asset_id": None}).status_code == 200


@pytest.mark.integration
@requires_db
def test_cover_generate_endpoint(db_client, teacher, make_teacher, make_token):
    h = teacher["headers"]
    lesson = db_client.post("/api/v1/lessons", headers=h, json={"title": "الألوان", "topic": "قوس قزح", "age_group": "age_3_4"}).json()
    url = f"/api/v1/lessons/{lesson['id']}/cover/generate"
    assert db_client.post(url, headers=h).status_code == 503  # no key
    gen = FakeGen()
    db_client.app.state.image_generator = gen
    r = db_client.post(url, headers=h, json={"notes": "فيها فراشة"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content == b"RIFF....WEBP"
    assert r.headers["cache-control"] == "no-store"
    assert "<<<الألوان>>>" in gen.prompts[0] and "<<<فيها فراشة>>>" in gen.prompts[0] and "aged 3-4" in gen.prompts[0]
    assert db_client.post(url, headers=h).status_code == 200  # notes optional
    o = {"Authorization": f"Bearer {make_token(make_teacher('أ. هند'))}"}
    assert db_client.post(url, headers=o).status_code == 404
    assert db_client.post(url, headers=h, json={"notes": "x" * 201}).status_code == 422


def test_draft_cover_before_lesson_exists(client, auth_headers):
    url = "/api/v1/covers/generate"
    assert client.post(url, headers=auth_headers, json={"title": "الألوان"}).status_code == 503
    gen = FakeGen()
    client.app.state.image_generator = gen
    r = client.post(url, headers=auth_headers, json={"title": "الألوان", "age_group": "age_5_6", "notes": "قوس قزح"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert "<<<الألوان>>>" in gen.prompts[0] and "aged 5-6" in gen.prompts[0] and "<<<قوس قزح>>>" in gen.prompts[0]
    assert client.post(url, headers=auth_headers, json={"title": ""}).status_code == 422
    assert client.post(url, headers=auth_headers, json={"title": "x", "age_group": "teen"}).status_code == 422
    assert client.post(url, json={"title": "x"}).status_code == 401
