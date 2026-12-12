from unittest.mock import Mock

import responses

from src.automation.polyvsp_test_runner import PolyVSPTestRunner
from src.desktop.progress import restore_progress, update_test
from src.desktop.service import Service
from src.solvers.polyvsp_solver import PolyVSPSolver
from tests.test_polyvsp.test_auto import (
    COURSE,
    URL,
    app_for_test,
    choice_html,
    register_page,
    wrapper,
)
from tests.test_polyvsp.test_matching import data


def entry(*rows, status="complete", **kwargs):
    return dict(
        course="C",
        title="T",
        reason="",
        mode="auto",
        date="today",
        problems=list(rows),
        status=status,
        **kwargs,
    )


FULL = {"status": "submitted"}
OLD = {
    "status": "skipped",
    "reason": "Already fully solved according to the current server page",
}
BAD = {"status": "unresolved", "reason": "Image"}


def test_partial_retry_and_blocked():
    test = {}
    update_test(test, entry(OLD, FULL, BAD, {"status": "preview"}))
    assert not test["done"]
    assert test["progress"]["correct"] == 2
    assert test["progress"]["total"] == 4
    assert test["progress"]["issues"] == [
        {"number": 3, "status": "unresolved", "reason": "Image"}
    ]
    update_test(test, entry(status="blocked"))
    assert test["progress"]["correct"] == 2
    assert test["progress"]["issues"][0]["status"] == "blocked"
    update_test(test, entry(OLD, OLD, FULL, FULL))
    assert test["done"] and not test["progress"]["issues"]


def test_restore_duplicate_titles_only_with_url():
    tests = [{"title": "T", "url": url} for url in ("one", "two")]
    state = {
        "courses": [{"name": "C", "tests": tests}],
        "history": [entry(BAD, url="one"), entry(FULL)],
    }
    restore_progress(state)
    assert tests[0]["progress"]["issues"]
    assert "progress" not in tests[1]
    tests[1]["title"] = "Unique"
    state["history"].insert(0, dict(entry(OLD, FULL, BAD), title="Unique"))
    restore_progress(state)
    assert tests[1]["progress"]["correct"] == 2


def page():
    register_page(
        wrapper(choice_html("Known"))
        + wrapper(choice_html("Other", block="bbb"), "bbb", score=1)
        + wrapper(choice_html("Next", block="ccc"), "ccc")
    )


@responses.activate
def test_stop_counts_unvisited_tail():
    page()
    app = app_for_test()
    app.submit_answers = Mock(return_value=(0, 1))
    report = PolyVSPTestRunner(
        app, PolyVSPSolver(data([("Known", "A")])), submit=True
    ).run(URL)
    assert report.status == "stopped" and len(report.problems) == 1
    assert report.initial_full == [False, True, False]
    test = {}
    update_test(
        test,
        entry({"status": "incorrect"}, status="stopped", total=3, remaining_full=1),
    )
    assert test["progress"]["total"] == 3 and test["progress"]["correct"] == 1


@responses.activate
def test_scores_read_only():
    page()
    service = object.__new__(Service)
    service.app = app_for_test()
    service.app.submit_answers = Mock(side_effect=AssertionError())
    service._checkpoint = Mock()
    service._save = Mock()
    test = {"url": URL}
    service._scores({"id": COURSE, "tests": [test, {"trainer": True}]})
    assert test["progress"]["correct"] == 1 and test["progress"]["total"] == 3
    service.app.submit_answers.assert_not_called()


@responses.activate
def test_queue_saves_partial_and_url_before_return():
    page()
    service = object.__new__(Service)
    service.app = app_for_test()
    service.app._api.status = Mock(return_value={"auth": 1})
    service.app.submit_answers = Mock(return_value=(1, 1))
    service._checkpoint = Mock()
    service._save = Mock()
    service._manual = Mock(return_value=None)
    service.progress = {}
    service.state = {"history": []}
    test = {"title": "T", "url": URL, "chapter": "Section"}
    session = Mock()
    session.load.return_value = PolyVSPSolver(data([("Known", "A")]))
    service._queue(
        {"id": COURSE, "name": "C", "tests": [test]},
        {"urls": [URL], "mode": "auto"},
        session,
    )
    assert service.state["history"][0]["url"] == URL
    assert test["progress"]["correct"] == 2
    assert test["progress"]["total"] == 3
    assert test["progress"]["issues"][0]["number"] == 3
