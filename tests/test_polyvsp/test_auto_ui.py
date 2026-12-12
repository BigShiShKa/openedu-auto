from unittest.mock import Mock, patch

import pytest
import responses

from src import config
from src.automation.polyvsp_test_runner import TestRunReport as RunReport
from src.providers.polyvsp.storage import PolyVSPStorage
from src.ui.polyvsp_auto import run_polyvsp_url
from tests.test_polyvsp.test_auto import URL, app_for_test, choice_html, posts, problem_url, register_page, wrapper
from tests.test_polyvsp.test_auto import SEQ_URL
from tests.test_polyvsp.test_matching import data
from tests.test_regressions import FakeLLM


@pytest.fixture
def local_source(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'userdata_dir', str(tmp_path))
    monkeypatch.setattr(config, 'config', {'polyvsp-course-url': 'https://polyvsp.ru/course/', 'polyvsp-fallback-llm': True})
    PolyVSPStorage(tmp_path / 'polyvsp_cache').save(data([('Q', 'A')]))


@responses.activate
def test_url_entry_defaults_to_preview_without_llm(local_source):
    register_page(wrapper(choice_html('Missing')))
    with patch('src.ui.solver_utils.pick_solver_from_config', side_effect=AssertionError('unexpected LLM')):
        report = run_polyvsp_url(URL, app=app_for_test())
    assert report.submit is False
    assert report.problems[0].status == 'unresolved'
    assert posts() == []


@responses.activate
def test_url_entry_can_submit_with_preexisting_authenticated_app(local_source):
    register_page(wrapper(choice_html()))
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    report = run_polyvsp_url(URL, submit=True, app=app_for_test())
    assert report.problems[0].status == 'submitted'
    assert len(posts()) == 1


@responses.activate
def test_llm_requires_explicit_run_opt_in(local_source):
    content = '<p>Missing</p><div class="wrapper-problem-response"><input type="text" id="input_abc_1_1" value=""></div>'
    register_page(wrapper(content))
    with patch('src.ui.solver_utils.pick_solver_from_config', return_value=FakeLLM()):
        report = run_polyvsp_url(URL, llm_fallback=True, app=app_for_test())
    assert report.problems[0].status == 'preview'
    assert report.problems[0].answers == {'input_abc_1_1': 'answer'}
    assert posts() == []


def test_url_is_checked_before_login_or_source_loading(local_source):
    with patch('src.ui.polyvsp_auto.ReferenceSession', side_effect=AssertionError('unexpected data load')):
        assert run_polyvsp_url('https://evil.org/test') is None


def test_main_routes_explicit_submit_flags_to_url_runner():
    import main
    report = RunReport(url=URL, submit=True)
    with patch('sys.argv', ['main.py', '--polyvsp-url', URL, '--submit']), patch('main.run_polyvsp_url', return_value=report) as run:
        main.main()
    run.assert_called_once_with(URL, submit=True, llm_fallback=False)


@pytest.mark.parametrize('flag', ['--submit', '--llm-fallback'])
def test_write_and_llm_flags_require_url(flag):
    import main
    with patch('sys.argv', ['main.py', flag]), pytest.raises(SystemExit) as error:
        main.main()
    assert error.value.code == 2


def test_terminal_login_uses_hidden_password_entry():
    from src.ui.menu import require_login
    app = Mock()
    app.app.has_login_data = False
    app.app.login.return_value = {'auth': 1}
    with patch('builtins.input', side_effect=['1', 'user']), patch('src.ui.menu.getpass', return_value='private password '):
        require_login(app)
    app.app.login.assert_called_once_with('user', 'private password ')


@responses.activate
@pytest.mark.parametrize('submit', [False, True])
def test_real_cli_preview_and_submission_with_mock_http(local_source, capsys, submit):
    import main
    register_page(wrapper(choice_html()))
    if submit:
        responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    argv = ['main.py', '--polyvsp-url', URL] + (['--submit'] if submit else [])
    bootstrap = Mock(app=app_for_test())
    with patch('sys.argv', argv), patch('src.ui.polyvsp_auto.OpenEduAutoSolver', return_value=bootstrap):
        main.main()
    assert len(posts()) == int(submit)
    output = capsys.readouterr().out
    assert 'Отправлено, полный балл' in output if submit else 'Готово к отправке' in output


@responses.activate
@pytest.mark.parametrize('mode,submit', [('1', False), ('2', True)])
def test_interactive_url_prompt_applies_selected_mode(local_source, mode, submit):
    from src.ui.polyvsp_auto import prompt_polyvsp_url
    register_page(wrapper(choice_html()))
    if submit:
        responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    with patch('builtins.input', side_effect=[URL, mode, 'n']):
        report = prompt_polyvsp_url(app_for_test())
    assert report.submit is submit
    assert len(posts()) == int(submit)


@responses.activate
@pytest.mark.parametrize('status,body', [(403, {'detail': 'forbidden'}),
                                       (200, {'developer_message': 'access unavailable'})])
def test_server_access_errors_are_reported_without_answer_posts(local_source, status, body):
    responses.get(SEQ_URL, status=status, json=body)
    assert run_polyvsp_url(URL, submit=True, app=app_for_test()) is None
    assert posts() == []


def test_preview_summary_distinguishes_ready_answers_from_actual_submissions(capsys):
    from src.automation.polyvsp_test_runner import ProblemRunResult
    from src.ui.polyvsp_auto import display_run_report
    report = RunReport(url=URL, problems=[
        ProblemRunResult(block_id='one', status='preview'),
        ProblemRunResult(block_id='two', status='preview'),
        ProblemRunResult(block_id='three', status='unresolved'),
        ProblemRunResult(block_id='four', status='skipped'),
    ])
    display_run_report(report)
    output = capsys.readouterr().out
    assert 'готово к отправке: 2' in output
    assert 'требуют проверки: 1' in output
    assert 'пропущено: 1' in output
    assert 'успешно отправлено: 0' in output
