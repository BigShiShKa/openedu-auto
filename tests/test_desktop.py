from unittest.mock import Mock

import pytest
import responses

from src.automation.polyvsp_test_runner import PolyVSPTestRunner
from src.desktop.service import course_id, discover, selected_urls
from src.openedu.course import Chapter, Course
from src.solvers.polyvsp_solver import PolyVSPSolver
from tests.test_polyvsp.test_auto import (
    COURSE,
    SEQ,
    URL,
    VERT,
    app_for_test,
    choice_html,
    posts,
    register_page,
    wrapper,
)
from tests.test_polyvsp.test_matching import data


def test_courses():
    assert str(course_id(URL)) == COURSE
    with pytest.raises(ValueError):
        course_id(URL.replace("apps.openedu.ru", "evil.org"))
    with pytest.raises(ValueError):
        selected_urls(COURSE, [URL.replace("RUSHIS2", "OTHER")])
    assert selected_urls(COURSE, [URL, URL]) == [URL]


def test_discovery():
    app = app_for_test()
    c = Course(
        id=course_id(URL),
        name="Course",
        chapters=[Chapter(name="Chapter", sequentials=[SEQ])],
    )
    app._api.course_info = Mock(return_value=c)
    item = {
        "id": VERT,
        "page_title": "Quiz",
        "type": "problem",
        "graded": True,
        "complete": False,
    }
    seq = {
        "gated_content": {"prereq_id": None},
        "is_proctored": False,
        "items": [item, item],
    }
    app._api.get_sequential_block = Mock(return_value=seq)
    assert [t["url"] for t in discover(app, c.id)["tests"]] == [URL]
    seq["is_proctored"] = True
    assert not discover(app, c.id)["tests"]


@responses.activate
@pytest.mark.parametrize("mode", ["all", "codex", "auto", "preview"])
def test_modes(mode):
    register_page(wrapper(choice_html()))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))
    confirm = Mock(return_value=False)
    report = PolyVSPTestRunner(
        app,
        PolyVSPSolver(data([("Q", "A")])),
        submit=mode != "preview",
        review=mode,
        confirm=confirm,
    ).run(URL)
    assert report.attempts == int(mode in ("auto", "codex"))
    assert confirm.called == (mode == "all")
    assert not posts()


@responses.activate
def test_cancel_after_submit_returns_first_score():
    from src.desktop.service import Interrupted

    register_page(wrapper(choice_html()) + wrapper(choice_html(block="bbb"), "bbb"))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))

    def stop(label):
        if app.submit_answers.called:
            raise Interrupted()

    r = PolyVSPTestRunner(
        app, PolyVSPSolver(data([("Q", "A")])), submit=True, checkpoint=stop
    ).run(URL)
    assert r.status == "stopped" and r.attempts == 1 and r.problems[0].score == 1


def test_stale_confirmation_does_not_apply_to_next_test(tmp_path, monkeypatch):
    from src import config
    from src.desktop.service import Bridge, Service

    monkeypatch.setattr(config, "userdata_dir", str(tmp_path))
    s = Service()
    s.progress = {"review": [{}], "ticket": "second"}
    b = Bridge(s)
    b.control("yes", "first")
    assert s.answer is None
    b.control("no", "second")
    assert s.answer is False


@responses.activate
@pytest.mark.parametrize("approve", [False, True])
def test_review_only_remaining(approve, monkeypatch):
    from src.solvers.fallback_solver import FallbackSolver
    from tests.fakes import DummySolver

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    register_page(
        wrapper(choice_html()) + wrapper(choice_html("Unknown", block="bbb"), "bbb")
    )
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))
    solver = FallbackSolver([PolyVSPSolver(data([("Q", "A")])), DummySolver()])

    def confirm(batch):
        assert len(batch) == 1 and app.submit_answers.call_count == 1
        return approve

    r = PolyVSPTestRunner(
        app, solver, submit=True, review="codex", confirm=confirm
    ).run(URL)
    assert r.attempts == 1 + int(approve)


def test_boot_will_not_reimport_cli_after_session_expires(tmp_path, monkeypatch):
    from src import config
    from src.desktop.service import Service

    monkeypatch.setattr(config, "userdata_dir", str(tmp_path))
    cookie = tmp_path / "cookies.json"
    cookie.write_text("[]")
    monkeypatch.setattr(config, "cookies_fn", str(cookie))
    s = Service()
    s._connect = Mock()
    s._action("boot", {})
    s._action("boot", {})
    assert s._connect.call_count == 1
