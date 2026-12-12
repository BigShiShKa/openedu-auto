from unittest.mock import Mock

import pytest
import responses

from src.automation.polyvsp_test_runner import PolyVSPTestRunner
from src.desktop.service import Service, course_id, discover, selected_urls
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


@responses.activate
@pytest.mark.parametrize(
    "selection,expected", [([[1]], 2), (None, 1), ([[0, 1]], 1), ([[9]], 1)]
)
def test_manual_after_automatic(selection, expected, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    register_page(
        wrapper(choice_html("Missing"))
        + wrapper(choice_html("Known", block="bbb"), "bbb")
    )
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))

    def manual(number, problem):
        assert number == 1 and app.submit_answers.call_count == 1
        assert problem.questions[0].options == ["B", "A"]
        return selection

    runner = PolyVSPTestRunner(
        app, PolyVSPSolver(data([("Known", "A")])), submit=True, manual=manual
    )
    report = runner.run(URL)
    assert report.attempts == expected
    if expected == 2:
        assert app.submit_answers.call_args.args[2] == {"input_abc_1_1": "choice_1"}
        assert report.problems[0].resolutions[0].source == "Вручную"


@responses.activate
def test_manual_multifield_checkbox_and_fill():
    content = (
        choice_html("Select", multiple=True)
        + '<p>Text</p><div class="wrapper-problem-response"><input type="text" id="input_abc_2_1" value=""></div>'
    )
    register_page(wrapper(content))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))
    r = PolyVSPTestRunner(
        app,
        PolyVSPSolver(data([("Known", "A")])),
        submit=True,
        manual=lambda n, p: [[0, 1], "text"],
    ).run(URL)
    assert r.attempts == 1 and r.problems[0].answers == {
        "input_abc_1_1[]": ["choice_0", "choice_1"],
        "input_abc_2_1": "text",
    }


@responses.activate
def test_ambiguous_name_requires_manual_selection():
    register_page(wrapper(choice_html("Name", options=("А.Б. Иванов", "В.Г. Петров"))))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))
    manual = Mock(return_value=None)
    r = PolyVSPTestRunner(
        app,
        PolyVSPSolver(data([("Name", "1990"), ("Name", "А.Б. Иванов")])),
        submit=True,
        manual=manual,
    ).run(URL)
    assert manual.called and r.attempts == 0 and not app.submit_answers.called


def test_bridge_accepts_each_manual_ticket_once(tmp_path, monkeypatch):
    from src import config
    from src.desktop.service import Bridge, Service

    monkeypatch.setattr(config, "userdata_dir", str(tmp_path))
    s = Service()
    s.progress = {"manual": {"number": 4}, "ticket": "active"}
    b = Bridge(s)
    b.control("manual", "stale", [[1]])
    b.control("yes", "active")
    assert s.answer is None
    b.control("manual", "active", [[2]])
    b.control("manual", "active", [[0]])
    assert s.answer == [[2]]


@responses.activate
@pytest.mark.parametrize("preview", [True, False])
def test_manual_not_called_in_preview_or_after_bad_score(preview):
    register_page(
        wrapper(choice_html("Missing"))
        + wrapper(choice_html("Known", block="bbb"), "bbb")
    )
    app = app_for_test()
    app.submit_answers = Mock(return_value=(0, 1))
    manual = Mock(side_effect=AssertionError())
    PolyVSPTestRunner(
        app, PolyVSPSolver(data([("Known", "A")])), submit=not preview, manual=manual
    ).run(URL)
    manual.assert_not_called()


@responses.activate
def test_edit_ready_selection_before_submit():
    register_page(wrapper(choice_html("Known")))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))
    service = object.__new__(Service)

    def review(kind, payload):
        app.submit_answers.assert_not_called()
        if kind == "review":
            assert service.progress["editable"]
            return "edit"
        assert kind == "manual"
        assert payload["fields"][0]["selected"] == [1]
        return [[0]]

    service.progress = {}
    service._wait_for_review = review
    report = PolyVSPTestRunner(
        app, PolyVSPSolver(data([("Known", "A")])), submit=True,
        review="all", confirm=service._confirm, manual=service._manual,
    ).run(URL)
    assert report.attempts == 1
    assert app.submit_answers.call_args.args[2] == {"input_abc_1_1": "choice_0"}


@pytest.mark.parametrize("count", [2, 3])
@responses.activate
def test_grouped_image_dropdowns_are_manual_only(count, monkeypatch):
    from src.images.openedu_images import OpenEduImageStore
    from src.solvers.fallback_solver import FallbackSolver

    monkeypatch.setattr(OpenEduImageStore, "fetch", lambda self, url: url)
    content = "<p>Choose</p>" + "".join(
        f'<p><img src="/{i}.jpg"></p><div class="wrapper-problem-response">'
        f'<select id="input_abc_{i}_1"><option value="default">—</option>'
        '<option value="x">A</option><option value="y">B</option></select></div>'
        for i in range(1, count + 1)
    )
    register_page(wrapper(content))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(1, 1))
    solver = FallbackSolver([PolyVSPSolver(data([("Choose", "A")])), Mock()])
    solver.resolve_remaining = Mock(side_effect=AssertionError())

    def manual(number, p):
        app.submit_answers.assert_not_called()
        assert [q.image_paths for q in p.questions] == [[f"/{i}.jpg"] for i in range(1, count + 1)]
        return [[i % 2] for i in range(count)]

    report = PolyVSPTestRunner(app, solver, submit=True, manual=manual).run(URL)
    assert report.attempts == 1
    assert app.submit_answers.call_args.args[2] == {
        f"input_abc_{i}_1": "x" if i % 2 else "y" for i in range(1, count + 1)
    }


@pytest.mark.parametrize("complete", [True, False])
@responses.activate
def test_table_dropdowns_keep_per_cell_options(complete):
    headers = ["Column A", "Column B", "Column C", "Column D"]
    table = "<table><tr>" + "".join(f"<td>{h}</td>" for h in headers) + "</tr>"
    expected = {}
    for row in range(3):
        table += "<tr>"
        for col in range(4):
            field_id = f"input_abc_{2 + row * 4 + col}_1"
            table += (
                f'<td><div class="wrapper-problem-response"><select id="{field_id}">'
                '<option value="default">Choose</option>'
                f'<option value="{row}-{col}-a">A{row}</option>'
                f'<option value="{row}-{col}-b">B{row}</option></select></div></td>'
            )
            expected[field_id] = f"{row}-{col}-b"
        table += "</tr>"
    register_page(wrapper("<p>Match the categories</p>" + table + "</table>"))
    app = app_for_test()
    app.submit_answers = Mock(return_value=(12, 12))
    resolver = Mock()
    resolver.resolve.side_effect = AssertionError("manual-only table")
    service = object.__new__(Service)

    def wait(kind, payload):
        app.submit_answers.assert_not_called()
        assert kind == "manual"
        assert payload["table_headers"] == headers
        assert payload["table_prompt"] == "Match the categories"
        assert [f["options"][1] for f in payload["fields"]] == [
            f"B{row}" for row in range(3) for _ in headers
        ]
        return [[1]] * (12 if complete else 11)

    service._wait_for_review = wait
    result = PolyVSPTestRunner(app, resolver, submit=True, manual=service._manual).run(URL)
    if complete:
        assert result.attempts == 1
        assert app.submit_answers.call_args.args[2] == expected
    else:
        assert result.attempts == 0
        app.submit_answers.assert_not_called()

@responses.activate
def test_closed_partial_dropdowns_are_skipped_and_open_group_requires_review():
    from src.solvers.fallback_solver import FallbackSolver

    def field(block, n, label):
        return (
            f'<div class="wrapper-problem-response"><p>{label}</p>'
            f'<select id="input_{block}_{n}_1"><option value="default">Choose</option>'
            '<option value="a">A</option><option value="b">B</option></select></div>'
        )

    closed = wrapper(
        field("abc", 1, "Closed")
        + '<div class="submission-feedback">You have used 2 of 2 attempts</div>',
        closed=True,
        score=4,
        total=6,
    )
    closed = closed.replace("data-content=", 'data-attempts-used="2" data-content=')
    opened = wrapper(
        "<p>Instructions</p>"
        + field("bbb", 1, "First item")
        + field("bbb", 2, "Second item"),
        "bbb",
    )
    register_page(closed + opened)
    app = app_for_test()
    app.submit_answers = Mock(return_value=(2, 2))
    # Even available reference answers and a fallback cannot trigger auto-submission.
    solver = FallbackSolver(
        [
            PolyVSPSolver(
                data([("Instructions First item", "A"), ("Second item", "B")])
            ),
            Mock(),
        ]
    )
    solver.resolve_primary = Mock(side_effect=AssertionError())
    solver.resolve_remaining = Mock(side_effect=AssertionError())

    def review(number, problem):
        app.submit_answers.assert_not_called()
        assert number == 2
        assert [q.text for q in problem.questions] == [
            "Instructions\nFirst item",
            "Second item",
        ]
        return [[0], [1]]

    result = PolyVSPTestRunner(app, solver, submit=True, manual=review).run(URL)
    first, second = result.problems
    assert (first.status, first.reason, first.score, first.total) == (
        "skipped",
        "No attempts remaining",
        4,
        6,
    )
    assert second.status == "submitted" and result.attempts == 1
    assert app.submit_answers.call_args.args[2] == {
        "input_bbb_1_1": "a",
        "input_bbb_2_1": "b",
    }
