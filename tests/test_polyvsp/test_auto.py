import html
import json
from unittest.mock import Mock
from urllib.parse import parse_qs

import pytest
import requests
import responses

from src.automation.polyvsp_test_runner import PolyVSPTestRunner, parse_test_url
from src.openedu.api import OpenEduAPI
from src.openedu.local_api_storage import DummyApiStorage
from src.openedu.oed_parser import OpenEduParser
from src.openedu.openedu import OpenEdu
from src.solvers.polyvsp_solver import PolyVSPSolver
from tests.fakes import DummyDescriber
from tests.test_polyvsp.test_matching import data

COURSE = 'spbstu+RUSHIS2+fall_2026'
SEQ = f'block-v1:{COURSE}+type@sequential+block@455169075d4946649f4e2bab89e8854f'
VERT = f'block-v1:{COURSE}+type@vertical+block@94a079896b254d099e840eacfdaa034f'
URL = f'https://apps.openedu.ru/learning/course/course-v1:{COURSE}/{SEQ}/{VERT}'
VERT_URL = f'https://courses.openedu.ru/xblock/{VERT}'
SEQ_URL = f'https://courses.openedu.ru/api/courseware/sequence/{SEQ}'


def problem_url(block='abc'):
    return f'https://courses.openedu.ru/courses/course-v1:{COURSE}/xblock/block-v1:{COURSE}+type@problem+block@{block}/handler/xmodule_handler/problem_check'


def choice_html(text='Q', options=('B', 'A'), block='abc', number=1, multiple=False):
    kind = 'checkbox' if multiple else 'radio'
    fields = ''.join(f'<input type="{kind}" class="input-{kind}" id="input_{block}_{number}_1_choice_{i}"><label>{option}</label>' for i, option in enumerate(options))
    return f'<p>{text}</p><div class="wrapper-problem-response"><div><fieldset>{fields}</fieldset></div></div>'


def wrapper(content, block='abc', *, score=0, total=1, closed=False):
    disabled = ' disabled' if closed else ''
    inner = f'<div class="problem">{content}</div><button class="submit"{disabled}>Отправить</button>'
    return f'<div class="problems-wrapper" data-problem-id="block-v1:{COURSE}+type@problem+block@{block}" data-problem-score="{score}" data-problem-total-possible="{total}" data-content="{html.escape(inner, quote=True)}"></div>'


def app_for_test():
    app = object.__new__(OpenEdu)
    app.storage = DummyApiStorage()
    app.parser = OpenEduParser(DummyDescriber())
    app._api = object.__new__(OpenEduAPI)
    app._api.api_storage = app.storage
    app._api.session = requests.Session()
    app._api.session.cookies.set('csrftoken', 'fake-test-token', domain='courses.openedu.ru')
    app._api.refreshed = True
    app._api._html_fetched_at = {}
    app._api.auth = Mock()
    return app


def register_page(content, *, proctored=False, other=False):
    responses.get(SEQ_URL, json={
        'is_proctored': proctored, 'gated_content': {'prereq_id': None},
        'items': [{'id': VERT if not other else VERT.replace('94a079896b254d099e840eacfdaa034f', 'other'),
                   'page_title': 'Тест', 'type': 'problem', 'graded': True, 'complete': False}],
    })
    if not proctored and not other:
        responses.get(VERT_URL, body=content)


def posts():
    return [call for call in responses.calls if call.request.method == 'POST']


def test_actual_user_url_is_parsed_and_bound_to_one_course():
    course, seq, vert = parse_test_url(URL)
    assert str(course) == COURSE and str(seq) == SEQ and str(vert) == VERT


@pytest.mark.parametrize('bad', [
    URL.replace('https:', 'http:'), URL.replace('apps.openedu.ru', 'evil.org'),
    URL.replace('apps.openedu.ru', 'apps.openedu.ru.evil.org'),
    URL.replace('apps.openedu.ru', 'user:pass@apps.openedu.ru'),
    URL.replace('apps.openedu.ru', 'apps.openedu.ru:444'),
    URL.replace('+type@vertical+', '+type@problem+'),
    URL.replace(f'/{VERT}', '/' + VERT.replace('spbstu+', 'other+')),
    URL + '?token=secret', URL + '/extra',
])
def test_invalid_urls_fail_before_requests(bad):
    with pytest.raises(ValueError):
        parse_test_url(bad)


@responses.activate
def test_preview_is_default_and_has_no_submission_or_completion():
    register_page(wrapper(choice_html()))
    app = app_for_test()
    report = PolyVSPTestRunner(app, PolyVSPSolver(data([('Q', 'A')]))).run(URL)
    assert report.problems[0].status == 'preview'
    assert report.problems[0].answers == {'input_abc_1_1': 'choice_1'}
    assert posts() == []
    assert app.storage.solved == set()
    assert len(responses.calls) == 2


@responses.activate
@pytest.mark.parametrize('multiple,source,expected', [
    (False, 'A', {'input_abc_1_1': ['choice_1']}),
    (True, 'A<br>B', {'input_abc_1_1[]': ['choice_1', 'choice_0']}),
])
def test_submits_one_complete_payload_and_uses_server_score(multiple, source, expected):
    register_page(wrapper(choice_html(multiple=multiple)))
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    app = app_for_test()
    report = PolyVSPTestRunner(app, PolyVSPSolver(data([('Q', source)])), submit=True).run(URL)
    assert report.problems[0].status == 'submitted'
    assert report.problems[0].score == 1
    assert len(posts()) == 1
    assert parse_qs(posts()[0].request.body) == expected
    assert all('/publish_completion' not in call.request.url for call in responses.calls)


@responses.activate
def test_unknown_field_prevents_partial_problem_submission_but_next_problem_runs():
    content = wrapper(choice_html() + choice_html('Missing', number=2))
    content += wrapper(choice_html(block='def'), block='def')
    register_page(content)
    responses.post(problem_url('def'), json={'current_score': 1, 'total_possible': 1})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert [p.status for p in report.problems] == ['unresolved', 'submitted']
    assert len(posts()) == 1 and posts()[0].request.url == problem_url('def')


@responses.activate
@pytest.mark.parametrize('content', [
    wrapper(choice_html(), score=1), wrapper(choice_html(), closed=True),
])
def test_complete_or_closed_problems_do_not_consume_attempts(content):
    register_page(content)
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'skipped'
    assert posts() == []


@responses.activate
@pytest.mark.parametrize('proctored,other', [(True, False), (False, True)])
def test_proctored_or_unlisted_vertical_is_never_fetched(proctored, other):
    register_page('', proctored=proctored, other=other)
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.status == 'blocked'
    assert len(responses.calls) == 1 and posts() == []


@responses.activate
def test_stale_html_and_local_solved_marker_do_not_override_server():
    register_page(wrapper(choice_html()))
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    app = app_for_test()
    app.storage.cache[VERT_URL] = wrapper(choice_html(), score=1)
    app._api._html_fetched_at[VERT_URL] = 10**20
    app.storage.solved.add('block-v1:' + COURSE + '+type@problem+block@abc')
    report = PolyVSPTestRunner(app, PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'submitted'
    assert len(responses.calls) == 3


@responses.activate
def test_duplicate_wrapper_is_not_submitted_twice():
    register_page(wrapper(choice_html()) * 2)
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert len(posts()) == 1
    assert [p.status for p in report.problems] == ['submitted', 'skipped']


@responses.activate
@pytest.mark.parametrize('body,status', [({'current_score': 0, 'total_possible': 1}, 'incorrect'),
                                         ({'error': 'attempt limit'}, 'error')])
def test_failed_score_stops_without_retrying_or_marking_complete(body, status):
    register_page(wrapper(choice_html()) + wrapper(choice_html(block='def'), block='def'))
    responses.post(problem_url(), json=body)
    app = app_for_test()
    report = PolyVSPTestRunner(app, PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == status
    assert report.status == 'stopped'
    assert len(posts()) == 1
    assert not app.storage.solved


@responses.activate
def test_network_failure_during_post_is_not_retried():
    register_page(wrapper(choice_html()))
    responses.post(problem_url(), body=requests.Timeout('uncertain outcome'))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.status == 'stopped'
    assert report.problems[0].status == 'error'
    assert len(posts()) == 1


@responses.activate
def test_unsupported_problem_does_not_hide_the_next_supported_problem():
    unsupported = '<div class="wrapper-problem-response"><input type="hidden" id="unsupported"></div>'
    register_page(wrapper(unsupported) + wrapper(choice_html(block='def'), block='def'))
    responses.post(problem_url('def'), json={'current_score': 1, 'total_possible': 1})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert [p.status for p in report.problems] == ['unresolved', 'submitted']
    assert len(posts()) == 1


@responses.activate
def test_text_and_dropdown_fields_are_submitted_together():
    content = '<p>Text</p><div class="wrapper-problem-response"><input type="text" id="input_abc_1_1" value=""></div>'
    content += '<p>Select</p><div class="wrapper-problem-response"><select id="input_abc_2_1"><option value="default">—</option><option value="right">A</option></select></div>'
    register_page(wrapper(content))
    responses.post(problem_url(), json={'current_score': 2, 'total_possible': 2})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Text', 'answer'), ('Select', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'submitted'
    assert parse_qs(posts()[0].request.body) == {'input_abc_1_1': ['answer'], 'input_abc_2_1': ['right']}


@responses.activate
def test_question_ids_must_belong_to_wrapper_problem():
    register_page(wrapper(choice_html(block='other')))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'unresolved'
    assert posts() == []


@responses.activate
def test_table_is_submitted_with_every_cell_mapped():
    content = '''<div class="matching_table"><p>Match</p><table>
    <tr><th>Строка</th><th>Ответ</th></tr>
    <tr><td class="conf-text">Первая</td><td class="conf-answers-place" id="cell1"></td></tr>
    <tr><td class="conf-text">Вторая</td><td class="conf-answers-place" id="cell2"></td></tr></table>
    <div class="conf-answers-place"><div class="conf-item conf-draggable" id="option_a">A</div>
    <div class="conf-item conf-draggable" id="option_b">B</div></div>
    <div class="wrapper-problem-response"><input id="input_abc_1_1" value=""></div></div>'''
    register_page(wrapper(content))
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Match', 'Первая → B<br>Вторая → A')])), submit=True).run(URL)
    assert report.problems[0].status == 'submitted'
    value = parse_qs(posts()[0].request.body)['input_abc_1_1'][0]
    assert json.loads(value) == {'answer': {'cell1': ['option_b'], 'cell2': ['option_a']}}


@responses.activate
def test_submission_redirect_is_not_followed():
    register_page(wrapper(choice_html()))
    responses.post(problem_url(), status=302, headers={'Location': 'https://evil.org/receive'})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.status == 'stopped' and len(posts()) == 1
    assert not any('evil.org' in call.request.url for call in responses.calls)


@responses.activate
def test_image_dependent_problem_requires_review():
    register_page(wrapper(choice_html('<img src="/map.png">Q')))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'unresolved'
    assert posts() == []


@responses.activate
def test_ui_question_header_does_not_change_question_matching():
    register_page(wrapper('<h3 class="problem-header">Вопрос 1</h3>' + choice_html()))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')]))).run(URL)
    assert report.problems[0].status == 'preview'
    assert report.problems[0].resolutions[0].match.method == 'raw'


@responses.activate
def test_question_text_can_live_entirely_in_the_problem_header():
    content = '<h3 class="hd hd-3 problem-header">Q</h3>' + choice_html(text='').replace('<p></p>', '')
    register_page(wrapper(content))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')]))).run(URL)
    assert report.problems[0].status == 'preview'
    assert report.problems[0].resolutions[0].question == 'Q'
    assert report.problems[0].answers == {'input_abc_1_1': 'choice_1'}
    assert posts() == []


@responses.activate
def test_header_only_question_can_submit_its_resolved_answer():
    content = '<h3 class="problem-header">В каком году основан город Пример?</h3>'
    content += choice_html(text='', options=('1901', '1900')).replace('<p></p>', '')
    register_page(wrapper(content))
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('В каком году основан город Пример?', '1900')])), submit=True).run(URL)
    assert report.problems[0].status == 'submitted'
    assert parse_qs(posts()[0].request.body) == {'input_abc_1_1': ['choice_1']}


@responses.activate
@pytest.mark.parametrize("instruction", [
    "Возможен множественный ответ",
    "(ВЫБЕРИТЕ НЕСКОЛЬКО ПРАВИЛЬНЫХ ОТВЕТОВ)",
])
def test_choice_instructions_do_not_hide_the_question_header(instruction):
    content = '<h3 class="problem-header">Что делают на этапе закрытия?</h3>'
    register_page(wrapper(content + choice_html(instruction, multiple=True)))
    solver = PolyVSPSolver(data([("Что делают на этапе закрытия?", "A")]))
    report = PolyVSPTestRunner(app_for_test(), solver).run(URL)
    assert report.problems[0].answers == {"input_abc_1_1[]": ["choice_1"]}
    assert report.problems[0].questions[0].text == "Что делают на этапе закрытия?"
    assert posts() == []


@responses.activate
def test_generic_header_is_not_a_substitute_for_missing_question_text():
    content = '<h3 class="problem-header">Вопрос 1</h3>' + choice_html(text='').replace('<p></p>', '')
    register_page(wrapper(content))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Вопрос 1', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'unresolved'
    assert 'текст вопроса' in report.problems[0].reason.lower()
    assert posts() == []


@responses.activate
def test_shared_header_does_not_assign_the_same_question_to_multiple_empty_fields():
    content = '<h3 class="problem-header">Q</h3>' + choice_html(text='').replace('<p></p>', '')
    content += choice_html(text='', number=2).replace('<p></p>', '')
    register_page(wrapper(content))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'unresolved'
    assert posts() == []


@responses.activate
@pytest.mark.parametrize('score,total', [(2, 1), (float('inf'), 1), (True, True)])
def test_invalid_server_score_never_marks_a_problem_solved(score, total):
    register_page(wrapper(choice_html()))
    responses.post(problem_url(), json={'current_score': score, 'total_possible': total})
    app = app_for_test()
    report = PolyVSPTestRunner(app, PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'error'
    assert not app.storage.solved
    assert len(posts()) == 1


@responses.activate
def test_gated_sequence_does_not_fetch_or_submit_the_vertical():
    responses.get(SEQ_URL, json={
        'is_proctored': False, 'gated_content': {'prereq_id': 'required', 'gated': True},
        'items': [{'id': VERT, 'page_title': 'Locked test', 'type': 'problem', 'graded': True, 'complete': False}],
    })
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.status == 'blocked'
    assert len(responses.calls) == 1


@responses.activate
def test_error_payload_with_score_is_not_treated_as_success():
    register_page(wrapper(choice_html()))
    responses.post(problem_url(), json={'error': 'closed', 'current_score': 1, 'total_possible': 1})
    app = app_for_test()
    report = PolyVSPTestRunner(app, PolyVSPSolver(data([('Q', 'A')])), submit=True).run(URL)
    assert report.problems[0].status == 'error'
    assert not app.storage.solved


@responses.activate
@pytest.mark.parametrize('title', ['Выберите города', 'Вопрос 3'])
def test_choice_instruction_is_not_the_question(title):
    register_page(wrapper(f'<h3 class="problem-header">{title}</h3>' + choice_html('(несколько вариантов ответа)',multiple=True)))
    solver=PolyVSPSolver(data([('Выберите города','A'),('(несколько вариантов ответа)','B')]))
    r=PolyVSPTestRunner(app_for_test(),solver).run(URL).problems[0]
    assert r.answers==({'input_abc_1_1[]':['choice_1']} if title=='Выберите города' else {})


@responses.activate
@pytest.mark.parametrize('answer', ['21','12'])
def test_format_line_excluded_and_incorrect_fill_never_repeated(answer):
    body='<h3 class="problem-header">Сопоставьте:</h3><p>Ответ запишите в формате: 12</p><p>А) Пример 1</p><p>Б) Пример 2</p>'
    body+='<div class="wrapper-problem-response"><input type="text" id="input_abc_1_1" value="12"></div>'
    register_page(wrapper(body).replace('data-problem-id=', 'data-attempts-used="1" data-problem-id='))
    solver=PolyVSPSolver(data([('Сопоставьте: А) Пример 1 Б) Пример 2',answer)]))
    r=PolyVSPTestRunner(app_for_test(),solver).run(URL).problems[0]
    assert r.resolutions[0].answer==[answer]
    assert r.status==('preview' if answer=='21' else 'unresolved')
    assert not posts()


@responses.activate
def test_rest_of_batch_is_assembled_before_stop():
    from src.solvers.fallback_solver import FallbackSolver
    from tests.fakes import DummySolver
    register_page(wrapper(choice_html())+wrapper(choice_html('Other',block='bbb'),'bbb'))
    app=app_for_test()
    app.submit_answers=Mock(return_value=(0,1))
    solver=FallbackSolver([PolyVSPSolver(data([('Unrelated','A')])),DummySolver()])
    report=PolyVSPTestRunner(app,solver,submit=True).run(URL)
    assert report.attempts==1 and report.status=='stopped'
    assert report.problems[1].status=='preview'


@responses.activate
def test_inline_fields_keep_text_on_both_sides_and_wait_for_confirmation():
    def field(n, before, after):
        return (
            f'<div class="inline" role="group"><p>{before}'
            f'<div class="capa_inputtype inline textline"><input type="text" id="input_abc_{n}_1">'
            f'<span class="status">unanswered</span></div>{after}</p></div>'
        )

    register_page(wrapper(field(2, 'Before', 'between') + field(3, 'and', 'after')))
    responses.post(problem_url(), json={'current_score': 1, 'total_possible': 1})

    def review(number, problem):
        assert number == 1 and not posts()
        assert [' '.join(q.text.split()) for q in problem.questions] == [
            'Before [пропуск 1] between and [пропуск 2] after Заполните пропуск 1.',
            'Before [пропуск 1] between and [пропуск 2] after Заполните пропуск 2.',
        ]
        return ['first', 'second']

    solver = Mock()
    solver.resolve.side_effect = AssertionError('Inline fields require manual review')
    report = PolyVSPTestRunner(app_for_test(), solver, submit=True, manual=review).run(URL)
    assert report.attempts == 1
    assert report.problems[0].answers == {'input_abc_2_1': 'first', 'input_abc_3_1': 'second'}


@responses.activate
def test_open_assessment_is_reported_as_external_with_no_submission():
    register_page('<div class="xblock-student_view-openassessment"><ol class="openassessment__steps">'
                  '<li class="step--response"></li></ol></div>')
    report = PolyVSPTestRunner(app_for_test(), Mock(), submit=True).run(URL)
    assert report.status == 'external'
    assert report.attempts == 0 and not report.problems and not posts()
