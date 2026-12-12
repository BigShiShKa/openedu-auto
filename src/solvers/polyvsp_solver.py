"""Adapter retaining AbstractSolver's tuple contract for reference use only."""

import logging

from errors import NoSolutionFoundError
from src.openedu.questions.question import Question
from src.providers.polyvsp.answer_mapping import compose_answer
from src.providers.polyvsp.matcher import PolyVSPMatcher
from src.providers.polyvsp.models import CourseData, Resolution, SessionStats
from src.solvers.abstract_solver import AbstractSolver

logger = logging.getLogger(__name__)


class PolyVSPSolver(AbstractSolver):
    review_only = True

    def __init__(self, data: CourseData, *, threshold: float = 95, review_threshold: float = 85, margin: float = 3):
        self.data = data
        self.matcher = PolyVSPMatcher(data.records, threshold=threshold, review_threshold=review_threshold, margin=margin)
        self.stats = SessionStats()
        self.last_resolution: Resolution | None = None

    def resolve(self, question: Question) -> Resolution:
        self.stats.total += 1
        match = self.matcher.match(question.text)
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
