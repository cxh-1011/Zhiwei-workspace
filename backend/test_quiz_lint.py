"""题库质量的启发式自检：答案能不能靠「挑最长」猜出来，开放题能不能被空话骗过。

`test_quiz_content.py` 管的是「格式对不对、自己判不判得满分」，管不到两类隐性缺陷：

- 正确答案明显最长 —— 学生不用懂内容，挑最长那条就对；
- 开放题的要点太宽 ——「把相关内容做好」这种话也能过 70 分。

这两类都不会报错，只会让题库看起来满、实际测不出水平。阈值来自 2026-12-01 的一次
全量排查（33 章里 23 道选择题的正确答案比其余平均长 50% 以上）。

判定线刻意留了余量：正确项 ≥ 其余平均 1.5 倍**且**多出 ≥10 字才算问题。
一句完整的话本来就比短语长，10 字以内的差距不构成线索，硬抹平只会逼出废话选项。
"""

import json
import os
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
    worst = max(quiz.grade(item, fake)["score"] for fake in VAGUE_ANSWERS)
    if worst >= quiz.PASS_SCORE:
        problems.append("空话答案拿到 %d 分" % worst)
    return problems, worst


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
