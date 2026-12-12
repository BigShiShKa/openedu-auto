"""Verify unique textual mappings before using existing compose methods."""

import re

from bs4 import BeautifulSoup

from errors import NoSolutionFoundError
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.match.abstract_match import AbstractMatchQuestion
from src.openedu.questions.question import Question
from src.openedu.questions.select import SelectQuestion
from src.providers.polyvsp.models import Record
from src.providers.polyvsp.normalization import normalize


class _OptionNotFoundError(NoSolutionFoundError):
    """No option matches; unlike ambiguity, this permits format expansion."""


def _unique_option(answer: str, options: list[str], *, list_punctuation: bool = False) -> str:
    indices = [i for i, opt in enumerate(options) if normalize(opt) == normalize(answer)]
    if not indices and list_punctuation:
        # OpenEdu may punctuate radio and checkbox lists even when the
        # source omits the final punctuation. Require one candidate.
        key = normalize(answer).rstrip(';.').strip()
        if key:
            indices = [i for i, opt in enumerate(options) if normalize(opt).rstrip(';.').strip() == key]
    if not indices:
        raise _OptionNotFoundError('Answer text is not present among the available options')
    if len(indices) != 1:
        raise NoSolutionFoundError('Answer cannot be uniquely mapped to option text')
    return options[indices[0]]


def _choice_answers(question: ChoiceQuestion, record: Record) -> list[str]:
    answers: list[str] = []
    for index, entry in enumerate(record.answers):
        # Some rows repeat the selected positions after all checkbox texts.
        # Only ignore a suffix that exactly confirms the already mapped labels.
        if (question.multiple and index == len(record.answers) - 1 and len(answers) >= 2
                and len(question.options) <= 9 and entry.isascii() and entry.isdigit()
                and entry == ''.join(str(question.options.index(a) + 1) for a in answers)
                and all(normalize(opt).rstrip(';.') != entry for opt in question.options)):
            continue
        try:
            answers.append(_unique_option(entry, question.options, list_punctuation=True))
        except _OptionNotFoundError:
            if question.multiple is not True or re.search(r'\b(?:https?://|www\.)', entry, flags=re.IGNORECASE):
                raise
            # Some source rows join complete sentences with ./ rather than
            # ///. Expand only confirmed checkbox questions, and only if every
            # resulting sentence uniquely maps to a present option. Keep the
            # preceding punctuation; dates, fractions and bare A/B are not split.
            parts = re.split(r'(?<=[.!?])\s*/\s*(?=[A-ZА-ЯЁ])', entry)
            if len(parts) < 2:
                raise
            answers.extend(_unique_option(part, question.options, list_punctuation=True) for part in parts)
    return answers


def _table_answer(question: AbstractMatchQuestion, record: Record) -> tuple[str, str]:
    pairs: list[tuple[str, str]] = []
    for row in BeautifulSoup(record.answer_html, 'html.parser').select('table tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) == 2:
            pairs.append((cells[0].get_text(' ', strip=True), cells[1].get_text(' ', strip=True)))
    if not pairs:
        for line in record.answers:
            parts = re.split(r'\s*(?:→|=>|->)\s*', line, maxsplit=1)
            if len(parts) != 2 or not all(parts):
                raise NoSolutionFoundError('Table requires explicit row-label to answer mappings')
            pairs.append((parts[0], parts[1]))
    mapping: dict[str, str] = {}
    for label, answer in pairs:
        key = normalize(label)
        if key in mapping:
            raise NoSolutionFoundError('Ambiguous table row labels')
        mapping[key] = answer
    table: list[list[list[str]]] = []
    used: set[str] = set()
    options = [opt for opt, _ in question.options]
    for table_row in question.table:
        unknown = [cell for cell in table_row if cell.value is None]
        values = [cell.value or [] for cell in table_row]
        if unknown:
            labels = [v for cell in table_row if cell.value is not None for v in cell.value or []]
            key = normalize(' '.join(labels))
            if len(unknown) != 1 or key not in mapping or key in used:
                raise NoSolutionFoundError('Insufficient data for every table cell')
            used.add(key)
            values = [cell.value if cell.value is not None else [_unique_option(mapping[key], options)] for cell in table_row]
        table.append(values)
    if used != set(mapping):
        raise NoSolutionFoundError('Source and target table labels do not match')
    return question.compose(table)


def compose_answer(question: Question, record: Record) -> tuple[str, str | list[str]]:
    if record.question_images or record.answer_images:
        raise NoSolutionFoundError('Image-dependent record requires visual verification')
    if not record.answers:
        raise NoSolutionFoundError('Source has no textual answer')
    if isinstance(question, ChoiceQuestion):
        if len(question.ids) != len(question.options):
            raise NoSolutionFoundError('Invalid choice option IDs')
        answers = _choice_answers(question, record)
        if len(set(answers)) != len(answers):
            raise NoSolutionFoundError('Duplicate answers in source')
        if len(answers) > 1 and question.multiple is not True:
            raise NoSolutionFoundError('Multiple source answers require a confirmed multiple-choice question')
        return question.compose(answers if question.multiple else answers[0])
    if isinstance(question, SelectQuestion):
        if len(record.answers) != 1:
            raise NoSolutionFoundError('Dropdown requires one answer')
        answer = _unique_option(record.answers[0], [opt for opt, _ in question.options])
        # Upstream compose uses first fuzzy match. Limit it to the uniquely
        # validated option so it cannot pick an earlier similar distractor.
        narrowed = question.model_copy(update={'options': [(opt, oid) for opt, oid in question.options if opt == answer]})
        return narrowed.compose(answer)
    if isinstance(question, FillQuestion):
        if len(record.answers) != 1:
            raise NoSolutionFoundError('Text input requires one unambiguous answer')
        return question.compose(record.answers[0])
    if isinstance(question, AbstractMatchQuestion):
        return _table_answer(question, record)
    raise NoSolutionFoundError(f'Unsupported reference question type: {question.type}')
