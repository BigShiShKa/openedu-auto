import json
import warnings

import pytest
from bs4 import MarkupResemblesLocatorWarning

from errors import NoSolutionFoundError
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.match.abstract_match import CellData
from src.openedu.questions.match.fixed_match import FixedMatchQuestion
from src.openedu.questions.select import SelectQuestion
from src.providers.polyvsp.matcher import PolyVSPMatcher
from src.providers.polyvsp.normalization import normalize
from src.providers.polyvsp.parser import PolyVSPParser
from src.solvers.fallback_solver import FallbackSolver
from src.solvers.polyvsp_solver import PolyVSPSolver
from tests.fakes import DummySolver


def data(rows):
    html = '<table class="tablepress"><thead><tr><th>ВОПРОС</th><th>ОТВЕТ</th></tr></thead><tbody>'
    html += ''.join(f'<tr><td>{q}</td><td>{a}</td></tr>' for q, a in rows)
    return PolyVSPParser().parse(html + '</tbody></table>', 'https://polyvsp.ru/course/')


def choice(text, options, multiple=False):
    return ChoiceQuestion(id='input_abc_1_1', text=text, options=options,
                          ids=[f'input_abc_1_1_choice_{i}' for i in range(len(options))], multiple=multiple)


def test_normalization_preserves_meaning_and_inline_markup():
    assert normalize('<p>Ёлка&nbsp;«Да» — <b>не</b> 1917</p><button>Отправить</button>') == 'елка "да" - не 1917'
    assert normalize('Сло<b>во</b>') == 'слово'
    assert normalize('10 м²') != normalize('10 м2')
    assert normalize('не 1917') != normalize('1917')


@pytest.mark.parametrize('text,expected', [
    ('В каком году исполнилось/исполнится 100 лет?', 'в каком году исполнилось/исполнится 100 лет?'),
    ('https://polyvsp.ru/istrus2/', 'https://polyvsp.ru/istrus2/'),
    ('answers.txt', 'answers.txt'),
    ('Первый&nbsp;/&nbsp;второй &amp; третий', 'первый / второй & третий'),
])
def test_plain_text_is_not_mistaken_for_a_file(text, expected):
    with warnings.catch_warnings():
        warnings.simplefilter('error', MarkupResemblesLocatorWarning)
        assert normalize(text) == expected


def test_ui_label_words_can_be_legitimate_answers():
    solver = PolyVSPSolver(data([('Как называется команда сохранения?', 'Сохранить')]))
    assert solver.solve(FillQuestion(id='q', text='Как называется команда сохранения?')) == ('q', 'Сохранить')


def test_raw_then_normalized_then_fuzzy():
    matcher = PolyVSPMatcher(data([('Назовите самую длинную реку в мире', 'Нил')]).records)
    assert matcher.match('Назовите самую длинную реку в мире').method == 'raw'
    assert matcher.match('НАЗОВИТЕ\nсамую длинную реку в мире').method == 'normalized'
    result = matcher.match('Назовите самую длинную реку в мирe')
    assert result.status == 'matched' and result.method == 'fuzzy'
    assert result.similarity >= 95


@pytest.mark.parametrize('left,right', [
    ('Какое событие произошло в 1917 году?', 'Какое событие произошло в 1918 году?'),
    ('Какое событие НЕ произошло в этом государстве?', 'Какое событие произошло в этом государстве?'),
    ('Скорость равна 10 м/с', 'Скорость равна 100 м/с'),
    ('Расстояние равно 100 км', 'Расстояние равно 100 м'),
])
def test_fuzzy_rejects_changed_facts(left, right):
    assert PolyVSPMatcher(data([(left, 'Ответ')]).records).match(right).status == 'unresolved'


def test_fuzzy_review_and_close_runner_up():
    matcher = PolyVSPMatcher(data([('Назовите самую длинную реку в мире', 'Нил')]).records)
    assert matcher.match('Назовите самую длинную реку на земле').status == 'review'
    matcher = PolyVSPMatcher(data([('Назовите самую длинную реку в мирe', 'A'), ('Назовите самую длинную реку в мирa', 'B')]).records, margin=5)
    assert matcher.match('Назовите самую длинную реку в миру').status == 'unresolved'


def test_conflicting_answers_never_resolve():
    solver = PolyVSPSolver(data([('Q', 'A'), ('Q', 'B')]))
    result = solver.resolve(FillQuestion(id='q', text='Q'))
    assert result.status == 'unresolved' and result.match.record.conflicting
    with pytest.raises(NoSolutionFoundError):
        solver.solve(FillQuestion(id='q', text='Q'))


def test_reordered_multiple_and_single_choices():
    solver = PolyVSPSolver(data([('Q', 'Красный<br>Синий')]))
    assert solver.solve(choice('Q', ['Синий', 'Зелёный', 'Красный'], multiple=True)) == ('input_abc_1_1[]', ['choice_2', 'choice_0'])
    assert solver.resolve(choice('Q', ['Синий', 'Красный'])).status == 'unresolved'
    one = PolyVSPSolver(data([('Q', 'Синий')]))
    assert one.solve(choice('Q', ['Красный', 'Синий'])) == ('input_abc_1_1', 'choice_1')


def test_multiple_choice_handles_terminal_list_semicolons():
    solver = PolyVSPSolver(data([('Q', 'Первый факт<br>Второй факт')]))
    question = choice('Q', ['Второй факт;', 'Иной факт;', 'Первый факт;'], multiple=True)
    assert solver.solve(question) == ('input_abc_1_1[]', ['choice_2', 'choice_0'])


def test_multiple_choice_maps_sentence_slash_parts_to_distinct_options():
    solver = PolyVSPSolver(data([('Q', 'Первое событие произошло./Второе событие произошло.')]))
    question = choice('Q', ['Второе событие произошло.', 'Другой факт.', 'Первое событие произошло.'], multiple=True)
    assert solver.solve(question) == ('input_abc_1_1[]', ['choice_2', 'choice_0'])


def test_semicolon_fallback_rejects_multiple_equivalent_options():
    solver = PolyVSPSolver(data([('Q', 'Первый факт')]))
    assert solver.resolve(choice('Q', ['Первый факт;', 'Первый факт;;'], multiple=True)).status == 'unresolved'


@pytest.mark.parametrize('answer,options', [
    ('3/4', ['3', '4']),
    ('1914/1918', ['1914', '1918']),
    ('https://example.org/A./B', ['https://example.org/A.', 'B']),
    ('Первый/Второй', ['Первый', 'Второй']),
])
def test_ambiguous_slashes_are_not_inferred_as_multiple_answers(answer, options):
    solver = PolyVSPSolver(data([('Q', answer)]))
    assert solver.resolve(choice('Q', options, multiple=True)).status == 'unresolved'


def test_whole_option_precedes_sentence_slash_splitting():
    solver = PolyVSPSolver(data([('Q', 'Первый факт./Второй факт')]))
    question = choice('Q', ['Первый факт.', 'Первый факт./Второй факт', 'Второй факт'], multiple=True)
    assert solver.solve(question) == ('input_abc_1_1[]', ['choice_1'])


def test_ambiguous_whole_option_does_not_fall_back_to_sentence_parts():
    solver = PolyVSPSolver(data([('Q', 'Первый факт./Второй факт')]))
    question = choice('Q', ['Первый факт./Второй факт', 'ПЕРВЫЙ ФАКТ./ВТОРОЙ ФАКТ', 'Первый факт.', 'Второй факт'], multiple=True)
    assert solver.resolve(question).status == 'unresolved'


def test_sentence_slash_answers_are_not_expanded_for_single_choice():
    solver = PolyVSPSolver(data([('Q', 'Первый факт./Второй факт')]))
    assert solver.resolve(choice('Q', ['Первый факт.', 'Второй факт'])).status == 'unresolved'


def test_truncated_person_name_does_not_get_autocorrected():
    solver = PolyVSPSolver(data([('Q', 'И.И. Петро')]))
    assert solver.resolve(choice('Q', ['И.И. Петров', 'П.П. Иванов'])).status == 'unresolved'


def test_duplicate_options_and_number_only_hints_are_unresolved():
    solver = PolyVSPSolver(data([('Q', 'Синий')]))
    assert solver.resolve(choice('Q', ['Синий', 'СИНИЙ'])).status == 'unresolved'
    assert PolyVSPSolver(data([('Q', '2')])).resolve(choice('Q', ['A', 'B'])).status == 'unresolved'


def test_dropdown_does_not_take_first_similar_option():
    q = SelectQuestion(id='q', text='Q', options=[('Синий цвет', 'bad'), ('Синий цвет!', 'right')])
    assert PolyVSPSolver(data([('Q', 'Синий цвет!')])).solve(q) == ('q', 'right')


def test_fill_and_image_requirements():
    q = FillQuestion(id='q', text='Q')
    assert PolyVSPSolver(data([('Q', '1900')])).solve(q) == ('q', '1900')
    assert PolyVSPSolver(data([('Q', 'A<br>B')])).resolve(q).status == 'unresolved'
    assert PolyVSPSolver(data([('Q<img src="/map.png">', 'A')])).resolve(q).status == 'unresolved'


def test_table_with_explicit_row_labels_uses_compose():
    q = FixedMatchQuestion(id='q', text='Q', options=[('A', 'a'), ('B', 'b')], table=[
        [CellData(value=['Первая']), CellData(id='cell1')],
        [CellData(value=['Вторая']), CellData(id='cell2')]])
    result = PolyVSPSolver(data([('Q', 'Вторая → A<br>Первая → B')])).solve(q)
    assert json.loads(result[1]) == {'answer': {'cell1': ['b'], 'cell2': ['a']}}
    assert PolyVSPSolver(data([('Q', 'A<br>B')])).resolve(q).status == 'unresolved'


def test_fallback_is_lazy_and_retains_reason():
    calls = []
    def factory():
        calls.append(True)
        return DummySolver()
    primary = PolyVSPSolver(data([('Q', 'A')]))
    solver = FallbackSolver([primary, factory])
    assert solver.solve(choice('Q', ['A', 'B']))[1] == 'choice_0'
    assert calls == []
    assert solver.solve(choice('Absent', ['A', 'B']))[1] == 'choice_0'
    assert calls == [True]
    assert solver.last_resolution.source == 'DummySolver'
    assert solver.last_resolution.reason
    assert solver.stats.total == 2
    assert solver.stats.llm_answers == 1
    assert solver.review_only


def test_fallback_can_be_disabled():
    solver = FallbackSolver([PolyVSPSolver(data([('Q', 'A')]))])
    with pytest.raises(NoSolutionFoundError):
        solver.solve(choice('Absent', ['A', 'B']))
    assert solver.last_resolution.status == 'unresolved'


def test_radio_list_punctuation_requires_unique_option():
    solver = PolyVSPSolver(data([('Q', 'Alpha')]))
    assert solver.solve(choice('Q', ['Beta;', 'Alpha.']))[1] == 'choice_1'
    assert solver.resolve(choice('Q', ['Alpha;', 'Alpha.'])).status == 'unresolved'


def test_checkbox_index_summary_must_confirm_all_mapped_labels():
    solver = PolyVSPSolver(data([('Q', 'Alpha<br>Beta<br>13')]))
    assert solver.solve(choice('Q', ['Alpha;', 'Gamma;', 'Beta.'], multiple=True))[1] == ['choice_0', 'choice_2']
    assert solver.resolve(choice('Q', ['Alpha;', 'Beta;', 'Gamma.'], multiple=True)).status == 'unresolved'


@pytest.mark.parametrize('rows,options,expected', [
    (['1980', '1980 г.'], ['1978 г.', '1980 г.'], 'choice_1'),
    (['1980', 'А.Б. Иванов'], ['А.Б. Иванов', 'В.Г. Петров'], None),
    (['1980', '1981 г.'], ['1980 г.', '1981 г.'], None),
    (['1980', '1980 г.'], ['1980 г.', '1980'], None),
    (['1980', 'А.Б. Иванов'], ['А.Б. Иванов', '1980'], None),
    (['Иванов', 'Петров'], ['Иванов', 'Сидоров'], None),
    (['1980', '1980 г.'], ['1980–1981 гг.', '1982 г.'], None),
])
def test_exact_conflict_requires_one_compatible_radio_answer(rows, options, expected):
    solver = PolyVSPSolver(data([('Question', a) for a in rows]))
    result = solver.resolve(choice('Question', options))
    if expected:
        assert result.composed == ('input_abc_1_1', expected)
        assert result.answer == [options[int(expected[-1])]]
        assert result.reason
    else:
        assert result.status == 'unresolved'
    assert solver.resolve(choice('Question', options, multiple=True)).status == 'unresolved'
