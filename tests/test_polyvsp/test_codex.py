import json
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import responses

from errors import NoSolutionFoundError
from src import config
from src.automation.polyvsp_test_runner import PolyVSPTestRunner, ProblemRunResult
from src.desktop.service import Bridge, Service
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.select import SelectQuestion
from src.providers.polyvsp.models import Resolution, SessionStats
from src.solvers.codex_solver import CodexSolver
from src.ui.solver_utils import build_polyvsp_solver, pick_solver_from_config
from tests.test_polyvsp.test_auto import (
    URL,
    app_for_test,
    choice_html,
    register_page,
    wrapper,
)
from tests.test_polyvsp.test_matching import choice, data


@pytest.fixture
def codex_env(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'userdata_dir', str(tmp_path))
    monkeypatch.setattr(config, 'config', {'llm-backend': 'codex'})
    monkeypatch.setattr('shutil.which', lambda name: 'C:/fake/codex.exe')
    return tmp_path


def response(answers, status='resolved', reason='Проверено по вопросу'):
    return {'id': 0, 'ocr_question': '', 'ocr_options': [], 'ocr_multiple': False, 'status': status, 'answers': answers, 'table': [], 'reason': reason}


def fake_cli(output, calls):
    def run(args, **kwargs):
        calls.append((args, kwargs))
        Path(args[args.index('--output-last-message') + 1]).write_text(json.dumps({'items': output if isinstance(output, list) else [output]}), encoding='utf-8')
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
    return run


def test_review_drafts_use_table_context_without_confirming(codex_env):
    service = Service()
    bridge = Bridge(service)
    stats = SessionStats()
    titles = ["Строка 1 · Слева", "Строка 1 · Справа"]
    problem = ProblemRunResult(
        block_id="abc", table_headers=["Слева", "Справа"], table_prompt="Общий вопрос",
        questions=[SelectQuestion(id=f"input_abc_{i}_1", text=title,
                                  options=[("A", "a"), ("B", "b")])
                   for i, title in enumerate(titles, 1)],
        resolutions=[Resolution(question=title) for title in titles],
    )
    events = []

    def wait(kind, payload):
        service.progress = {kind: payload, "ticket": "current"}
        assert bridge.suggest("previous").get("error")
        draft = bridge.suggest("current")
        assert [x["value"] for x in draft["drafts"]] == [[1], None]
        assert service.answer is None and not problem.answers
        assert bridge.suggest("current") == draft
        return False

    service._wait_for_review = Mock(side_effect=wait)
    with patch('subprocess.run', side_effect=fake_cli(
        [response(["B"]), dict(response(["Outside the list"]), id=1)], events
    )):
        assert service._manual(1, problem, stats=stats) is None
    assert len(events) == stats.llm_calls == 1
    assert 'Общий вопрос' in events[0][1]["input"]
    assert all(title in events[0][1]["input"] for title in titles)
    assert service._draft_problem is None


def test_codex_maps_reordered_options_and_reuses_cache(codex_env):
    calls = []
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=fake_cli(response(['A']), calls)):
        solver = CodexSolver()
        assert solver.solve(choice('Q', ['B', 'A'])) == ('input_abc_1_1', 'choice_1')
        assert solver.solve(choice('Q', ['B', 'A'])) == ('input_abc_1_1', 'choice_1')
    assert solver.request_count == 1 and len(calls) == 1
    args, kwargs = calls[0]
    assert args[args.index('--sandbox') + 1] == 'read-only'
    assert '--ephemeral' in args and '--ignore-user-config' in args
    assert 'shell_tool' in args and 'multi_agent' in args
    assert kwargs.get('shell', False) is False
    assert kwargs['timeout'] > 0 and 'Q' in kwargs['input']
    assert 'Q' not in args


def test_codex_uses_exact_option_text_not_legacy_fuzzy_guess(codex_env):
    calls = []
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=fake_cli(response(['Альфа']), calls)):
        solver = CodexSolver()
        with pytest.raises(NoSolutionFoundError):
            solver.solve(choice('Q', ['Альфа!', 'Бета']))


@pytest.mark.parametrize('answer', [response([], status='unresolved'), response(['A', 'B']),
                                   response(['Missing']), {'status': 'resolved', 'answers': 'A'}])
def test_codex_invalid_or_unresolved_outputs_never_become_answers(codex_env, answer):
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=fake_cli(answer, [])), pytest.raises(NoSolutionFoundError):
        CodexSolver().solve(choice('Q', ['A', 'B']))


def test_codex_supports_multiple_answers_and_fill(codex_env):
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=fake_cli(response(['A', 'B']), [])):
        assert CodexSolver().solve(choice('Q', ['B', 'A'], multiple=True)) == ('input_abc_1_1[]', ['choice_1', 'choice_0'])
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=fake_cli(response(['текст']), [])):
        assert CodexSolver().solve(FillQuestion(id='q', text='Other')) == ('q', 'текст')


@pytest.mark.parametrize('failure', [subprocess.TimeoutExpired('codex', 1), OSError('not executable')])
def test_codex_failures_are_reported_as_unresolved(codex_env, failure):
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=failure), pytest.raises(NoSolutionFoundError):
        CodexSolver().solve(FillQuestion(id='q', text='Q'))


def test_codex_nonzero_exit_does_not_log_cli_stderr(codex_env, caplog):
    with patch('src.solvers.codex_solver.subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'secret-credential')), pytest.raises(NoSolutionFoundError):
        CodexSolver().solve(FillQuestion(id='q', text='Q'))
    assert 'secret-credential' not in caplog.text


def test_backend_selection_is_lazy_and_can_use_chatgpt_auth(codex_env):
    solver = pick_solver_from_config()
    assert isinstance(solver, CodexSolver)
    fallback = build_polyvsp_solver(data([('Known', 'A')]))
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=AssertionError('unexpected model call')):
        assert fallback.resolve(FillQuestion(id='q', text='Known')).status == 'resolved'
    assert fallback.supports_images


def test_codex_image_attachments_are_passed_separately_from_question_prompt(codex_env):
    image = codex_env / 'portrait.png'
    image.write_bytes(b'fake-test-image')
    calls = []
    question = choice('Who?', ['A', 'B'])
    question.image_paths = [str(image)]
    with patch('src.solvers.codex_solver.subprocess.run', side_effect=fake_cli(response(['B']), calls)):
        assert CodexSolver().solve(question)[1] == 'choice_1'
    args, kwargs = calls[0]
    assert args[args.index('--image') + 1] == str(image)
    assert str(image) not in kwargs['input']


@responses.activate
def test_database_before_batch_and_subset_cache(codex_env, monkeypatch):
    app = app_for_test()
    events = []
    def submit(course, block, answers, **kwargs):
        events.append(block.block_id)
        return 1, 1
    monkeypatch.setattr(app, 'submit_answers', submit)
    monkeypatch.setattr('time.sleep', lambda seconds: None)
    register_page(''.join(wrapper(choice_html(text, block=b), b) for b, text in
                          [('aaa', 'Conflict'), ('bbb', 'Known'), ('ccc', 'Typo')]))
    solver = build_polyvsp_solver(data([('Known', 'A'), ('Conflict', 'A'), ('Conflict', 'B'), ('Typo', 'Ax')]))
    with patch('subprocess.run', side_effect=fake_cli([dict(response(['B']), id=1), response(['A'])], events)):
        report = PolyVSPTestRunner(app, solver, submit=True).run(URL)
        assert events[0] == 'bbb' and events[2:] == ['aaa', 'ccc']
        prompt = events[1][1]['input']
        assert 'Known' not in prompt and 'Conflict' in prompt and 'Ax' in prompt
        assert report.attempts == 3 and solver.stats.llm_calls == 1
        assert report.problems[2].answers == {'input_ccc_1_1': 'choice_0'}
        assert solver.resolve(choice('Typo', ['B', 'A'])).composed[1] == 'choice_0'
        assert len(events) == 4


@responses.activate
def test_codex_receives_case_from_adjacent_html_and_stops_at_problem(codex_env):
    case = (
        '<div class="vert"><div class="xblock" data-block-type="html">'
        '<p>Решите ситуационную задачу.</p><p>Заказчик не согласовал цель встречи.</p>'
        '</div></div>'
    )
    case_tail = (
        '<div class="vert"><div class="xblock" data-block-type="html">'
        '<p>Результаты остались невостребованными.</p></div></div>'
    )
    body = 'Какие ошибки были допущены?'
    first = f'<div class="vert">{wrapper(choice_html(body))}</div>'
    second = f'<div class="vert">{wrapper(choice_html(body, block="bbb"), "bbb")}</div>'
    register_page(case + case_tail + first + second)
    solver = build_polyvsp_solver(data([('Unrelated', 'A')]))
    events = []
    with patch('subprocess.run', side_effect=fake_cli(
        [response(['B']), dict(response([], status='unresolved'), id=1)], events
    )):
        report = PolyVSPTestRunner(app_for_test(), solver).run(URL)
    assert report.attempts == 0 and solver.stats.llm_calls == 1
    assert [p.status for p in report.problems] == ['preview', 'unresolved']
    first_text, second_text = [p.questions[0].text for p in report.problems]
    assert 'Заказчик не согласовал цель' in first_text
    assert 'Результаты остались невостребованными' in first_text
    assert second_text == body
    assert first_text.replace('\n', r'\n') in events[0][1]['input']


def test_ocr_rechecks_source_with_explicit_labels(codex_env):
    image = codex_env / 'exam.png'
    image.write_bytes(b'fake')
    q = choice('Image', ['2', '1'])
    q.image_paths = [str(image)]
    result = dict(response(['2']), ocr_question='Printed question',
                  ocr_options=[{'label': '1', 'text': 'Alpha'}, {'label': '2', 'text': 'Beta'}])
    solver = build_polyvsp_solver(data([('Printed question', 'Alpha')]))
    with patch('subprocess.run', side_effect=fake_cli(result, [])):
        answer = solver.resolve(q)
    assert answer.composed[1] == 'choice_1'
    assert 'polyvsp.ru' in answer.source and solver.stats.llm_calls == 1


def test_duplicate_ids_reject_batch(codex_env):
    with patch('subprocess.run', side_effect=fake_cli([response(['A']), response(['B'])], [])), pytest.raises(NoSolutionFoundError):
        CodexSolver().solve(choice('Q', ['A', 'B']))


@responses.activate
def test_mixed_fields_keep_primary_and_deduplicate_remaining(codex_env):
    register_page(wrapper(choice_html('Known') + choice_html('Missing', number=2) + choice_html('Missing', number=3)))
    solver = build_polyvsp_solver(data([('Known', 'A')]))
    events = []
    with patch('subprocess.run', side_effect=fake_cli(response(['B']), events)):
        report = PolyVSPTestRunner(app_for_test(), solver).run(URL)
    assert report.attempts == 0 and solver.stats.total == 3
    assert report.problems[0].answers == {'input_abc_1_1': 'choice_1', 'input_abc_2_1': 'choice_0', 'input_abc_3_1': 'choice_0'}
    prompt = events[0][1]['input']
    assert 'Known' not in prompt and prompt.count('Missing') == 1


@responses.activate
def test_early_stop_does_not_invoke_codex(codex_env, monkeypatch):
    app = app_for_test()
    monkeypatch.setattr(app, 'submit_answers', lambda *args, **kwargs: (0, 1))
    register_page(wrapper(choice_html('Missing')) + wrapper(choice_html('Known', block='bbb'), 'bbb'))
    solver = build_polyvsp_solver(data([('Known', 'A')]))
    with patch('subprocess.run', side_effect=AssertionError('unexpected model call')):
        report = PolyVSPTestRunner(app, solver, submit=True).run(URL)
    assert report.status == 'stopped' and report.attempts == 1 and solver.stats.llm_calls == 0


def test_windows_store_cli_outside_path(tmp_path):
    from src.solvers.codex_solver import _windows_codex
    exe = tmp_path / 'app/resources/codex.exe'
    exe.parent.mkdir(parents=True)
    exe.touch()
    with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, str(tmp_path) + '\n')) as run:
        assert _windows_codex() == str(exe)
    assert 'Get-AppxPackage -Name OpenAI.Codex' in run.call_args.args[0][-1]


def test_missing_cli_still_allows_cache_and_reports_reason(codex_env):
    solver = build_polyvsp_solver(data([('Known', 'A')]))
    with patch('subprocess.run', side_effect=fake_cli(response(['A']), [])):
        solver.resolve(choice('Cached', ['A', 'B']))
    solver = build_polyvsp_solver(data([('Known', 'A')]))
    with patch('shutil.which', return_value=None), patch('src.solvers.codex_solver._windows_codex', return_value=None):
        assert solver.resolve(choice('Cached', ['A', 'B'])).status == 'resolved'
        assert 'Codex CLI' in solver.resolve(choice('Absent', ['A', 'B'])).reason
        assert solver.stats.llm_calls == 0
