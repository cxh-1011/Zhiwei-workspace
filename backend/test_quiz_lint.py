"""题库质量的启发式自检：答案能不能靠「挑最长」猜出来，开放题能不能被空话骗过。

`test_quiz_content.py` 管的是「格式对不对、自己判不判得满分」，管不到三类隐性缺陷：

- 正确答案明显最长 —— 学生不用懂内容，挑最长那条就对；
- 开放题的要点太宽 ——「把相关内容做好」这种话也能过 70 分；
- 题干承诺的项数和要点数对不上 —— 题干问「哪两件事」，要点却是三件。

这三类都不会报错，只会让题库看起来满、实际测不出水平。阈值来自 2026-12-01 的一次
全量排查（33 章里 23 道选择题的正确答案比其余平均长 50% 以上）。

判定线刻意留了余量：正确项 ≥ 其余平均 1.5 倍**且**多出 ≥10 字才算问题。
一句完整的话本来就比短语长，10 字以内的差距不构成线索，硬抹平只会逼出废话选项。
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import course
import quiz

PASS = 0
FAIL = 0

CHOICE_RATIO = 1.5      # 正确项最长也不该超过平均的 1.5 倍
CHOICE_GAP = 10         # 同时至少多出 10 个字，才算「一眼看出来」
MIN_MUST = 2            # 只有 1 个要点的开放题，说中一句就满分

# 「说得都对，但什么也没说」的四种答法。开放题要点够硬的话，它们都该 0 分。
VAGUE_ANSWERS = (
    "这一章讲的东西很重要，把相关的内容都理解了，按步骤做好就行。",
    "主要是理解概念，然后多练习，遇到问题查文档，实在不行问一下别人。",
    "把工具用起来，按照正确的方法完成任务，注意细节，保证结果准确。",
    "先看清楚需求，再动手实现，最后检查一遍，确保没有问题就可以了。",
)


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, detail))


def chapter_ids():
    return [c["id"] for c in course.load_course()["chapters"]]


def option_body(text):
    """选项去掉「A. 」前缀，只留正文——长度线索看的是正文，不是字母。"""
    return str(text).split(".", 1)[-1].strip() if "." in str(text)[:3] else str(text)


def check_choice_length(chapter_id, item):
    options = item.get("options") or []
    answer = str(item.get("answer") or "").strip().upper()[:1]
    right, others = "", []
    for option in options:
        letter = str(option).strip()[:1].upper()
        if letter == answer:
            right = option_body(option)
        else:
            others.append(option_body(option))
    if not right or not others:
        return False, "答案 %s 对不上任何选项" % answer
    average = sum(len(o) for o in others) / len(others)
    too_long = len(right) >= average * CHOICE_RATIO and len(right) - average >= CHOICE_GAP
    return not too_long, "正确项 %d 字，其余平均 %.0f 字" % (len(right), average)


def check_rubric(item):
    must = item.get("must") or []
    problems = []
    if len(must) < MIN_MUST:
        problems.append("只有 %d 个要点" % len(must))
    if not (item.get("forbid") or []):
        problems.append("没有 forbid")
    for point in must:
        words = []
        if isinstance(point, dict):
            words = list(point.get("any") or []) + list(point.get("all") or [])
        elif isinstance(point, str):
            words = [point]
        short = [w for w in words if len(str(w)) <= 1]
        if short:
            problems.append("一字关键词 %s" % short)
    results = [quiz.grade(item, fake) for fake in VAGUE_ANSWERS]
    worst = max(result["score"] for result in results)
    if any(result["passed"] for result in results):
        problems.append("空话答案能判过（最高 %d 分）" % worst)
    raw = item.get("min_points")
    if raw is not None:
        # 放宽只允许「比全部要点少」，等于全部要点是废话，超过或小于 1 是配错了
        if isinstance(raw, bool) or not isinstance(raw, int) or not (1 <= raw < len(must)):
            problems.append("min_points 配错了：%r（要点 %d 个）" % (raw, len(must)))
    claimed = claimed_count(item.get("stem") or "")
    if claimed and claimed != len(must):
        problems.append("题干说 %d 项，要点却有 %d 个" % (claimed, len(must)))
    return problems, worst


COUNT_WORDS = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
# 题干里「哪两件事」「三样东西」「三个环节」这类承诺了数量的说法。
# 量词只收指向要点的这几种：不收「句」（那是行文要求），也不收单字「样」——
# 「两个描述几乎一样」里的「一样」会被错当成「一样东西」。
COUNT_PATTERN = re.compile(r"([一两二三四五六])\s*(?:件事|样东西|个方面|个环节)")


def claimed_count(stem):
    """题干承诺要说几项；没提数量就返回 None。

    s7c1 原来问「还有哪两件事不能漏」，要点其实是三件——学生按题干答两件，
    第三件永远拿不到，判分再准也是白搭。这类自相矛盾只能靠对账发现。
    取最大值：题干里「每个环节各有一件事」和「分别说出这三件事」会同时出现。
    """
    found = [COUNT_WORDS[ch] for ch in COUNT_PATTERN.findall(stem)]
    return max(found) if found else None


def test_choice_length():
    print("\n[选择题：正确答案不能是「最长那一条」]")
    for chapter_id in chapter_ids():
        for item in quiz.load_quiz(chapter_id)["items"]:
            if item.get("kind") != "choice":
                continue
            ok, detail = check_choice_length(chapter_id, item)
            check("%s 选项长度无线索" % item["id"], ok, detail)


def test_rubric_quality():
    print("\n[开放题：要点够硬，空话过不了]")
    for chapter_id in chapter_ids():
        for item in quiz.load_quiz(chapter_id)["items"]:
            if item.get("kind") != "rubric":
                continue
            problems, worst = check_rubric(item)
            check("%s 要点与反例齐备" % item["id"], not problems, "；".join(problems))
            check("%s 空话答案过不了" % item["id"], worst < quiz.PASS_SCORE,
                  "拿到 %d 分" % worst)


def test_blank_candidates():
    print("\n[填空：整组候选不能全是一字]")
    for chapter_id in chapter_ids():
        for item in quiz.load_quiz(chapter_id)["items"]:
            if item.get("kind") != "blank":
                continue
            groups = item.get("blanks") or []
            all_one_char = bool(groups) and all(
                group and all(len(str(w)) <= 1 for w in group) for group in groups)
            check("%s 候选不是全一字" % item["id"], not all_one_char, groups)


def test_scan_is_not_empty():
    """防止上面三个循环因为课程读不到而「0 项全部通过」。"""
    print("\n[自检本身：确实扫到了题]")
    total = sum(len(quiz.load_quiz(cid)["items"]) for cid in chapter_ids())
    check("扫到 99 道题", total == 99, total)
    kinds = {}
    for cid in chapter_ids():
        for item in quiz.load_quiz(cid)["items"]:
            kinds[item.get("kind")] = kinds.get(item.get("kind"), 0) + 1
    check("三种题型各 33 道",
          kinds.get("choice") == 33 and kinds.get("blank") == 33 and kinds.get("rubric") == 33,
          kinds)


def main_():
    test_choice_length()
    test_rubric_quality()
    test_blank_candidates()
    test_scan_is_not_empty()
    print("\n%s 通过 %d，失败 %d" % ("FAIL" if FAIL else "ALL PASS", PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main_())
