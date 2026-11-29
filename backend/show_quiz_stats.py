"""打印十个阶段各自的章节实测统计，用来核对「画像为什么不更新」。

只读脚本：不写库、不判分、不调模型。`quiz.stage_stats()` 是回写画像的唯一输入，
先把它打印出来对着真实作答核对一遍，再决定等级怎么判（第 2 步）。

用法（在 backend 目录下）：
    ../.venv/Scripts/python.exe show_quiz_stats.py
    ../.venv/Scripts/python.exe show_quiz_stats.py --course agent-dev --json
    ../.venv/Scripts/python.exe show_quiz_stats.py --chapter s1c2   # 只看一章的逐题明细
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import course  # noqa: E402
import profile  # noqa: E402
import quiz  # noqa: E402


def _level_text(level, source_label=""):
    text = "%d %s" % (level, profile.LEVEL_LABELS.get(level, ""))
    return text + ("·" + source_label if source_label else "")


def print_table(stats, skills):
    head = ("阶段", "章", "有题库", "考过", "全过", "有没过", "题数", "已答", "已过",
            "开放题", "本地判过", "画像现值")
    rows = []
    for stage_id, row in stats.items():
        skill = skills.get(stage_id) or {}
        rows.append((
            stage_id,
            "%d" % row["chapters"],
            "%d" % row["with_quiz"],
            "%d" % row["tested"],
            "%d" % row["full"],
            "%d%s" % (row["failed"], ("(" + ",".join(row["failed_chapters"]) + ")") if row["failed_chapters"] else ""),
            "%d" % row["items"],
            "%d" % row["answered"],
            "%d" % row["passed"],
            "%d" % row["rubric"],
            "%d" % row["rubric_local_passed"],
            _level_text(int(skill.get("level") or 0), skill.get("source_label") or ""),
        ))
    widths = [max(_width(head[i]), max((_width(r[i]) for r in rows), default=0)) for i in range(len(head))]
    for line in (head, *rows):
        print("  ".join(_pad(cell, widths[i]) for i, cell in enumerate(line)))
    print()


def _width(text):
    """中文按两个字符宽算，表格才不会歪。"""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in str(text))


def _pad(text, width):
    return str(text) + " " * max(0, width - _width(text))


def print_chapter(chapter_id, course_id):
    data = quiz.load_quiz(chapter_id, course_id)
    state = quiz.chapter_state(chapter_id, course_id, data)
    print("%s：%d 题，答过 %d，过了 %d" % (
        chapter_id, state["total"], state["answered"], state["passed"]))
    for item in data.get("items") or []:
        row = next((r for r in state["items"] if r["id"] == item.get("id")), {})
        flag = "过" if row.get("passed") else ("错" if row.get("answered") else "未答")
        print("  %-10s %-7s %s  score=%s" % (
            item.get("id"), item.get("kind"), flag,
            "—" if row.get("score") is None else row["score"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="章节实测统计（只读）")
    parser.add_argument("--course", default=course.DEFAULT_COURSE)
    parser.add_argument("--chapter", default="", help="只打印这一章的逐题明细")
    parser.add_argument("--json", action="store_true", help="输出 JSON，便于对拍")
    args = parser.parse_args(argv)

    if args.chapter:
        print_chapter(args.chapter, args.course)
        return 0

    stats = quiz.stage_stats(args.course)
    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    try:
        # overview 返回的是列表（带排序与 no），这里只要现值和来源
        skills = {row["id"]: row for row in profile.overview(args.course).get("stages") or []}
    except Exception as exc:  # 旧库没建画像表也不该打不出来
        print("（画像读不出来：%s）\n" % exc)
        skills = {}

    title = course.load_course(args.course).get("title") or args.course
    print("课程：%s（%s）" % (title, args.course))
    print("口径：每道题取最近一次作答；「全过」= 这一章每道题都过\n")
    print_table(stats, skills)

    total_items = sum(r["items"] for r in stats.values())
    total_answered = sum(r["answered"] for r in stats.values())
    total_passed = sum(r["passed"] for r in stats.values())
    print("合计：%d 题，已答 %d，已过 %d" % (total_items, total_answered, total_passed))
    if total_answered == 0:
        print("一题都没答过——画像仍是摸底那一份，这是当前状态，不是脚本出错。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
