"""Resolve one OpenEdu vertical and submit only through explicit per-run opt-in."""

import json
import logging
import math
import re
import time
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, Tag
from requests import RequestException

from errors import GenericOpenEduError, NoSolutionFoundError, UnsupportedProblemType
from src import config
from src.images.openedu_images import OpenEduImageStore
from src.openedu.ids import (
    BlockID,
    CourseID,
    ProblemBlockID,
    SequentialBlockID,
    VerticalBlockID,
)
from src.openedu.openedu import OpenEdu
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.match.abstract_match import AbstractMatchQuestion
from src.openedu.questions.question import Question
from src.openedu.questions.select import SelectQuestion
from src.openedu.utils import extract_quest_id, parse_page_url
from src.providers.polyvsp.models import Resolution
from src.providers.polyvsp.normalization import plain_text
from src.solvers.fallback_solver import FallbackSolver
from src.solvers.utils import extract_choice_from_id

logger = logging.getLogger(__name__)
AnswerPayload = dict[str, str | list[str]]


class RunCancelled(Exception):
    """Stop between requests and preserve the current report."""


class Resolver(Protocol):
    def resolve(self, question: Question) -> Resolution: ...


@dataclass
class ProblemRunResult:
    block_id: str
    status: Literal['preview', 'submitted', 'unresolved', 'skipped', 'incorrect', 'error'] = 'unresolved'
    reason: str = ''
    answers: AnswerPayload = field(default_factory=dict)
    questions: list[Question] = field(default_factory=list, repr=False)
    rejected_fill: str | None = field(default=None, repr=False)
    manual_only: bool = False
    table_headers: list[str] = field(default_factory=list)
    table_prompt: str = ''
    resolutions: list[Resolution] = field(default_factory=list)
    score: float | None = None
    total: float | None = None


@dataclass
class TestRunReport:
    url: str
    submit: bool = False
    status: Literal['complete', 'blocked', 'stopped', 'external'] = 'complete'
    reason: str = ''
    problems: list[ProblemRunResult] = field(default_factory=list)
    initial_full: list[bool] = field(default_factory=list)
    attempts: int = 0
    elapsed: float = 0


def parse_test_url(url: str) -> tuple[CourseID, SequentialBlockID, VerticalBlockID]:
    """Validate the pasted URL before any login, network request or write."""
    parts = urlsplit(url)
    if (parts.scheme != 'https' or parts.hostname != 'apps.openedu.ru'
            or parts.username is not None or parts.password is not None
            or parts.port not in {None, 443} or parts.query or parts.fragment
            or any(c.isspace() or c == '\\' for c in url)):
        raise ValueError('Expected an HTTPS test URL on apps.openedu.ru without credentials or query')
    path = unquote(parts.path).rstrip('/')
    if not re.fullmatch(r'/learning/course/course-v1:[\w+]+/block-v1:[\w+]+\+type@sequential\+block@[\w-]+/block-v1:[\w+]+\+type@vertical\+block@[\w-]+', path):
        raise ValueError('Expected a complete OpenEdu sequence/vertical URL')
    course, seq, vert = parse_page_url('https://apps.openedu.ru' + path)
    if seq.type != 'sequential' or vert.type != 'vertical' or seq.course_id != course or vert.course_id != course:
        raise ValueError('Course and block IDs in the URL do not match')
    return course, seq, vert


def _number(value: object) -> float | None:
    try:
        result = float(str(value))
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def _closed_reason(wrapper: Tag, inner: BeautifulSoup) -> str:
    if is_full(wrapper):
        return 'Already fully solved according to the current server page'
    allowed = _number(wrapper.get('data-attempts-allowed') or wrapper.get('data-max-attempts'))
    used = _number(wrapper.get('data-attempts-used'))
    if allowed is None and used is not None:
        feedback = inner.select_one('.submission-feedback')
        if feedback is not None:
            count = re.match(r'You have used (\d+) of (\d+) attempts?\b',
                             feedback.get_text(' ', strip=True), re.IGNORECASE)
            if count and int(count[1]) == used:
                allowed = int(count[2])
    if allowed is not None and used is not None and allowed > 0 and used >= allowed:
        return 'No attempts remaining'
    button = inner.select_one('button.submit, input.submit')
    if button is None:
        return 'Submit control is not available'
    if ('disabled' in button.attrs or str(button.get('aria-disabled', '')).lower() == 'true'
            or str(button.get('data-should-enable-submit-button', 'true')).lower() == 'false'):
        return 'Server page has disabled submission'
    return ''


def _header_question_text(inner: BeautifulSoup) -> str:
    header = inner.select_one('.problem-header')
    if header is None:
        return ''
    text = plain_text(str(header))
    if re.fullmatch(
        r'(?:(?:вопрос|задание|задача|question|problem)(?:\s*(?:№|#)?\s*\d+)?|контроль\s+пз)[.:\s]*',
        text, flags=re.IGNORECASE,
    ):
        return ''
    return text


_CHOICE_INSTRUCTION = re.compile(
    r'\(?\s*(?:возможен множественный ответ|'
    r'(?:выберите\s+)?(?:несколько|один|одно|одну|все)\s+'
    r'(?:правильн\w+\s+|верн\w+\s+|подходящ\w+\s+)?'
    r'(?:вариант\w*(?:\s+ответа)?|ответ\w*|утверждени\w*))\s*\)?[.!:]*',
    re.IGNORECASE,
)


def _preceding_case_text(wrapper: Tag) -> str:
    """Find a case printed in HTML blocks directly before this problem."""
    slot = wrapper.find_parent('div', class_='vert')
    if slot is None:
        return ''
    context = []
    for sibling in slot.find_previous_siblings():
        if not isinstance(sibling, Tag) or 'vert' not in sibling.get('class', []):
            break
        blocks = sibling.find_all('div', class_='xblock', recursive=False)
        if len(blocks) != 1 or blocks[0].get('data-block-type') != 'html':
            break
        text = plain_text(str(blocks[0]))
        if not text:
            continue
        context.append(text)
        if re.search(r'\bситуационн\w*\s+задач\w*|\b(?:описание|условие)\s+(?:кейса|ситуации)\b|^кейс\b',
                     text, flags=re.IGNORECASE | re.MULTILINE):
            return '\n\n'.join(reversed(context))
    return ''


def _validated_field(question: Question, composed: tuple[str, str | list[str]], block: ProblemBlockID) -> tuple[str, str | list[str]]:
    key, value = composed
    if extract_quest_id(question.id) != block.block_id or key.removesuffix('[]') != question.id:
        raise ValueError('Answer fields do not belong to this problem')
    if isinstance(question, ChoiceQuestion):
        options = {extract_choice_from_id(oid)[1] for oid in question.ids}
        values = value if isinstance(value, list) else [value]
        if not values or len(set(values)) != len(values) or any(v not in options for v in values):
            raise ValueError('Invalid choice payload')
        if question.multiple:
            return question.id + '[]', values
        if len(values) != 1:
            raise ValueError('Single choice requires one selected option')
        return question.id, values[0]
    if isinstance(question, SelectQuestion):
        if not isinstance(value, str) or value not in {oid for _, oid in question.options}:
            raise ValueError('Invalid dropdown payload')
    elif isinstance(question, FillQuestion):
        if not isinstance(value, str) or not value.strip():
            raise ValueError('Empty or invalid text payload')
    elif isinstance(question, AbstractMatchQuestion):
        if not isinstance(value, str):
            raise TypeError('Invalid table payload')
        cells = json.loads(value)['answer']
        expected = [cell.id for row in question.table for cell in row if cell.value is None]
        options = {oid for _, oid in question.options}
        if (not isinstance(cells, dict) or set(cells) != set(expected) or len(expected) != len(set(expected))
                or any(not isinstance(answers, list) or not answers or any(a not in options for a in answers)
                       for answers in cells.values())):
            raise ValueError('Incomplete table payload')
    else:
        raise UnsupportedProblemType(question.type)
    return question.id, value


def _inline_fill_questions(inner: BeautifulSoup) -> list[Question]:
    """Reconstruct sentences containing native OpenEdu inline text fields."""
    selector = '.capa_inputtype.inline.textline'
    fields = inner.select('.problem input[type=text]')
    other_fields = inner.select_one(
        '.problem select, .problem textarea, .problem input[type=radio], .problem input[type=checkbox]'
    )
    if not fields or other_fields:
        return []
    ids, fragments = [], []
    for i, original in enumerate(inner.select('.problem .inline[role=group]'), 1):
        matching = original.select(f'{selector} input[type=text][id]')
        if len(matching) != 1 or matching[0].has_attr('disabled') or matching[0].has_attr('readonly'):
            return []
        ids.append(str(matching[0]['id']))
        group = copy(original)
        line = group.select_one(selector)
        if line is None:
            return []
        suffix = line.select_one('.trailing_text')
        marker = f' [пропуск {i}] '
        line.replace_with(marker + (suffix.get_text(' ', strip=True) if suffix else ''))
        fragments.append(plain_text(str(group)))
    if ids != [field.get('id') for field in fields]:
        return []
    prompt = ' '.join(fragments)
    if not re.sub(r'\[пропуск \d+\]', '', prompt).strip():
        return []
    return [FillQuestion(id=field_id, text=f'{prompt}\nЗаполните пропуск {i}.')
            for i, field_id in enumerate(ids, 1)]


def is_full(wrapper: Tag) -> bool:
    score = _number(wrapper.get('data-problem-score'))
    total = _number(wrapper.get('data-problem-total-possible'))
    return score is not None and total is not None and total > 0 and score >= total


def dropdown_table_headers(questions: list[Question], inner: BeautifulSoup) -> list[str]:
    """Recognize a rectangular table with one OpenEdu dropdown per body cell."""
    if not questions or not all(isinstance(q, SelectQuestion) for q in questions):
        return []
    expected_ids = [q.id for q in questions]
    for table in inner.select('.problem table'):
        if [select.get('id') for select in table.select('select')] != expected_ids:
            continue
        rows = [row.find_all(['td', 'th'], recursive=False) for row in table.select('tr')]
        if len(rows) < 2 or not rows[0]:
            continue
        columns = len(rows[0])
        if any(len(row) != columns for row in rows):
            continue
        if any(cell.has_attr('rowspan') or cell.has_attr('colspan') for row in rows for cell in row):
            continue
        if any(cell.select_one('select') for cell in rows[0]):
            continue
        if any(len(cell.select('select')) != 1 for row in rows[1:] for cell in row):
            continue
        headers = [cell.get_text(' ', strip=True) for cell in rows[0]]
        if all(headers):
            return headers
    return []


def load_wrappers(app: OpenEdu, report: TestRunReport) -> list[Tag]:
    course, seq, target = parse_test_url(report.url)
    sequence = app._api.get_sequential_block(course, seq)
    gating = sequence.get('gated_content') or {}
    if (not isinstance(gating, dict) or gating.get('gated') is True
            or sequence.get('gated_sequence_paywall') is True
            or sequence.get('is_hidden_after_due') is True):
        report.status, report.reason = 'blocked', 'Sequence access is restricted by the server'
        return []
    # Keep the existing parser's proctored-sequence exclusion. Never
    # fetch the supplied vertical when the parser did not yield it.
    selected = next((vert for vert in app.parser.parse_sequential_block_(sequence) if vert.id == target), None)
    if selected is None:
        report.status, report.reason = 'blocked', 'Vertical unavailable, absent from sequence, or proctored'
        return []
    app.storage.cache.pop(f'https://courses.openedu.ru/xblock/{target}', None)
    page = app.get_vertical_page_html(target)
    markup = BeautifulSoup(page, 'html.parser')
    wrappers = markup.select('div.problems-wrapper')
    if not wrappers:
        if markup.select_one('.xblock-student_view-openassessment .openassessment__steps'):
            report.status = 'external'
            report.reason = 'Свободный ответ проходит поэтапную проверку в OpenEdu.'
            return []
        report.status, report.reason = 'blocked', 'No problem wrappers found; check login/access or source markup'
        return []
    return list(wrappers)


class PolyVSPTestRunner:
    def __init__(self, app: OpenEdu, resolver: Resolver, *, submit: bool = False,
                 on_result: Callable[[Resolution], None] | None = None,
                 review: str = 'auto', confirm: Callable[[list[ProblemRunResult]], bool] | None = None,
                 checkpoint: Callable[[str], None] | None = None,
                 manual: Callable[[int, ProblemRunResult], list | None] | None = None):
        self.manual = manual
        if review not in {'preview', 'all', 'codex', 'auto'}:
            raise ValueError('Unknown review mode')
        self.review, self.confirm, self.checkpoint = review, confirm, checkpoint
        submit = submit and review != 'preview'
        self.app, self.resolver, self.submit, self.on_result = app, resolver, submit, on_result
        self._image_store: OpenEduImageStore | None = None

    def _prepare(self, wrapper: Tag, course: CourseID) -> ProblemRunResult:
        raw_id = str(wrapper.get('data-problem-id', ''))
        result = ProblemRunResult(block_id=raw_id)
        try:
            parsed = BlockID.parse(raw_id)
            if parsed.type != 'problem' or parsed.course_id != course or str(parsed) != raw_id:
                raise ValueError('Problem does not belong to the requested course')
            block = ProblemBlockID(course_id=course, block_id=parsed.block_id, block_type='problem')
            inner = BeautifulSoup(str(wrapper.get('data-content', '')), 'html.parser')
            reason = _closed_reason(wrapper, inner)
            if reason:
                result.status, result.reason = 'skipped', reason
                score = _number(wrapper.get('data-problem-score'))
                total = _number(wrapper.get('data-problem-total-possible'))
                if score is not None and total is not None and total > 0 and 0 <= score <= total:
                    result.score, result.total = score, total
                return result
            # OpenEdu inserts a loading GIF in the math preview of plain text fields.
            for spinner in inner.select('.equation img.loading[src]'):
                if not spinner.get('data-src') and re.fullmatch(
                        r'(?:https://cdn2\.openedu\.ru)?/static/images/spinner(?:\.[a-f0-9]+)?\.gif', str(spinner['src'])):
                    spinner.decompose()
            images = inner.select('.problem img, .wrapper-problem-response img')
            if images and not getattr(self.resolver, 'supports_images', False) and not (self.submit and self.manual):
                result.reason = 'Задание содержит изображения и требует ручной проверки.'
                return result
            # Some OpenEdu courses place the complete question in the header.
            # Use it only for one otherwise empty question; never prepend UI
            # counters or copy one shared heading into several response fields.
            questions = self.app.parser.parse_problem(inner)
            inline_fill = not questions
            if inline_fill:
                questions = _inline_fill_questions(inner)
            if not questions:
                raise ValueError('No supported questions found')
            if len(questions) == 1:
                question = questions[0]
                header = _header_question_text(inner)
                body = question.text.strip()
                if isinstance(question, ChoiceQuestion):
                    body = '\n'.join(
                        line for line in body.splitlines() if not _CHOICE_INSTRUCTION.fullmatch(
                            ' '.join(line.split())
                        )
                    ).strip()
                if isinstance(question, FillQuestion):
                    # Only strip standalone format examples, never the numbered items.
                    body = '\n'.join(line for line in body.splitlines() if not re.fullmatch(
                        r'Ответ запишите в формате:\s*\d+[.]?', line.strip(), re.IGNORECASE)).strip()
                    if not inline_fill and header and body and not body.startswith(header):
                        body = f'{header}\n{body}'
                    if (_number(wrapper.get('data-attempts-used')) or 0) > 0 and _number(wrapper.get('data-problem-score')) == 0:
                        previous = inner.find('input', id=question.id)
                        if isinstance(previous, Tag):
                            result.rejected_fill = str(previous.get('value', '')).strip()
                text = body or header
                context = _preceding_case_text(wrapper) if text else ''
                if context:
                    text = f'{text}\n\n{context}'
                questions[0] = question.model_copy(update={'text': text})
            if any(not isinstance(q, (ChoiceQuestion, SelectQuestion, FillQuestion, AbstractMatchQuestion)) for q in questions):
                result.reason = 'Неподдерживаемый тип вопроса.'
                return result
            if len({q.id for q in questions}) != len(questions):
                result.reason = 'Duplicate answer field'
                return result
            headers = dropdown_table_headers(questions, inner) if not images else []
            if headers:
                if any(extract_quest_id(q.id) != block.block_id for q in questions):
                    result.reason = 'Поля ответа не принадлежат этому заданию.'
                    return result
                result.manual_only = True
                result.table_headers = headers
                result.table_prompt = questions[0].text
                result.reason = 'Заполните таблицу в окне ручной проверки.'
                for i, question in enumerate(questions):
                    row, col = divmod(i, len(headers))
                    label = f'Строка {row + 1} · {headers[col]}'
                    result.questions.append(question.model_copy(update={'text': label}))
                    result.resolutions.append(Resolution(question=label, source='Ручная проверка'))
                return result
            if images:
                grouped = len(questions) > 1
                if grouped:
                    # Pair fields only when the page alternates image and dropdown.
                    nodes = inner.select('.problem img, .wrapper-problem-response img, select')
                    if not (self.submit and self.manual and len(images) == len(questions) <= 16
                            and len(nodes) == 2 * len(questions)
                            and all(isinstance(q, SelectQuestion) and nodes[2*i] is images[i]
                                    and nodes[2*i+1].get('id') == q.id
                                    and extract_quest_id(q.id) == block.block_id
                                    for i, q in enumerate(questions))):
                        result.reason = 'Несколько полей с изображениями. Проверьте задание в OpenEdu.'
                        return result
                elif len(images) > 4 and not (self.submit and self.manual and len(images) <= 12):
                    result.reason = 'Слишком много изображений для распознавания. Откройте задание в OpenEdu.'
                    return result
                if self._image_store is None:
                    self._image_store = OpenEduImageStore(self.app._api.session, Path(config.userdata_dir) / 'codex_images')
                paths = [str(self._image_store.fetch(str(image.get('data-src') or image.get('src') or ''))) for image in images]
                if grouped or len(images) > 4:
                    result.manual_only = True
                    result.reason = 'Выберите ответы для изображений вручную.'
                    for i, q in enumerate(questions):
                        title = q.text.strip() or f'Изображение {i + 1}'
                        result.questions.append(q.model_copy(update={
                            'text': title, 'image_paths': [paths[i]] if grouped else paths}))
                        result.resolutions.append(Resolution(question=title, source='Ручная проверка'))
                    return result
                questions[0] = questions[0].model_copy(update={'image_paths': paths})
            if inline_fill or (len(questions) > 1 and all(isinstance(q, SelectQuestion) for q in questions)):
                if any(extract_quest_id(q.id) != block.block_id for q in questions):
                    result.reason = 'Поля ответа не принадлежат этому заданию.'
                    return result
                result.manual_only = True
                result.reason = ('Заполните пропуски в окне ручной проверки.' if inline_fill else
                                 'Проверьте все пункты задания перед общей отправкой.')
                result.questions = [
                    q if q.text.strip() else q.model_copy(update={'text': f'Пункт {i}'})
                    for i, q in enumerate(questions, 1)
                ]
                result.resolutions = [
                    Resolution(question=q.text, source='Ручная проверка') for q in result.questions
                ]
                return result
            resolve = self.resolver.resolve_primary if isinstance(self.resolver, FallbackSolver) else self.resolver.resolve
            for question in questions:
                if not question.text.strip() and not question.image_paths:
                    result.reason = 'Не удалось извлечь текст вопроса из тела или содержательного заголовка задания.'
                    result.answers = {}
                    return result
                if extract_quest_id(question.id) != block.block_id:
                    result.reason = 'Поля ответа не принадлежат этому заданию.'
                    result.answers = {}
                    return result
                resolution = resolve(question)
                result.resolutions.append(resolution)
                if self.on_result:
                    self.on_result(resolution)
            result.questions = questions
            self._assemble(result, block)
        except OSError:
            result.reason = 'Не удалось сохранить изображение задания.'
        except NoSolutionFoundError as error:
            result.reason = str(error)
            result.answers = {}
        except (UnsupportedProblemType, ValueError, TypeError, KeyError, AttributeError) as error:
            result.questions = []
            result.reason = f'Cannot prepare complete problem ({type(error).__name__})'
            result.answers = {}
        return result

    @staticmethod
    def _assemble(result: ProblemRunResult, block: ProblemBlockID) -> None:
        answers: AnswerPayload = {}
        missing = []
        for question, resolution in zip(result.questions, result.resolutions, strict=True):
            if resolution.status != 'resolved' or resolution.composed is None:
                missing.append(resolution.reason or 'Unresolved question')
                continue
            key, value = _validated_field(question, resolution.composed, block)
            if key in answers:
                raise ValueError('Duplicate answer field')
            answers[key] = value
        result.reason = '; '.join(missing)
        if result.rejected_fill and any(isinstance(v, str) and v.strip() == result.rejected_fill for v in answers.values()):
            result.reason = 'Этот текстовый ответ уже получил 0 баллов. Повторная отправка пропущена.'
            return
        if not missing and answers:
            result.status, result.answers = 'preview', answers

    def _finish_remaining(self, report: TestRunReport, course: CourseID, solver: FallbackSolver) -> None:
        remaining = [p for p in report.problems if p.status == 'unresolved' and p.questions and not p.manual_only]
        slots = [(p, i) for p in remaining for i, r in enumerate(p.resolutions) if r.status != 'resolved' and r.match.method != 'manual_candidate']
        if not slots:
            return
        if self.checkpoint:
            self.checkpoint("Codex · проверка кэша и спорных вопросов")
        updates = solver.resolve_remaining([(p.questions[i], p.resolutions[i]) for p, i in slots])
        for (problem, index), result in zip(slots, updates, strict=True):
            problem.resolutions[index] = result
            if self.on_result:
                self.on_result(result)
        for problem in remaining:
            block = ProblemBlockID(course_id=course, block_id=BlockID.parse(problem.block_id).block_id, block_type='problem')
            try:
                self._assemble(problem, block)
            except (UnsupportedProblemType, ValueError, TypeError, KeyError, AttributeError) as error:
                problem.reason = f'Cannot prepare complete problem ({type(error).__name__})'
                continue
        if self.review in {'all', 'codex'}:
            return
        for problem in remaining:
            self._submit_ready(report, problem, course)
            if report.status == 'stopped':
                break

    @staticmethod
    def _manual_answer(question: Question, value: object) -> Resolution:
        # The UI supplies positions only. Reconstruct the payload from the
        # original OpenEdu fields, never from browser-provided field IDs.
        composed: tuple[str, str | list[str]]
        if isinstance(question, FillQuestion):
            if not isinstance(value, str) or not value.strip():
                raise ValueError('Missing text')
            texts = [value.strip()]
            composed = question.compose(texts[0])
        else:
            if (not isinstance(value, list) or not value or any(type(i) is not int or i < 0 for i in value)
                    or len(value) != len(set(value))):
                raise ValueError('Invalid selection')
            if isinstance(question, ChoiceQuestion):
                if len(question.options) != len(question.ids) or (not question.multiple and len(value) != 1):
                    raise ValueError('Invalid choice count')
                texts = [question.options[i] for i in value]
                ids = [extract_choice_from_id(question.ids[i]) for i in value]
                if any(key != question.id for key, _ in ids):
                    raise ValueError('Wrong question')
                composed = (question.id, [oid for _, oid in ids] if question.multiple else ids[0][1])
            elif isinstance(question, SelectQuestion) and len(value) == 1:
                text, oid = question.options[value[0]]
                texts = [text]
                composed = (question.id, oid)
            else:
                raise ValueError('Unsupported field')
        return Resolution(question=question.text, status='resolved', source='Вручную', answer=texts, composed=composed)

    def _manual_round(self, report: TestRunReport, course: CourseID) -> None:
        if not self.manual:
            return
        for number, problem in enumerate(report.problems, 1):
            if problem.status != 'unresolved' or not problem.questions:
                continue
            if any(not isinstance(q, (ChoiceQuestion, SelectQuestion, FillQuestion)) for q in problem.questions):
                continue
            if self.checkpoint:
                self.checkpoint(f'Ручная проверка · задание {number}')
            block = ProblemBlockID(course_id=course, block_id=BlockID.parse(problem.block_id).block_id, block_type='problem')
            values = self.manual(number, problem)
            if values is None:
                continue
            try:
                resolutions = [self._manual_answer(q, v) for q, v in zip(problem.questions, values, strict=True)]
                candidate = ProblemRunResult(block_id=problem.block_id, questions=problem.questions,
                                             resolutions=resolutions, rejected_fill=problem.rejected_fill)
                self._assemble(candidate, block)
            except (IndexError, TypeError, ValueError):
                problem.reason = 'Недопустимый набор ответов. Задание не отправлено.'
                continue
            if candidate.status != 'preview':
                problem.reason = candidate.reason
                continue
            problem.resolutions = resolutions
            problem.answers = candidate.answers
            problem.status, problem.reason = 'preview', ''
            self._submit_ready(report, problem, course)
            if report.status == 'stopped':
                return

    def _submit_ready(self, report: TestRunReport, result: ProblemRunResult, course: CourseID) -> None:
        if not self.submit or result.status != 'preview':
            return
        parsed = BlockID.parse(result.block_id)
        block = ProblemBlockID(course_id=course, block_id=parsed.block_id, block_type='problem')
        if report.attempts:
            time.sleep(1)
        if self.checkpoint:
            self.checkpoint(f'Отправка задания {report.attempts + 1}')
        report.attempts += 1
        try:
            score, total = self.app.submit_answers(course, block, result.answers, timeout=30, allow_redirects=False)
            result.score, result.total = _number(score), _number(total)
            if (result.score is None or result.total is None or result.total <= 0
                    or result.score < 0 or result.score > result.total):
                raise ValueError('Unusable submission score')
            if result.score < result.total:
                result.status, result.reason = 'incorrect', 'Server did not award full score; stopped without retry'
                report.status, report.reason = 'stopped', result.reason
                return
            result.status = 'submitted'
        except (RequestException, GenericOpenEduError, ValueError, TypeError, KeyError) as error:
            result.status = 'error'
            result.reason = f'Submission outcome uncertain ({type(error).__name__}); no automatic retry'
            report.status, report.reason = 'stopped', result.reason

    def run(self, url: str) -> TestRunReport:
        course, _, _ = parse_test_url(url)
        report = TestRunReport(url=url, submit=self.submit)
        started = time.monotonic()
        try:
            wrappers = load_wrappers(self.app, report)
            if not wrappers:
                return report
            report.initial_full = [is_full(w) for w in wrappers]
            seen: set[str] = set()
            for i, wrapper in enumerate(wrappers, 1):
                if self.checkpoint:
                    self.checkpoint(f'POLYVSP · задание {i} из {len(wrappers)}')
                raw_id = str(wrapper.get('data-problem-id', ''))
                if raw_id in seen:
                    report.problems.append(ProblemRunResult(block_id=raw_id, status='skipped', reason='Duplicate problem wrapper'))
                    continue
                seen.add(raw_id)
                result = self._prepare(wrapper, course)
                report.problems.append(result)
                if self.review != 'all':
                    self._submit_ready(report, result, course)
                if report.status == 'stopped':
                    break
            if report.status == 'complete' and isinstance(self.resolver, FallbackSolver) and len(self.resolver.solvers) > 1:
                self._finish_remaining(report, course, self.resolver)
            if self.submit and report.status == 'complete' and self.review in {'all', 'codex'}:
                ready = [p for p in report.problems if p.status == 'preview']
                if ready and self.confirm and self.confirm(ready):
                    for problem in ready:
                        self._submit_ready(report, problem, course)
                        if report.status == 'stopped':
                            break
            if self.submit and report.status == 'complete':
                self._manual_round(report, course)
            logger.info('POLYVSP URL run: submit=%s, problems=%s, attempts=%s, status=%s',
                        self.submit, len(report.problems), report.attempts, report.status)
            return report
        except RunCancelled:
            report.status, report.reason = 'stopped', 'Остановлено пользователем'
            return report
        finally:
            report.elapsed = time.monotonic() - started
