"""Publish viewing completion for eligible content in the selected course."""

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup
from requests import RequestException

from errors import GenericOpenEduError
from src.automation.polyvsp_test_runner import RunCancelled
from src.openedu.ids import BlockID, CourseID, SequentialBlockID
from src.openedu.oed_parser import VerticalBlock
from src.openedu.openedu import OpenEdu


@dataclass
class Section:
    title: str
    sequences: dict[SequentialBlockID, list[VerticalBlock]] = field(
        default_factory=dict
    )
    completed: int = 0

    def summary(self):
        return {
            "title": self.title,
            "pending": sum(map(len, self.sequences.values())),
            "completed": self.completed,
        }


def accessible_pages(app: OpenEdu, cid: CourseID, sequence: SequentialBlockID):
    data = app._api.get_sequential_block(cid, sequence)
    gating = data.get("gated_content") or {}
    if (
        not isinstance(gating, dict)
        or gating.get("gated")
        or data.get("gated_sequence_paywall")
        or data.get("is_hidden_after_due")
        or data.get("is_proctored")
        or data.get("is_time_limited")
    ):
        return {}
    gated_pages = {
        row["id"]
        for row in data["items"]
        if row.get("contains_content_type_gated_content")
    }
    return {
        page.id: page
        for page in app.parser.parse_sequential_block_(data)
        if page.id.type == "vertical"
        and page.id.course_id == cid
        and str(page.id) not in gated_pages
    }


def build_view_plan(app, cid, checkpoint):
    course = app._api.course_info(cid)
    sections = []
    unavailable = 0
    for chapter in course.chapters:
        section = Section(chapter.name)
        sections.append(section)
        for sequence in chapter.sequentials:
            checkpoint(f"Читаем структуру курса · {chapter.name}")
            try:
                pages = accessible_pages(app, cid, sequence)
            except (RequestException, GenericOpenEduError, KeyError, ValueError):
                pages = {}
            if not pages:
                unavailable += 1
                continue
            section.completed += sum(page.complete for page in pages.values())
            pending = [page for page in pages.values() if not page.complete]
            if pending:
                section.sequences[sequence] = pending
    return sections, unavailable


def viewing_blocks(html: str, cid: CourseID) -> list[BlockID]:
    """Use content IDs from OpenEdu's own vertical, never IDs entered in the UI."""
    parsed = BeautifulSoup(html, "html.parser")
    result = {}
    for child in parsed.select("div.xblock div.vert[data-id]"):
        raw_id = str(child["data-id"])
        try:
            block = BlockID.parse(raw_id)
        except ValueError:
            continue
        if (
            block.type in {"html", "videoxblock"}
            and block.course_id == cid
            and raw_id == str(block)
            and re.fullmatch(r"[\w-]+", block.block_id)
        ):
            result[block] = None
    return list(result)


def publish_view_plan(app, cid, sections, checkpoint):
    rows = []
    attempted: dict[BlockID, bool] = {}
    page_number = 0
    count = sum(section.summary()["pending"] for section in sections)
    stopped = False
    try:
        for section in sections:
            for sequence, candidates in section.sequences.items():
                checkpoint(f"Проверяем доступ · {section.title}")
                try:
                    pages = accessible_pages(app, cid, sequence)
                except (RequestException, GenericOpenEduError, KeyError, ValueError):
                    pages = {}
                submitted = {}
                for candidate in candidates:
                    page_number += 1
                    checkpoint(
                        f"Просмотр · {page_number} из {count} · {candidate.title}"
                    )
                    state = _publish_page(
                        app, cid, pages.get(candidate.id), attempted, checkpoint
                    )
                    row = {
                        "section": section.title,
                        "title": candidate.title,
                        "status": state,
                    }
                    rows.append(row)
                    if state == "accepted":
                        submitted[candidate.id] = row
                if submitted:
                    checkpoint(f"Сверяем прогресс · {section.title}")
                    try:
                        refreshed = accessible_pages(app, cid, sequence)
                    except (
                        RequestException,
                        GenericOpenEduError,
                        KeyError,
                        ValueError,
                    ):
                        refreshed = {}
                    for page_id, row in submitted.items():
                        if page_id in refreshed and refreshed[page_id].complete:
                            row["status"] = "confirmed"
    except RunCancelled:
        stopped = True
    return {"rows": rows, "total": count, "stopped": stopped}


def _publish_page(app, cid, page, attempted, checkpoint):
    if page is None:
        return "unavailable"
    if page.complete:
        return "already"
    try:
        app.storage.cache.pop(f"https://courses.openedu.ru/xblock/{page.id}", None)
        blocks = viewing_blocks(app.get_vertical_page_html(page.id), cid)
    except (RequestException, GenericOpenEduError):
        return "unavailable"
    if not blocks:
        return "no_materials"
    for block in blocks:
        if block not in attempted:
            checkpoint(f"Отправляем отметку просмотра · {page.title}")
            try:
                attempted[block] = app._api.publish_completion(
                    cid, block, use_cache=False
                )
            except RequestException:
                attempted[block] = False
    return "accepted" if all(attempted[block] for block in blocks) else "unconfirmed"
