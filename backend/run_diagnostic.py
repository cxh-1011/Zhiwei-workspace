"""命令行跑一轮摸底诊断：出题、判分、报级别。

存在的理由：诊断卷在页面里点，20 题约 12 分钟。判分规则、跳过阈值、等级口径
每改一次就要复跑对照，不能每次都靠手点。这个工具走的是和交卷接口完全相同的三段：
`quiz.diagnostic_answers` → `quiz.score_diagnostic` → `profile.apply`，
所以它写出来的行和浏览器里点出来的一模一样。

默认**不写库**：只算分，只报「如果现在交卷会判成什么样」。真要落库加 `--apply`。

用法：
    python run_diagnostic.py                          # 只出题（盲测，不带阶段）
    python run_diagnostic.py --answers "1B 2采样 3A"   # 预演判分
    python run_diagnostic.py --answers "1B 2采样" --apply   # 等价于交卷
    python run_diagnostic.py --blank --apply          # 空卷：一题不答，0 基础入学
    python run_diagnostic.py --json                   # 机器可读

答案写法：`题号+答案`，题号 1~20，之间用空格、逗号、分号都行；漏答按错算——
诊断卷不认「跳过」，跳过和不会在「这段要不要学」上没有区别（同 score_diagnostic）。
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(Path(__file__).resolve().parent)

import course as course_lib  # noqa: E402
import database  # noqa: E402
import profile as profile_lib  # noqa: E402
import quiz as quiz_lib  # noqa: E402
import schedule as schedule_lib  # noqa: E402

LEVEL_TEXT = {0: "没答对", 1: "听过", 2: "会用", 3: "能讲"}


def parse_answers(raw, total):
    """把 "1B 2采样 3:A" 拆成 {"d1": "B", ...}；题号越界的丢掉并记下来。"""
    answers, bad = {}, []
    if not (raw or "").strip():
        return answers, bad
    # 先按逗号/分号断，再把「空格 + 数字开头」当成新题的分界：
    # 填空答案里可能本来就带空格，但不会以「数字+答案」开头。
    text = re.sub(r"\s+(?=d?\d+\s*[.、:：)）]?)", "|", raw.strip())
    chunks = [c for c in re.split(r"[|,，;；\n]+", text) if c.strip()]
    for chunk in chunks:
        match = re.match(r"^d?(\d+)\s*[.、:：)）]?\s*(.*)$", chunk.strip(), re.IGNORECASE)
        if not match:
            bad.append(chunk.strip())
            continue
        index = int(match.group(1))
        value = match.group(2).strip()
        if not (1 <= index <= total):
            bad.append(chunk.strip())
            continue
        if value:
            answers["d%d" % index] = value
    return answers, bad


def stage_title_map(course):
    return {str(s.get("id")): s.get("title") or s.get("id") for s in course.get("stages") or []}


def plan_snapshot(course_id):
    """当前画像下「还剩多少章、要几天」——诊断前后各取一次，差值就是这次摸底的效果。

    `marked` 是打了跳过标记的章，`bypassed` 是其中**前置也满足、真能不进计划**的章。
    两个数必须分开报：s4 判了 2 级，可它的第一章前置落在 s3（没到 2 级），
    整段的跳过就传导不过去，章还留在计划里。只报一个数，用户会以为
    「跳过 21 章」和「还剩 27 章」里有一个是算错的。
    """
    course = course_lib.decorate(course_lib.load_course(course_id), course_id)
    settings = database.get_plan_settings(course_id)
    info = schedule_lib.classify(course, False)
    built = schedule_lib.build(course, settings)
    return {
        "marked": course["progress"]["skipped"],
        "bypassed": len(info["skipped"]),
        "chapters": len(built["chapters"]),
        "days": built["days"],
    }


def current_levels(course_id):
    try:
        return {
            stage: int((row or {}).get("level") or 0)
            for stage, row in database.list_profile_skills(course_id).items()
        }
    except Exception:
        return {}


def main():
    parser = argparse.ArgumentParser(description="跑一轮摸底诊断")
    parser.add_argument("--course", default=course_lib.DEFAULT_COURSE)
    parser.add_argument("--answers", default="", help='例如 "1B 2采样 3A"')
    parser.add_argument("--blank", action="store_true",
                        help="空卷：一题不答，全按错算（0 基础入学）")
    parser.add_argument("--apply", action="store_true", help="真的写库（等价于点交卷）")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--db", default="", help="换一个库文件跑（默认 backend/chats.db）")
    args = parser.parse_args()
    if args.blank and args.answers:
        parser.error("--blank 和 --answers 只能给一个：空卷没有答案可填")

    if args.db:
        database.DB_PATH = args.db

    diagnostic = quiz_lib.load_diagnostic(args.course)
    items = [item for item in diagnostic.get("items") or [] if isinstance(item, dict)]
    public = quiz_lib.public_diagnostic(diagnostic)
    course = course_lib.load_course(args.course)
    titles = stage_title_map(course)

    # 出题：只给编号、题干、选项。阶段一律不出现——写在题面上就等于提示难度。
    if not args.answers and not args.blank:
        if args.json:
            print(json.dumps(public, ensure_ascii=False, indent=1))
            return 0
        print("%s｜%d 题，约 %d 分钟" % (
            diagnostic.get("title") or "摸底诊断", len(public), int(diagnostic.get("minutes") or 0)))
        print(diagnostic.get("description") or "")
        print()
        for index, item in enumerate(public, 1):
            print("%2d. %s" % (index, item.get("stem") or ""))
            for option in item.get("options") or []:
                print("     " + option)
            if item.get("kind") == "blank":
                print("     ____（%d 空）" % int(item.get("blank_count") or 1))
        print()
        print('答完把答案拼成一行回车给我，例如：1B 2采样 3A 4上下文窗口 …')
        return 0

    answers, bad = ({}, []) if args.blank else parse_answers(args.answers, len(items))
    mapped = quiz_lib.diagnostic_answers(diagnostic, answers)
    scored = quiz_lib.score_diagnostic(diagnostic, mapped)
    review = quiz_lib.diagnostic_review(diagnostic, mapped)
    before_levels = current_levels(args.course)
    before_plan = plan_snapshot(args.course)

    result = None
    after_plan = None
    if args.apply:
        result = profile_lib.apply(diagnostic, scored, mapped, args.course)
        after_plan = plan_snapshot(args.course)

    rows = []
    for index, row in enumerate(review, 1):
        rows.append({
            "no": index,
            "stage": row["stage"],
            "stage_title": titles.get(row["stage"]) or row["stage"],
            "correct": bool(row["correct"]),
            "yours": row["yours"] or "",
            "answer": row["answer"],
            "explain": row.get("explain") or "",
        })

    stages = []
    for stage, row in sorted(scored["stages"].items(), key=lambda kv: _stage_no(kv[0])):
        level = int(row.get("level") or 0)
        stages.append({
            "stage": stage,
            "title": titles.get(stage) or stage,
            "correct": int(row.get("correct") or 0),
            "total": int(row.get("total") or 0),
            "level": level,
            "level_text": LEVEL_TEXT.get(level, ""),
            "before": int(before_levels.get(stage) or 0),
            "skip": level >= course_lib.SKIP_LEVEL,
        })

    payload = {
        "total": scored["total"],
        "correct": scored["correct"],
        "max_level": scored["max_level"],
        "answered": len(mapped),
        "unparsed": bad,
        "items": rows,
        "stages": stages,
        "applied": bool(args.apply),
        "diagnostic_id": (result or {}).get("diagnostic_id"),
        "plan_before": before_plan,
        "plan_after": after_plan,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 0

    print("判分（%s）" % ("已落库" if args.apply else "预演，未写库"))
    print("  总 %d/%d 题对，判级上限 %d" % (scored["correct"], scored["total"], scored["max_level"]))
    if bad:
        print("  有 %d 段没读懂，已忽略：%s" % (len(bad), "、".join(bad)))
    missing = scored["total"] - len(mapped)
    if missing:
        print("  漏答 %d 题，按错算" % missing)
    print()
    print("  分段：")
    for st in stages:
        arrow = "%d → %d" % (st["before"], st["level"]) if st["before"] != st["level"] else "    %d" % st["level"]
        print("   %-4s %-10s %d/%d  %s  %s" % (
            st["stage"], st["title"], st["correct"], st["total"], arrow,
            "可跳过" if st["skip"] else ""))
    print()

    wrong = [r for r in rows if not r["correct"]]
    if wrong:
        print("  没答对 %d 道（漏答也在这里）：" % len(wrong))
        for row in wrong:
            yours = row["yours"] or "（空）"
            print("   d%-2d 你：%s   对：%s" % (
                row["no"], yours, _answer_text(row["answer"])))
            if row.get("explain"):
                print("       " + row["explain"].split("\n")[0][:70])
    else:
        print("  全对")
    print()

    if args.apply and after_plan:
        print("  计划：标记跳过 %d → %d 章（前置满足、真绕过 %d 章），进计划 %d 章；%d 天 → %d 天" % (
            before_plan["marked"], after_plan["marked"], after_plan["bypassed"],
            after_plan["chapters"], before_plan["days"], after_plan["days"]))
        blocked = after_plan["marked"] - after_plan["bypassed"]
        if blocked > 0:
            print("  另有 %d 章标了跳过但前置没学，仍排在计划里——跳过要沿依赖链传导，" % blocked)
            print("  前面那段没过 2 级，后面判得再高也放不过去。")
    else:
        skipped_now = sum(1 for st in stages if st["skip"])
        print("  预演：交卷后有 %d 段拿到跳过权（%s）" % (
            skipped_now, "、".join(st["stage"] for st in stages if st["skip"]) or "无"))
        print("  想真写进去，加 --apply")
    return 0


def _stage_no(stage):
    digits = re.sub(r"\D", "", stage or "")
    return int(digits) if digits else 0


def _answer_text(answer):
    """把判分器存的标准答案渲染成一句人话。

    选择题存的是 "B"；填空题存的是「每空一组可接受答案」，形如
    [["采样", "抽样", "sampling"]]。两种形态混在一起，直接 str() 会打出一串
    嵌套中括号，所以这里按第一个元素是不是列表来分支。
    """
    if isinstance(answer, list):
        parts = []
        for blank in answer:
            if isinstance(blank, (list, tuple)):
                parts.append(str(blank[0]) if blank else "")
            else:
                parts.append(str(blank))
        return " / ".join(p for p in parts if p)
    return str(answer or "")


if __name__ == "__main__":
    raise SystemExit(main())
