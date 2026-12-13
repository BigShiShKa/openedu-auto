import json
from unittest.mock import Mock

import responses

from src.desktop.course_view import build_view_plan, publish_view_plan
from src.openedu.course import Chapter, Course
from src.openedu.ids import BlockID, CourseID
from tests.test_polyvsp.test_auto import (
    COURSE,
    SEQ,
    SEQ_URL,
    VERT,
    VERT_URL,
    app_for_test,
    posts,
)


def view_url(block):
    return f"https://courses.openedu.ru/courses/course-v1:{COURSE}/xblock/{block}/handler/publish_completion"


def sequence_data(*pages, locked=False):
    return {
        "is_proctored": locked,
        "gated_content": {"prereq_id": None},
        "items": list(pages),
    }


def page(page_id, title, *, grade=False, complete=False):
    return {
        "id": page_id,
        "page_title": title,
        "type": "problem" if grade else "other",
        "graded": grade,
        "complete": complete,
    }


@responses.activate
def test_publishes_only_content_on_material_and_mixed_pages_then_checks_progress(
    monkeypatch,
):
    app = app_for_test()
    cid = CourseID.parse(COURSE)
    mixed = VERT.replace("block@94a079896b254d099e840eacfdaa034f", "block@mixed")
    locked = SEQ.replace("block@455169075d4946649f4e2bab89e8854f", "block@locked")
    app._api.course_info = Mock(
        return_value=Course(
            id=cid,
            name="Course",
            chapters=[
                Chapter(name="Selected", sequentials=[BlockID.parse(SEQ)]),
                Chapter(name="Locked", sequentials=[BlockID.parse(locked)]),
            ],
        )
    )
    initial = sequence_data(page(VERT, "Reading"), page(mixed, "Mixed", grade=True))
    responses.get(SEQ_URL, json=initial)
    responses.get(SEQ_URL, json=initial)
    responses.get(
        SEQ_URL,
        json=sequence_data(
            page(VERT, "Reading", complete=True), page(mixed, "Mixed", grade=True)
        ),
    )
    responses.get(
        SEQ_URL.replace(SEQ, locked),
        json=sequence_data(page(VERT, "Locked"), locked=True),
    )
    html_id = f"block-v1:{COURSE}+type@html+block@reading"
    video_id = f"block-v1:{COURSE}+type@videoxblock+block@video"
    quiz_id = f"block-v1:{COURSE}+type@problem+block@quiz"
    foreign_id = "block-v1:other+course+run+type@html+block@other"

    def content(*ids):
        return (
            '<div class="xblock">'
            + "".join(f'<div class="vert" data-id="{b}"></div>' for b in ids)
            + "</div>"
        )

    responses.get(VERT_URL, body=content(html_id, foreign_id))
    responses.get(VERT_URL.replace(VERT, mixed), body=content(video_id, quiz_id))
    responses.post(view_url(html_id), json={"result": "ok"})
    responses.post(view_url(video_id), json={"result": "ok"})
    monkeypatch.setattr("src.config.config", {})
    sections, skipped = build_view_plan(app, cid, Mock())
    assert skipped == 1 and not posts()
    assert sections[0].summary()["pending"] == 2 and not sections[1].sequences

    result = publish_view_plan(app, cid, sections[:1], Mock())
    assert [row["status"] for row in result["rows"]] == ["confirmed", "accepted"]
    assert [call.request.url for call in posts()] == [
        view_url(html_id),
        view_url(video_id),
    ]
    assert all(json.loads(call.request.body) == {"completion": 1} for call in posts())


@responses.activate
def test_completion_error_does_not_mark_local_cache(monkeypatch):
    monkeypatch.setattr("src.config.config", {})
    app = app_for_test()
    block = BlockID.parse(f"block-v1:{COURSE}+type@html+block@reading")
    responses.post(view_url(block), status=403, json={"error": "Access denied"})
    assert app._api.publish_completion(block.course_id, block) is False
    assert block not in app.storage.solved
