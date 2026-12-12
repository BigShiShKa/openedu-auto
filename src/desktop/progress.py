"""Course progress counts whole OpenEdu problems, not weighted points."""

from collections import Counter


def update_test(test, entry):
    rows = entry["problems"]
    status = entry["status"]
    issues = []
    correct = 0
    for i, row in enumerate(rows, 1):
        kind = row["status"]
        reason = row.get("reason", "")
        if kind == "submitted" or (
            kind == "skipped" and reason.startswith("Already fully solved")
        ):
            correct += 1
        elif kind not in ("preview", "untouched"):
            issue = {"number": i, "status": kind, "reason": reason}
            if row.get("score") is not None and row.get("total"):
                issue.update(score=row["score"], total=row["total"])
            issues.append(issue)
    if status != "complete":
        issues.insert(0, {"number": None, "status": status, "reason": entry["reason"]})
    elif not rows:
        issues.append({"number": None, "status": "empty", "reason": ""})
    old = test.get("progress", {})
    total = entry.get("total") or len(rows)
    if status == "stopped" and "total" not in entry:
        total = 0
    if not total:
        total, correct = old.get("total", 0), old.get("correct", 0)
    else:
        correct += entry.get("remaining_full", 0)
        test["done"] = correct == total
    test["progress"] = {
        "correct": correct,
        "total": total,
        "issues": issues,
        "mode": entry["mode"],
        "status": status,
        "date": entry["date"],
    }


def restore_progress(state):
    # Old entries have no URL. Only use unambiguous course and test names.
    courses = Counter(c["name"] for c in state["courses"])
    for course in state["courses"]:
        tests = [t for t in course["tests"] if not t.get("trainer")]
        titles = Counter(t["title"] for t in tests)
        urls = {t["url"]: t for t in tests}
        legacy = {t["title"]: t for t in tests if titles[t["title"]] == 1}
        for entry in state["history"]:  # newest first
            if entry.get("url"):
                test = urls.get(entry["url"])
            elif entry["course"] == course["name"] and courses[course["name"]] == 1:
                test = legacy.get(entry["title"])
            else:
                continue
            if test and "progress" not in test:
                update_test(test, entry)
