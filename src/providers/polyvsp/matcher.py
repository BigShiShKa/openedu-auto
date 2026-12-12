"""Text similarity is a ranking signal, never an answer correctness probability."""

import math

from rapidfuzz import fuzz

from src.providers.polyvsp.models import MatchResult, Record
from src.providers.polyvsp.normalization import normalize, protected_tokens


class PolyVSPMatcher:
    def __init__(self, records: list[Record], *, threshold: float = 95,
                 review_threshold: float = 85, margin: float = 3):
        if not (0 <= review_threshold <= threshold <= 100 and math.isfinite(margin) and 0 <= margin <= 100):
            raise ValueError('Invalid POLYVSP similarity thresholds/margin')
        self.records = records
        self.threshold, self.review_threshold, self.margin = threshold, review_threshold, margin
        self._raw: dict[str, list[Record]] = {}
        self._normalized: dict[str, list[Record]] = {}
        for record in records:
            self._raw.setdefault(record.question, []).append(record)
            self._normalized.setdefault(record.normalized_question, []).append(record)
        self._signatures = {key: protected_tokens(key) for key in self._normalized}

    @staticmethod
    def _exact(records: list[Record], method: str) -> MatchResult:
        record = records[0]
        if len(records) != 1 or record.conflicting:
            return MatchResult(record=record, method=method, similarity=100,
                               reason='Contradictory or duplicate source questions')
        return MatchResult(status='matched', record=record, method=method, similarity=100)

    def match(self, text: str) -> MatchResult:
        if text in self._raw:
            return self._exact(self._raw[text], 'raw')
        normalized = normalize(text)
        if not normalized:
            return MatchResult(reason='Empty question')
        if normalized in self._normalized:
            return self._exact(self._normalized[normalized], 'normalized')
        ranked: list[tuple[float, Record]] = []
        signature = protected_tokens(normalized)
        for key, records in self._normalized.items():
            if signature != self._signatures[key]:
                continue
            ranked.append((float(fuzz.ratio(normalized, key)), records[0]))
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        if not ranked or ranked[0][0] < self.review_threshold:
            return MatchResult(reason='No sufficiently similar source question')
        score, record = ranked[0]
        runner_up = ranked[1][0] if len(ranked) > 1 else 0
        result = MatchResult(record=record, method='fuzzy', similarity=score, runner_up=runner_up)
        if record.conflicting:
            result.reason = 'Contradictory source answers'
        elif runner_up >= self.review_threshold and score - runner_up < self.margin:
            result.reason = 'Ambiguous source questions: runner-up is too close'
        elif score < self.threshold:
            result.status = 'review'
            result.reason = 'Similarity requires manual verification'
        else:
            result.status = 'matched'
        return result
