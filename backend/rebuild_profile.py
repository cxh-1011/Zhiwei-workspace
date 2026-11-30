"""按现有作答重算十段画像等级，先看再写。

为什么需要一个「重算」而不是只靠答题时的增量回写：`quiz_attempts` 只增不改，
判级规则却会变（今天第 2 条要求「答满一章」，明天可能改成「过半」）。规则一动，
历史结论就和新规则对不上，而用户不可能把 33 章重做一遍。这个脚本重放已有作答，
把十段按**现在**的规则重新判一遍。

两个模式，先看后写：

    ../.venv/Scripts/python.exe rebuild_profile.py            # 等于 --dry-run
    ../.venv/Scripts/python.exe rebuild_profile.py --apply    # 真写

默认拿**现值**当 `current` 传进 `decide_level`，和答题时的增量回写完全同口径——
这样重算不会凭空造出一条新规则。想只看章节实测证据、不认诊断那份结论，加 `--reset`：
现值按 0 算，只靠实测的段会掉到 1 级（诊断的 2 级不再兜着）。

只读 `quiz_attempts` 与 `profile_skills`，不判分、不调模型、不碰 `course_progress`。
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import course  # noqa: E402
import database  # noqa: E402
import profile  # noqa: E402
import quiz  # noqa: E402


def plan(course_id, from_zero=False):
    """算出每一段该是什么等级。纯读：不写库。

    返回 `[{stage, title, before, used, after, source, reason, change}]`；
    `after` 为 None 表示「证据不够，不动」，`change` 只在 after 有值且不等于现值时为真。
    """
    stats = quiz.stage_stats(course_id)
    try:
        overview = profile.overview(course_id)
        skills = {row["id"]: row for row in overview.get("stages") or []}
    except Exception:
        skills = {}  # 旧库没这张表：全按未测算，不能因为读不出画像就崩

    rows = []
    for stage_id, row in stats.items():
        current = skills.get(stage_id) or {}
        before = max(0, min(3, int(current.get("level") or 0)))
        # 默认沿用现值：与 quiz.record → sync_quiz_levels 同口径。
        # --reset 时按 0 算，等于「只信章节实测」。
        used = 0 if from_zero else before
        after, reason = profile.decide_level(row, used)
        rows.append({
            "stage": stage_id,
            "title": row.get("title") or stage_id,
            "before": before,
            "used": used,
            "after": after,
            "source": current.get("source") or "",
            "reason": reason,
            "change": after is not None and after != before,
        })
    return rows


def orphans(course_id):
    """画像表里有、课程树里没有的段 id。不删，但要说出来。

    段被改名或拆并时会留下这种行；它们不影响任何判定（没有章节挂在上面），
    可一旦挡住「整表重算已覆盖十段」的判断就麻烦了，所以显式提示。
    这里必须直读 `profile_skills`：`overview()` 是按课程树的段遍历的，
    孤儿段根本不会出现在它的返回里。
    """
    stats = set(quiz.stage_stats(course_id))
    try:
        skills = set(database.list_profile_skills(course_id))
    except Exception:
        return []
    return sorted(skills - stats)


def apply(course_id, rows):
    """写真的变了的行。返回写了几条。"""
    written = 0
    for row in rows:
        if not row["change"]:
            continue
        database.upsert_profile_skill(
            course_id, row["stage"], row["after"], row["reason"], "quiz",
        )
        written += 1
    return written


# ---------- 输出 ----------

def _width(text):
    """中文按两个字符宽算，表格才不会歪。"""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in str(text))


def _pad(text, width):
    return str(text) + " " * max(0, width - _width(text))


def _level_text(level):
    if level is None:
        return "—"  # 「动作」列已经写了「无证据」，这里不再重复一句话
    return "%d %s" % (level, profile.LEVEL_LABELS.get(level, ""))


def print_table(rows):
    head = ("段", "名称", "现值", "算值", "动作", "依据")
    body = []
    for row in rows:
        if row["after"] is None:
            action = "无证据"
        elif row["change"]:
            action = "改"
        else:
            action = "不变"
        # 重算用的 current 和现值不同时标出来，否则「算值 1 = 现值 1」会看得莫名其妙
        used = "" if row["used"] == row["before"] else "（按 %d 算）" % row["used"]
        body.append((
            row["stage"],
            row["title"],
            _level_text(row["before"]) + ("·" + profile.SOURCE_LABELS.get(row["source"], "")
                                          if row["source"] else ""),
            _level_text(row["after"]) + used,
            action,
            row["reason"] or "—",
        ))
    widths = [max(_width(head[i]), max((_width(r[i]) for r in body), default=0))
              for i in range(len(head))]
    for line in (head, *body):
        print("  ".join(_pad(cell, widths[i]) for i, cell in enumerate(line)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="按现有作答重算十段画像（先看后写）")
    parser.add_argument("--course", default=course.DEFAULT_COURSE)
    parser.add_argument("--apply", action="store_true", help="真的写库；不给就是只打印")
    parser.add_argument("--dry-run", action="store_true", help="只打印（默认行为，显式写出来也行）")
    parser.add_argument("--reset", action="store_true",
                        help="现值按 0 算：只信章节实测，不再拿诊断的等级兜底")
    parser.add_argument("--json", action="store_true", help="输出 JSON，便于对拍")
    args = parser.parse_args(argv)

    if args.apply and args.dry_run:
        parser.error("--apply 和 --dry-run 只能选一个")

    rows = plan(args.course, from_zero=args.reset)
    title = course.load_course(args.course).get("title") or args.course

    if args.json:
        print(json.dumps({
            "course": args.course,
            "mode": "apply" if args.apply else "dry-run",
            "reset": bool(args.reset),
            "rows": rows,
            "orphans": orphans(args.course),
        }, ensure_ascii=False, indent=2))
        return 0

    print("课程：%s（%s）" % (title, args.course))
    print("口径：每道题取最近一次作答，按 profile.decide_level 六条判%s\n"
          % ("；现值按 0 算（--reset）" if args.reset else "；现值参与第 5 条保底"))
    print_table(rows)

    changed = [row for row in rows if row["change"]]
    unknown = [row for row in rows if row["after"] is None]
    print()
    print("会变 %d 段，证据不够 %d 段，其余 %d 段不变" % (
        len(changed), len(unknown), len(rows) - len(changed) - len(unknown)))
    for row in changed:
        print("  %s %s：%d → %d（%s）" % (
            row["stage"], row["title"], row["before"], row["after"], row["reason"]))

    left = orphans(args.course)
    if left:
        print("\n注意：画像里有课程树已不存在的段 %s（不影响判定，未删除）" % "、".join(left))

    if not args.apply:
        if changed:
            print("\n这是预演，没有写库。确认无误后加 --apply。")
        else:
            print("\n没有需要改的行，--apply 也不会写库。")
        return 0

    written = apply(args.course, rows)
    print("\n已写库：%d 行（source=quiz）" % written)
    return 0


if __name__ == "__main__":
    sys.exit(main())
