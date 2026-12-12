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


def test_dialog_trainer_is_distinct_from_reading_and_ungraded_material():
    app = app_for_test()
    cid = course_id(URL)
    app._api.course_info = Mock(
        return_value=Course(
            id=cid, name="Course", chapters=[Chapter(name="Topic", sequentials=[SEQ])]
        )
    )
    titles = [
        'Диалоговый онлайн-тренажер "Беседа с А.А. Брусиловым"',
        'Лонгрид к онлайн-тренажеру "Беседа с А.А. Брусиловым"',
        "Лекция",
        "Практическое задание",
        "Диалоговый онлайн‑тренажёр",
    ]
    items = [
        {
            "id": VERT + str(i),
            "page_title": title,
            "type": "other",
            "graded": i == 3,
            "complete": True,
        }
        for i, title in enumerate(titles)
    ]
    app._api.get_sequential_block = Mock(
        return_value={
            "items": items,
            "is_proctored": False,
            "gated_content": {"prereq_id": None},
        }
    )
    tests = discover(app, cid)["tests"]
    assert [t["title"] for t in tests] == [titles[0], titles[3], titles[4]]
    assert [t["trainer"] for t in tests] == [True, False, True]
    assert not any(t.get("done") for t in tests)


def test_trainers_cannot_enter_automatic_queue(monkeypatch, tmp_path):
    from src import config
    from src.desktop.service import Notice, Service

    monkeypatch.setattr(config, "userdata_dir", str(tmp_path))
    s = Service()
    c = {
        "id": COURSE,
        "tests": [{"url": URL, "trainer": True, "title": "Онлайн-тренажёр"}],
    }
    session = Mock()
    with pytest.raises(Notice):
        s._queue(c, {"urls": [URL], "mode": "auto"}, session)
    session.load.assert_not_called()


def test_windowed_output_accepts_cyrillic(monkeypatch):
    import sys

    from desktop import prepare_output

    with monkeypatch.context() as ctx:
        ctx.setattr(sys, "stdout", None)
        ctx.setattr(sys, "stderr", None)
        prepare_output()
        try:
            print("База История России • 536 записей")
            print("Подготовка ответа", file=sys.stderr)
        finally:
            sys.stdout.close()
            sys.stderr.close()


def test_invalid_base_and_unrelated_value_errors_are_distinct(monkeypatch, tmp_path):
    from src import config
    from src.desktop.service import Bridge, Service

    monkeypatch.setattr(config, "userdata_dir", str(tmp_path))
    s = Service()
    s.user = "test"
    s.state = {"courses": []}
    b = Bridge(s)
    assert "POLYVSP" in b.call("lookup", {"base": "http://example.org"})["error"]
    s._action = Mock(side_effect=ValueError("private"))
    error = b.call("run", {})["error"]
    assert "POLYVSP" not in error and "private" not in error


def test_open_only_registered_trainer(monkeypatch, tmp_path):
    from src import config
    from src.desktop.service import Notice, Service

    monkeypatch.setattr(config, "userdata_dir", str(tmp_path))
    launch = Mock(return_value=True)
    monkeypatch.setattr("webbrowser.open_new_tab", launch)
    s = Service()
    s.user = "test"
    s.state = {"courses": [{"id": COURSE, "tests": [{"url": URL, "trainer": True}]}]}
    for bad in [URL + "abc", URL.replace("apps.openedu.ru", "evil.org")]:
        with pytest.raises(Notice):
            s._action("open_trainer", {"id": COURSE, "url": bad})
    launch.assert_not_called()
    s._action("open_trainer", {"id": COURSE, "url": URL})
    launch.assert_called_once_with(URL)


def test_history_does_not_show_conflicting_candidate_as_answer():
    from src.automation.polyvsp_test_runner import ProblemRunResult
    from src.desktop.service import describe
    from src.providers.polyvsp.models import Resolution

    item = ProblemRunResult(
        block_id="abc", resolutions=[Resolution(question="Q", answer=["unverified"])]
    )
    assert describe(item)["questions"][0]["answer"] == []
