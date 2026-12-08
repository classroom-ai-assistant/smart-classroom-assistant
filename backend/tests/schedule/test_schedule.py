"""Daily schedule (UC-04, FR-055..FR-059): two of three times, conflicts the
teacher can override, links to her own lesson or story, a fun look and kids alerts."""

from datetime import date as _date
from datetime import time

import pytest

from app.modules.schedule.schemas import Repeat, js_weekday, occurrences, resolve_times
from tests.db.fixtures import requires_db

DAY = "2026-12-06"


def test_two_of_three_times():
    assert resolve_times(time(8, 0), None, 30) == (time(8, 0), time(8, 30))
    assert resolve_times(None, time(9, 0), 45) == (time(8, 15), time(9, 0))
    assert resolve_times(time(8, 0), time(8, 20), None) == (time(8, 0), time(8, 20))
    for bad in [(time(9, 0), time(8, 0), None), (time(8, 0), None, None), (time(23, 50), None, 30), (None, time(0, 10), 30)]:
        with pytest.raises(ValueError):
            resolve_times(*bad)


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


def _add(client, h, **extra):
    return client.post("/api/v1/schedule", headers=h, json={"title": "الحلقة", "date": DAY, "start_time": "08:00", "duration_minutes": 20, **extra})


@pytest.mark.integration
@requires_db
def test_add_list_and_look(db_client, h):
    r = _add(db_client, h, icon="⭕", character="arnoub", color="butter", kids_alert="voice", kids_phrase="يلا نجلس بالحلقة!")
    assert r.status_code == 201, r.text
    a = r.json()
    assert (a["start_time"], a["end_time"], a["duration_minutes"]) == ("08:00:00", "08:20:00", 20)
    assert (a["icon"], a["character"], a["color"], a["kids_alert"], a["alert_lead_minutes"]) == ("⭕", "arnoub", "butter", "voice", 5)
    _add(db_client, h, title="وجبة", start_time="09:00", duration_minutes=15, kids_alert="tone")
    _add(db_client, h, title="بكرة", date="2026-12-07")
    day = db_client.get(f"/api/v1/schedule?date={DAY}", headers=h).json()
    assert [i["title"] for i in day["items"]] == ["الحلقة", "وجبة"]


@pytest.mark.integration
@requires_db
def test_conflicts_warn_then_save(db_client, h):
    _add(db_client, h)
    r = _add(db_client, h, title="لعب حر", start_time="08:10")
    assert r.status_code == 409 and r.json()["error"]["code"] == "schedule_conflict"
    assert r.json()["error"]["details"][0]["title"] == "الحلقة"
    assert _add(db_client, h, title="لعب حر", start_time="08:10", confirm_overlap=True).status_code == 201
    assert _add(db_client, h, title="بعدها", start_time="08:20").status_code == 409  # overlaps the 08:10–08:30 one
    assert _add(db_client, h, title="بعدها", start_time="08:30").status_code == 201  # touching is fine


@pytest.mark.integration
@requires_db
def test_move_keeps_length_and_bad_times(db_client, h):
    a = _add(db_client, h).json()
    url = f"/api/v1/schedule/{a['id']}"
    moved = db_client.patch(url, headers=h, json={"start_time": "10:00"}).json()
    assert (moved["start_time"], moved["end_time"]) == ("10:00:00", "10:20:00")
    longer = db_client.patch(url, headers=h, json={"duration_minutes": 40}).json()
    assert longer["end_time"] == "10:40:00"
    assert db_client.patch(url, headers=h, json={"end_time": "09:00"}).status_code == 422  # DR-06
    assert db_client.patch(url, headers=h, json={"title": "حلقة الصباح", "color": "mint"}).json()["color"] == "mint"
    assert db_client.delete(url, headers=h).status_code == 204
    assert db_client.delete(url, headers=h).status_code == 404


@pytest.mark.integration
@requires_db
def test_links_are_her_own_lesson_or_story(db_client, h, make_teacher, make_token):
    lesson = db_client.post("/api/v1/lessons", headers=h, json={"title": "الألوان", "topic": "ألوان", "age_group": "age_4_5"}).json()
    story = db_client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated"}).json()
    a = _add(db_client, h, lesson_id=lesson["id"]).json()
    assert a["lesson_title"] == "الألوان" and a["lesson_ready"] is False and a["story_id"] is None
    b = db_client.patch(f"/api/v1/schedule/{a['id']}", headers=h, json={"story_id": story["id"]}).json()
    assert b["story_title"] == "أرنوب" and b["story_approved"] is False and b["lesson_id"] is None  # one link at a time
    assert _add(db_client, h, start_time="11:00", lesson_id=lesson["id"], story_id=story["id"]).status_code == 422
    other = {"Authorization": f"Bearer {make_token(make_teacher('أ. سارة'))}"}
    r = _add(db_client, other, story_id=story["id"])
    assert r.status_code == 422 and r.json()["error"]["details"][0]["field"] == "story_id"
    assert db_client.get(f"/api/v1/schedule?date={DAY}", headers=other).json()["items"] == []
    assert db_client.patch(f"/api/v1/schedule/{a['id']}", headers=other, json={"title": "x"}).status_code == 404


@pytest.mark.integration
@requires_db
def test_invalid_look(db_client, h):
    assert _add(db_client, h, color="red").status_code == 422
    assert _add(db_client, h, character="mickey").status_code == 422
    assert _add(db_client, h, kids_alert="siren").status_code == 422


# ------------------------------------------------------------- weekly repeat + calendar (2026-12-08)


def test_occurrences_sunday_to_thursday():
    days = occurrences(_date(2026, 12, 6), Repeat(weekdays=[0, 1, 2, 3, 4], until=_date(2026, 12, 19)))  # Sun 6 → Sat 19
    assert [d.day for d in days] == [6, 7, 8, 9, 10, 13, 14, 15, 16, 17]
    assert js_weekday(_date(2026, 12, 6)) == 0  # a Sunday
    for bad in [Repeat(weekdays=[5], until=_date(2026, 12, 1)), Repeat(weekdays=[0], until=_date(2027, 12, 1)), Repeat(weekdays=[6], until=_date(2026, 12, 11))]:
        with pytest.raises(ValueError):
            occurrences(_date(2026, 12, 6), bad)


@pytest.mark.integration
@requires_db
def test_repeat_creates_each_day_and_calendar_range(db_client, h):
    r = _add(db_client, h, date="2026-12-06", start_time="07:30", repeat={"weekdays": [0, 1, 2, 3, 4], "until": "2026-12-17"})
    assert r.status_code == 201, r.text
    series = r.json()["series_id"]
    assert series
    week = db_client.get("/api/v1/schedule/range?from=2026-12-06&to=2026-12-12", headers=h).json()["items"]
    assert [i["date"] for i in week] == ["2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
    assert {i["series_id"] for i in week} == {series}
    assert db_client.get("/api/v1/schedule/range?from=2026-12-01&to=2027-02-01", headers=h).status_code == 422  # > 6 weeks
    # a repeat that hits an existing activity on one of its days warns first
    _add(db_client, h, title="زيارة", date="2026-12-16", start_time="07:40", duration_minutes=10, confirm_overlap=True)
    clash = _add(db_client, h, title="رياضة", date="2026-12-13", start_time="07:35", duration_minutes=15, repeat={"weekdays": [3], "until": "2026-12-31"})
    assert clash.status_code == 409 and {d["date"] for d in clash.json()["error"]["details"]} >= {"2026-12-16"}


@pytest.mark.integration
@requires_db
def test_edit_and_delete_this_day_or_the_following(db_client, h):
    first = _add(db_client, h, date="2026-12-06", start_time="07:30", repeat={"weekdays": [0, 1, 2, 3, 4], "until": "2026-12-10"}).json()
    days = db_client.get("/api/v1/schedule/range?from=2026-12-06&to=2026-12-10", headers=h).json()["items"]
    tue = next(i for i in days if i["date"] == "2026-12-08")
    # one day only
    one = db_client.patch(f"/api/v1/schedule/{tue['id']}", headers=h, json={"title": "حلقة خاصة"}).json()
    assert one["title"] == "حلقة خاصة"
    # this day and the following: new time and colour, earlier days untouched
    r = db_client.patch(f"/api/v1/schedule/{tue['id']}?scope=following", headers=h, json={"start_time": "08:00", "color": "mint"})
    assert r.status_code == 200, r.text
    after = {i["date"]: i for i in db_client.get("/api/v1/schedule/range?from=2026-12-06&to=2026-12-10", headers=h).json()["items"]}
    assert after["2026-12-07"]["start_time"] == "07:30:00" and after["2026-12-07"]["color"] == "sky"
    assert after["2026-12-09"]["start_time"] == "08:00:00" and after["2026-12-09"]["end_time"] == "08:20:00" and after["2026-12-09"]["color"] == "mint"
    assert after["2026-12-08"]["title"] == "حلقة خاصة"  # its own title kept (title not part of this change)
    assert db_client.patch(f"/api/v1/schedule/{tue['id']}?scope=following", headers=h, json={"date": "2026-12-20"}).status_code == 422
    # delete this and the following
    assert db_client.delete(f"/api/v1/schedule/{tue['id']}?scope=following", headers=h).status_code == 204
    left = db_client.get("/api/v1/schedule/range?from=2026-12-06&to=2026-12-10", headers=h).json()["items"]
    assert [i["date"] for i in left] == ["2026-12-06", "2026-12-07"] and left[0]["id"] == first["id"]
