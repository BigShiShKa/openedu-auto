"""Parse the public WordPress/TablePress HTML; never infer option IDs."""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from src.providers.polyvsp.models import CourseData, Discipline, PolyVSPError, Record
from src.providers.polyvsp.normalization import normalize, plain_text
from src.providers.polyvsp.security import validate_source_url


def _images(tag: Tag, url: str) -> list[str]:
    values = [str(n.get('data-src') or n.get('src') or '') for n in tag.select('img')]
    values += [str(n.get('href', '')) for n in tag.select('a[href]')
               if re.search(r'\.(?:png|jpe?g|gif|webp|svg)(?:[?#]|$)', str(n.get('href')), re.IGNORECASE)]
    return list(dict.fromkeys(urljoin(url, v) for v in values if v and urlsplit(urljoin(url, v)).scheme in {'http', 'https'}))


def _answers(tag: Tag) -> list[str]:
    text = plain_text(str(tag))
    # Site uses (125) option-number hints, /// and ;/ delimiters. Numbers
    # alone are never used as answer identifiers. Preserve the unmodified raw cell.
    text = re.sub(r'^\(\d{2,}\)\s*', '', text)
    text = re.sub(r'\s*\(\d{2,}\)\s*$', '', text)
    return [part.strip().rstrip(';').strip() for part in re.split(r'\n+|/{2,}|;\s*/', text)
            if part.strip().rstrip(';').strip()]


class PolyVSPParser:
    def parse_catalog(self, html: str, url: str = 'https://polyvsp.ru/vibpredmet/') -> list[Discipline]:
        validate_source_url(url)
        soup = BeautifulSoup(html, 'html.parser')
        container = soup.select_one('.post-text, .entry-content')
        if container is None:
            raise PolyVSPError('POLYVSP catalog content not found')
        result: dict[str, Discipline] = {}
        for link in container.select('h2 a[href]'):
            try:
                href = validate_source_url(urljoin(url, str(link['href'])))
            except ValueError:
                continue
            title = link.get_text(' ', strip=True)
            if title:
                result[href] = Discipline(title=title, url=href)
        if not result:
            raise PolyVSPError('POLYVSP catalog contains no supported disciplines')
        return list(result.values())

    def parse(self, html: str, url: str) -> CourseData:
        url = validate_source_url(url)
        soup = BeautifulSoup(html, 'html.parser')
        records: list[Record] = []
        seen: dict[tuple, Record] = {}
        invalid = duplicates = 0
        for table in soup.select('table.tablepress'):
            header = [normalize(th.get_text()) for th in table.select('thead th')]
            if len(header) < 2 or 'вопрос' not in header[0] or 'ответ' not in header[1]:
                continue
            for index, row in enumerate(table.select('tbody > tr'), start=1):
                cells = row.find_all('td', recursive=False)
                if len(cells) != 2 or any(c.get('rowspan') or c.get('colspan') for c in cells):
                    invalid += 1
                    continue
                q, a = cells
                question, raw = plain_text(str(q)), plain_text(str(a))
                answers = _answers(a)
                qi, ai = _images(q, url), _images(a, url)
                if not normalize(question) or (not answers and not ai):
                    invalid += 1
                    continue
                record = Record(question=question, normalized_question=normalize(question), raw_answer=raw,
                                answers=answers, normalized_answers=[normalize(value) for value in answers],
                                question_html=str(q), answer_html=str(a),
                                question_images=qi, answer_images=ai, source_url=url, row=index,
                                links=list(dict.fromkeys(urljoin(url, str(n['href'])) for n in a.select('a[href]')
                                                        if urlsplit(urljoin(url, str(n['href']))).scheme in {'https', 'http'})))
                key = (record.normalized_question, tuple(qi), tuple(sorted(normalize(x) for x in answers)), tuple(ai))
                if key in seen:
                    seen[key].duplicates += 1
                    duplicates += 1
                else:
                    seen[key] = record
                    records.append(record)
        groups: dict[str, list[Record]] = {}
        for record in records:
            groups.setdefault(record.normalized_question, []).append(record)
        for group in groups.values():
            if len(group) > 1:
                for record in group:
                    record.conflicting = True
        if not records:
            raise PolyVSPError('No valid question/answer TablePress rows; source markup may have changed')
        title_tag = soup.select_one('h1.page-title, title')
        return CourseData(source_url=url, title=title_tag.get_text(strip=True) if title_tag else url,
                          records=records, duplicate_count=duplicates, invalid_count=invalid)
