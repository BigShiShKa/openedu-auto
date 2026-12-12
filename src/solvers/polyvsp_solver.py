"""Adapter retaining AbstractSolver's tuple contract for reference use only."""

import logging
import re

from errors import NoSolutionFoundError
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.question import Question
from src.providers.polyvsp.answer_mapping import compose_answer
from src.providers.polyvsp.matcher import PolyVSPMatcher
from src.providers.polyvsp.models import (
    CourseData,
    MatchResult,
    Resolution,
    SessionStats,
)
from src.providers.polyvsp.normalization import normalize
from src.solvers.abstract_solver import AbstractSolver

logger = logging.getLogger(__name__)


class PolyVSPSolver(AbstractSolver):
    review_only = True

    def __init__(self, data: CourseData, *, threshold: float = 95, review_threshold: float = 85, margin: float = 3):
        self.data = data
        self.matcher = PolyVSPMatcher(data.records, threshold=threshold, review_threshold=review_threshold, margin=margin)
        self.stats = SessionStats()
        self.last_resolution: Resolution | None = None

    def _check_duplicate_choices(self, question: Question, match: MatchResult) -> None:
        """Resolve only exact single-choice duplicates with one consistent option."""
        if (match.method not in {'raw', 'normalized'} or not match.record or not match.record.conflicting
                or not isinstance(question, ChoiceQuestion) or question.multiple is not False
                or len(question.options) < 2 or question.image_paths):
            return
        rows = [r for r in self.data.records if r.normalized_question == match.record.normalized_question]
        if len(rows) < 2 or any(len(r.answers) != 1 or r.question_images or r.answer_images for r in rows):
            return
        options = [normalize(o).rstrip(';') for o in question.options]
        names = all(re.fullmatch(r'(?:[а-я]\.\s*){2}[а-я]+(?:-[а-я]+)*[.]?', o) for o in options)
        year = re.compile(r'(\d{4})(?:\s*г\.?)?')
        dates = all(year.fullmatch(o) for o in options)
        if not (names or dates):
            return
        selected = None
        for row in rows:
            value = normalize(row.answers[0]).rstrip(';')
            if names and year.fullmatch(value):
                continue
            if dates:
                if not year.fullmatch(value):
                    return
                indices = [i for i, o in enumerate(options) if o[:4] == value[:4]]
            else:
                indices = [i for i, o in enumerate(options) if o == value]
            if len(indices) != 1 or (selected is not None and selected != indices[0]):
                return
            selected = indices[0]
            match_row = row
        if selected is None:
            return
        match.record = match_row.model_copy(update={'answers': [question.options[selected]]})
        match.status = 'matched' if dates else 'review'
        if names:
            match.method = 'manual_candidate'
        match.reason = ('Записи POLYVSP указывают на один год с разным оформлением.' if dates else
                        'В POLYVSP среди фамилий найден один точный вариант. Запись с годом исключена.')

    def resolve(self, question: Question) -> Resolution:
        self.stats.total += 1
        match = self.matcher.match(question.text)
        self._check_duplicate_choices(question, match)
        if question.image_paths:
            match.status = 'unresolved'
            match.reason = 'Image-dependent question requires vision fallback'
        result = Resolution(question=question.text, match=match, reason=match.reason)
        if match.record is not None:
            result.answer = match.record.answers
            result.source = match.record.source_url
        if match.status == 'matched' and match.record is not None:
            try:
                result.composed = compose_answer(question, match.record)
                result.status = 'resolved'
            except NoSolutionFoundError as error:
                result.reason = str(error)
        if result.status == 'resolved':
            if match.method == 'fuzzy':
                self.stats.fuzzy += 1
            else:
                self.stats.exact += 1
        elif match.record is None:
            self.stats.not_found += 1
        else:
            self.stats.ambiguous += 1
        self.last_resolution = result
        logger.info('POLYVSP result: %s', result.model_dump_json())
        return result

    def solve(self, question: Question) -> tuple[str, str | list[str]]:
        result = self.resolve(question)
        if result.composed is None:
            raise NoSolutionFoundError(result.reason)
        return result.composed

    solve_choice = solve
    solve_select = solve
    solve_fill = solve
    solve_unified_match = solve
