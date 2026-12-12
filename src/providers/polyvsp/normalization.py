"""Text cleanup preserves negations, names, dates, numbers and units."""

import re
import unicodedata
from html import unescape

from bs4 import BeautifulSoup

_TRANSLATION = str.maketrans({**dict.fromkeys('«»“”„‟', '"'), **dict.fromkeys('‘’‚‛', "'"),
                            **dict.fromkeys('‐‑‒–—−', '-'), 'ё': 'е', '\u00a0': ' '})


def plain_text(html: str) -> str:
    if '<' not in html:
        # Plain text may contain slashes, URLs or filenames. It needs entity
        # decoding, not HTML parsing (which warns about locator-like input).
        raw = unescape(html)
    else:
        soup = BeautifulSoup(html, 'html.parser')
        for node in soup.select('script, style, button, .sr-only, .status, .notification, .problem-progress'):
            node.decompose()
        for node in soup.select('br'):
            node.replace_with('\n')
        for node in soup.select('p, div, li'):
            node.insert_before('\n')
            node.insert_after('\n')
        # Do not introduce spaces in words split by inline formatting tags.
        raw = soup.get_text()
    lines = [re.sub(r'[^\S\n]+', ' ', line).strip() for line in raw.splitlines()]
    return '\n'.join(line for line in lines if line)


def normalize(text: str) -> str:
    raw = unicodedata.normalize('NFC', plain_text(text)).casefold().translate(_TRANSLATION)
    return re.sub(r'\s+', ' ', raw).strip()


def protected_tokens(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Disallow fuzzy matches that change numeric facts or negation markers."""
    value = normalize(text)
    numbers = tuple(re.findall(r'\d+(?:[.,]\d+)?', value))
    units = tuple(re.findall(r'\b(?:км|см|мм|м|кг|мг|г|мл|л|вт|квт|гц|мгц|сек|мин|час|м²|м³)\b', value))
    negations = tuple(re.findall(r'\b(?:не|ни|нет|кроме|исключая|not|never|except|without)\b', value))
    return numbers + units, negations
