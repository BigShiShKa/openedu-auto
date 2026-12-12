from unittest.mock import Mock, patch

import pytest
import responses

from errors import NoSolutionFoundError, UnsupportedProblemType, WrongAnswer
from src.automation.autosolver import OpenEduAutoSolver
from src.openedu.api import OpenEduAPI
from src.openedu.ids import CourseID, ProblemBlockID
from src.openedu.local_api_storage import DummyApiStorage
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.unsupported import UnsupportedQuestion
from src.solvers.consensus import get_most_common_solution, merge_tables
from src.solvers.consensus import ConsensusSolver
from src.solvers.llm_solver import LLMSolver
from tests.fakes import DummyDescriber, DummySolver


class FakeLLM(LLMSolver):
    cache_fn = 'unused.json'

    def load_cache(self):
        return {}

    def save_cache(self, data):
        pass

    def make_gpt_request(self, query, **kwargs):
        return 'answer'


def test_llm_waits_remaining_interval():
    solver = FakeLLM()
    solver.last_described = 100
    with patch('src.solvers.llm_solver.time.monotonic', return_value=101), patch('src.solvers.llm_solver.time.sleep') as sleep:
        solver.get_answer('new question')
    sleep.assert_called_once_with(4)


def test_two_model_disagreement_is_not_majority():
    assert get_most_common_solution([('q', ['A']), ('q', ['B'])]) == ('q', [])
    with pytest.raises(NoSolutionFoundError):
        merge_tables([('q', '{"answer":{"cell":["a"]}}'), ('q', '{"answer":{"cell":["b"]}}')])


def test_unsupported_uses_existing_exception():
    with pytest.raises(UnsupportedProblemType):
        DummySolver().solve(UnsupportedQuestion(id='q', text='unsupported'))


def test_failed_problem_is_not_marked_complete():
    app = OpenEduAutoSolver(DummySolver(), DummyDescriber())
    app.app = Mock()
    app.app.is_block_solved.return_value = False
    app.app.submit_answers.return_value = (0, 1)
    app.solver = Mock()
    app.solver.review_only = False
    app.solver.solve.return_value = ('input_abc_1_1', 'a')
    with pytest.raises(WrongAnswer):
        app.process_problem(CourseID('org', 'course', 'run'), [FillQuestion(id='input_abc_1_1', text='Q')])
    app.app.mark_block_as_completed.assert_not_called()


@responses.activate
def test_submission_invalidates_html_and_does_not_mark_failed():
    storage = DummyApiStorage()
    api = OpenEduAPI(storage)
    api.refreshed = True
    api.session.cookies.set('csrftoken', 'token', domain='courses.openedu.ru')
    course = CourseID('org', 'course', 'run')
    block = ProblemBlockID(course_id=course, block_id='abc', block_type='problem')
    storage.cache['https://courses.openedu.ru/xblock/vertical'] = 'old answer state'
    responses.post(f'https://courses.openedu.ru/courses/course-v1:{course}/xblock/{block}/handler/xmodule_handler/problem_check', json={'current_score': 0, 'total_possible': 1})
    assert api.problem_check(course, block, {}) == (0, 1)
    assert block not in storage.solved
    assert not storage.cache


@responses.activate
def test_persisted_html_is_revalidated_then_expires():
    storage = DummyApiStorage()
    url = 'https://courses.openedu.ru/xblock/vertical'
    storage.cache[url] = 'persisted stale page'
    api = OpenEduAPI(storage)
    api.refreshed = True
    responses.get(url, body='fresh')
    with patch('src.openedu.api.time.monotonic', return_value=100):
        assert api.get(url) == 'fresh'
        assert api.get(url) == 'fresh'
    assert len(responses.calls) == 1
    with patch('src.openedu.api.time.monotonic', return_value=401):
        assert api.get(url) == 'fresh'
    assert len(responses.calls) == 2


def test_missing_model_does_not_create_two_model_consensus():
    good, missing = Mock(), Mock()
    good.solve.return_value = ('q', 'a')
    missing.solve.side_effect = NoSolutionFoundError('unavailable')
    with pytest.raises(NoSolutionFoundError):
        ConsensusSolver([good, missing], negotiation='most-common').solve(FillQuestion(id='q', text='Q'))


def test_known_api_keys_and_cookie_headers_are_redacted(monkeypatch):
    from src import config
    from src.log import RedactingFormatter
    import logging

    monkeypatch.setattr(config, 'config', {'openai-key': 'sensitive-test-key'})
    record = logging.LogRecord('test', logging.WARNING, '', 1,
                               'upstream error sensitive-test-key; Cookie: session=private-value', (), None)
    text = RedactingFormatter('%(message)s').format(record)
    assert 'sensitive-test-key' not in text
    assert 'private-value' not in text
