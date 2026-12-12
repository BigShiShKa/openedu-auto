from unittest.mock import Mock, patch

import pytest
from bs4 import BeautifulSoup

from errors import ConfigError, NoSolutionFoundError
from src import config
from src.automation.autosolver import OpenEduAutoSolver
from src.openedu.ids import CourseID
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.fill import FillQuestion
from src.ui.solver_utils import build_polyvsp_solver, pick_solver_from_config
from tests.fakes import DummyDescriber
from tests.test_polyvsp.test_matching import data
from src.solvers.polyvsp_solver import PolyVSPSolver


def test_missing_settings_preserve_legacy_defaults(monkeypatch):
    monkeypatch.setattr(config, 'config', {})
    settings = config.get_polyvsp_settings()
    assert not settings.enabled
    assert settings.review_only
    assert settings.cache_ttl_hours == 168
    with patch('src.ui.solver_utils.GenericOpenAISolver') as ctor:
        pick_solver_from_config()
        ctor.assert_called_once_with(model='gpt-5-nano')


@pytest.mark.parametrize('bad', [
    {'polyvsp-course-url': 'https://evil.org/'},
    {'polyvsp-cache-ttl-hours': -1},
    {'polyvsp-cache-ttl-hours': float('nan')},
    {'polyvsp-match-threshold': 101},
    {'polyvsp-match-threshold': 80, 'polyvsp-review-threshold': 90},
    {'polyvsp-enabled': 'true'},
    {'polyvsp-retries': 100},
    {'polyvsp-review-only': False},
])
def test_settings_validation(monkeypatch, bad):
    monkeypatch.setattr(config, 'config', bad)
    with pytest.raises(ConfigError):
        config.get_polyvsp_settings()


def test_polyvsp_builder_is_lazy_and_can_disable_fallback(monkeypatch):
    monkeypatch.setattr(config, 'config', {'polyvsp-enabled': True, 'polyvsp-fallback-llm': False})
    with patch('src.ui.solver_utils.pick_solver_from_config') as llm:
        solver = build_polyvsp_solver(data([('Q', 'A')]))
        assert solver.resolve(FillQuestion(id='q', text='Q')).status == 'resolved'
        assert solver.resolve(FillQuestion(id='q', text='Absent')).status == 'unresolved'
        llm.assert_not_called()


def test_reference_cannot_submit_or_mark_completed():
    solver = PolyVSPSolver(data([('Q', 'A')]))
    app = OpenEduAutoSolver(solver, DummyDescriber())
    app.app = Mock()
    assert app.mark_completion is False
    with pytest.raises(NoSolutionFoundError):
        app.process_problem(CourseID('org', 'course', 'run'), [FillQuestion(id='q', text='Q')])
    app.app.submit_answers.assert_not_called()
    app.app.mark_block_as_completed.assert_not_called()


def test_choice_cardinality_is_read_without_changing_serialization():
    html = '<div><div><legend>Q</legend><label>A</label><input id="input_abc_1_1_choice_0" type="checkbox"></div></div>'
    question = ChoiceQuestion.parse(BeautifulSoup(html, 'html.parser'))
    assert question.multiple is True
    assert 'multiple' not in question.model_dump()


def test_standalone_reference_does_not_log_into_openedu():
    import main
    with patch('sys.argv', ['main.py', '--polyvsp']), patch('main.polyvsp_menu') as menu, patch('main.require_login') as login:
        main.main()
    menu.assert_called_once()
    login.assert_not_called()
