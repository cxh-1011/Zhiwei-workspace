"""实测回写画像的离线测试：`profile.decide_level()` / `sync_quiz_levels()` / 自动标学完。

不联网、不调模型。临时库，不动 chats.db。

这一步验的是「谁说了算」：章节实测能不能改等级、改到什么程度、
降级之后跳过权是否还在诊断手里。判定全是确定性函数，所以用例可以写死期望值。
"""

import os
import sqlite3
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import course
import database
import profile
import quiz
import schedule

PASS = 0
FAIL = 0
COURSE = course.DEFAULT_COURSE
S1 = ("s1c1", "s1c2", "s1c3")


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, detail))


def use_temp_db():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    old = database.DB_PATH
    database.DB_PATH = tmp.name
    database.init_db()
    return tmp.name, old


def reset():
    conn = sqlite3.connect(database.DB_PATH)
    for table in ("profile_skills", "diagnostics", "quiz_attempts", "course_progress"):
        conn.execute("DELETE FROM %s" % table)
    conn.commit()
    conn.close()


def answer(chapter_id, passed=True, grader="local", only=None):
    """直接写这一章的作答（不经判分器：判分规则另有测试，这里只造证据）。"""
    for item in quiz.load_quiz(chapter_id, COURSE)["items"]:
        if only and item["id"] not in only:
            continue
        database.add_quiz_attempt(
            COURSE, chapter_id, item["id"], item["kind"], "答案",
            score=100 if passed else 20, passed=1 if passed else 0, grader=grader,
        )


def sync():
    return {row["stage"]: row for row in profile.sync_quiz_levels(COURSE)}


def level_of(stage="s1"):
    return int((database.list_profile_skills(COURSE).get(stage) or {}).get("level") or 0)


def submit_diagnostic(levels):
    """造一份诊断：levels 里的阶段两题全对，其余全错。"""
    diagnostic = quiz.load_diagnostic(COURSE)
    answers = {}
    for index, item in enumerate(diagnostic["items"]):
        public_id = "d%d" % (index + 1)
        if item.get("stage") in levels:
            answers[public_id] = (item["answer"] if item.get("kind") == "choice"
                                  else item["blanks"][0][0])
        else:
            answers[public_id] = ("D" if str(item.get("answer")).upper() != "D" else "B") \
                if item.get("kind") == "choice" else "不知道"
    mapped = quiz.diagnostic_answers(diagnostic, answers)
    scored = quiz.score_diagnostic(diagnostic, mapped)
    return profile.apply(diagnostic, scored, mapped, COURSE)


def stage_row(stage="s1"):
    return {row["id"]: row for row in profile.overview(COURSE)["stages"]}[stage]


# ---------- 判级 ----------

def test_empty():
    print("\n[一题没答：一行都不写]")
    reset()
    changes = profile.sync_quiz_levels(COURSE)
    check("没有结论就不返回变更", changes == [], changes)
    check("画像表仍为空", database.list_profile_skills(COURSE) == {})


def test_one_chapter_full():
    print("\n[答满一章全过，其余未测：1 级，不跳到 2]")
    reset()
    answer("s1c1")
    changes = sync()
    check("s1 判 1 级", changes["s1"]["after"] == 1, changes.get("s1"))
    check("标注为变更", changes["s1"]["changed"] is True)
    check("依据写了几章全过", "1 章全过" in changes["s1"]["reason"], changes["s1"]["reason"])
    check("库里写的是 1", level_of() == 1)
    check("来源是章节实测", database.list_profile_skills(COURSE)["s1"]["source"] == "quiz")


def test_whole_stage_passes():
    print("\n[整段每章全过：2 级]")
    reset()
    for chapter in S1:
        answer(chapter, grader="model")  # 开放题由模型判 → 不给 3
    changes = sync()
    check("s1 判 2 级", changes["s1"]["after"] == 2, changes.get("s1"))
    check("依据写了章数和题数", "3 章 9 题全过" in changes["s1"]["reason"], changes["s1"]["reason"])
    check("没提到开放题", "开放题" not in changes["s1"]["reason"], changes["s1"]["reason"])


def test_level3_requires_local_rubric():
    print("\n[3 级：开放题必须全部由本地规则判过]")
    reset()
    for chapter in S1:
        answer(chapter, grader="local")
    changes = sync()
    check("s1 判 3 级", changes["s1"]["after"] == 3, changes.get("s1"))
    check("依据写了开放题道数", "3 道开放题均由规则判过" in changes["s1"]["reason"],
          changes["s1"]["reason"])

    reset()
    answer("s1c1", grader="local")
    answer("s1c2", grader="local")
    answer("s1c3", grader="model")  # 有一道是模型判的
    changes = sync()
    check("一道模型判就停在 2", changes["s1"]["after"] == 2, changes.get("s1"))


def test_failed_chapter_demotes():
    print("\n[答满但有题没过：1 级，依据点名到章]")
    reset()
    submit_diagnostic({"s1"})           # 诊断先判 2 级
    check("前提：诊断判 2 级", level_of() == 2)
    answer("s1c1", passed=False)        # 三题全错，但都答过
    changes = sync()
    check("实测降成 1 级", changes["s1"]["after"] == 1, changes.get("s1"))
    check("依据点名章和分数", "s1c1 有题没过（0/3）" in changes["s1"]["reason"],
          changes["s1"]["reason"])
    check("challenged 标出来", stage_row()["challenged"] is True, stage_row())
    check("诊断的 2 级还留着", stage_row()["diag_level"] == 2, stage_row()["diag_level"])


def test_failed_wins_over_full():
    print("\n[一章全过、另一章答满没过：按 1 级判（第 2 条优先）]")
    reset()
    answer("s1c1")                      # 全过
    answer("s1c2", passed=False)        # 答满但全错
    changes = sync()
    check("判 1 级而不是 2 级", changes["s1"]["after"] == 1, changes.get("s1"))
    check("依据点名没过的那一章", "s1c2" in changes["s1"]["reason"], changes["s1"]["reason"])


def test_partial_does_not_move():
    print("\n[半章：答了但没答满，不动等级]")
    reset()
    answer("s1c1", only=("s1c1-q1", "s1c1-q2"))     # 两题都对
    check("两题都对不升级", profile.sync_quiz_levels(COURSE) == [])
    check("画像表仍是空的", database.list_profile_skills(COURSE) == {})

    reset()
    answer("s1c1", passed=False, only=("s1c1-q1",))  # 一题错
    check("半章答错也不降", profile.sync_quiz_levels(COURSE) == [])
    check("challenged 不算数", stage_row()["challenged"] is False, stage_row())


def test_latest_attempt_wins():
    print("\n[重做覆盖上一次：2 → 1 → 2]")
    reset()
    for chapter in S1:
        answer(chapter, grader="model")
    sync()
    check("先判 2 级", level_of() == 2)
    answer("s1c2", passed=False)
    check("答错后降到 1", sync()["s1"]["after"] == 1)
    answer("s1c2", passed=True, grader="model")
    check("再答对回到 2", sync()["s1"]["after"] == 2)


def test_idempotent():
    print("\n[幂等：同一份作答连判两次，第二次什么都不写]")
    reset()
    for chapter in S1:
        answer(chapter, grader="model")
    sync()
    conn = sqlite3.connect(database.DB_PATH)
    before = conn.execute(
        "SELECT level,evidence,source,updated_at FROM profile_skills WHERE skill='s1'").fetchone()
    conn.close()
    changes = profile.sync_quiz_levels(COURSE)
    conn = sqlite3.connect(database.DB_PATH)
    after = conn.execute(
        "SELECT level,evidence,source,updated_at FROM profile_skills WHERE skill='s1'").fetchone()
    conn.close()
    check("第二次没有变更", all(not row["changed"] for row in changes), changes)
    check("updated_at 没被刷掉（否则 stale 永不触发）", before == after, (before, after))


def test_no_quiz_stage_untouched():
    print("\n[没有题库的段不参与判级]")
    reset()
    stage = next(s for s in course.load_course(COURSE)["stages"] if s["id"] == "s10")
    check("s10 在课程树里", bool(stage))
    # s10 有题库，这里只验「没作答的段不会凭空出现一行」
    sync()
    check("没作答的段没写库", "s10" not in database.list_profile_skills(COURSE))


# ---------- 谁说了算：实测优先，诊断只补空位 ----------

def test_diagnostic_cannot_override_fresh_quiz():
    print("\n[实测未过期：重测诊断不改那一段]")
    reset()
    answer("s1c1", passed=False)
    sync()
    check("实测先判 1 级", level_of() == 1, level_of())
    submit_diagnostic({"s1"})
    check("诊断全对也盖不掉实测", level_of() == 1, level_of())
    check("来源仍是章节实测",
          database.list_profile_skills(COURSE)["s1"]["source"] == "quiz",
          database.list_profile_skills(COURSE)["s1"])
    conn = sqlite3.connect(database.DB_PATH)
    saved = conn.execute("SELECT COUNT(*) FROM diagnostics").fetchone()[0]
    conn.close()
    check("诊断的作答照样存下来（能复核）", saved == 1, saved)
    check("diag_level 记着诊断判了 2", stage_row()["diag_level"] == 2, stage_row()["diag_level"])


def test_diagnostic_overrides_stale_quiz():
    print("\n[实测过期 40 天：诊断接管]")
    conn = sqlite3.connect(database.DB_PATH)
    conn.execute("UPDATE profile_skills SET updated_at=datetime('now','-40 days') WHERE skill='s1'")
    conn.commit()
    conn.close()
    submit_diagnostic({"s1"})
    check("过期后允许诊断改写", level_of() == 2, level_of())
    check("来源变回摸底诊断",
          database.list_profile_skills(COURSE)["s1"]["source"] == "diagnostic")


# ---------- 跳过权 ----------

def test_skip_stays_with_diagnostic():
    print("\n[跳过权只归诊断：实测降级不把整段拉回计划]")
    reset()
    submit_diagnostic({"s1"})
    check("诊断判完 s1 可跳过", "s1" in course.skip_stages(COURSE))
    answer("s1c1", passed=False)
    sync()
    check("实测把等级降成 1", level_of() == 1)
    check("skip_stages 仍返回 s1", "s1" in course.skip_stages(COURSE), course.skip_stages(COURSE))
    decorated = course.decorate(course.load_course(COURSE), COURSE)
    skipped = [c["id"] for c in decorated["chapters"] if c.get("skipped")]
    check("但答错的那一章被排除在跳过之外", "s1c1" not in skipped, skipped)


def test_skip_falls_back_to_rows():
    print("\n[旧库：没有 diagnostics 行时退回读 source='diagnostic' 的行]")
    reset()
    database.upsert_profile_skill(COURSE, "s2", 2, "诊断卷 2/2 题答对", "diagnostic")
    check("解析不出 payload 也不抛错", profile.diagnostic_levels(COURSE) == {"s2": {
        "level": 2, "correct": None, "total": None}}, profile.diagnostic_levels(COURSE))
    check("skip_stages 仍能用到这一行", "s2" in course.skip_stages(COURSE), course.skip_stages(COURSE))


# ---------- 自动标学完 + 排期 ----------

def test_auto_done_and_schedule():
    print("\n[三题全过自动标学完，排期跟着变短]")
    reset()
    decorated = course.decorate(course.load_course(COURSE), COURSE)
    plan = schedule.build(decorated, {"minutes": 90}, today=date(2026, 11, 29))
    chapters_before, days_before = len(plan["slots"]), plan["days"]
    check("起始排满 33 章", chapters_before == 33, chapters_before)

    for chapter in S1:
        for item in quiz.load_quiz(chapter, COURSE)["items"]:
            quiz.record(chapter, item, _right(item))
    done = [c for c in database.list_course_progress(COURSE).values() if c["status"] == "done"]
    check("三章都自动标了学完", len(done) == 3, len(done))
    decorated = course.decorate(course.load_course(COURSE), COURSE)
    plan = schedule.build(decorated, {"minutes": 90}, today=date(2026, 11, 29))
    check("排期少了 3 章", len(plan["slots"]) == chapters_before - 3, len(plan["slots"]))
    check("天数跟着少", plan["days"] < days_before, (days_before, plan["days"]))
    check("画像写了 3 级（全本地判）", level_of() == 3, level_of())


def test_relapse_keeps_done():
    print("\n[全过后答错：掌握度降，status 不退]")
    reset()
    for item in quiz.load_quiz("s1c1", COURSE)["items"]:
        quiz.record("s1c1", item, _right(item))
    check("先标成 done", database.list_course_progress(COURSE)["s1c1"]["status"] == "done")
    wrong = quiz.load_quiz("s1c1", COURSE)["items"][0]
    quiz.record("s1c1", wrong, "zzz")
    row = database.list_course_progress(COURSE)["s1c1"]
    check("status 仍是 done", row["status"] == "done", row["status"])
    check("掌握度降到 1", row["mastery"] == 1, row["mastery"])
    check("画像降到 1 级", level_of() == 1, level_of())


def _right(item):
    if item["kind"] == "choice":
        return item["answer"]
    if item["kind"] == "blank":
        first = item["blanks"][0]
        return first[0] if isinstance(first, list) else first
    words = []
    for point in item.get("must") or []:
        pool = (point.get("any") or point.get("all")) if isinstance(point, dict) else None
        if pool:
            words.append(pool[0])
        elif isinstance(point, str):
            words.append(point)
    return "，".join(words)


def main_():
    path, old = use_temp_db()
    try:
        test_empty()
        test_one_chapter_full()
        reset()
        test_whole_stage_passes()
        reset()
        test_level3_requires_local_rubric()
        reset()
        test_failed_chapter_demotes()
        reset()
        test_failed_wins_over_full()
        test_partial_does_not_move()
        test_latest_attempt_wins()
        test_idempotent()
        test_no_quiz_stage_untouched()
        test_diagnostic_cannot_override_fresh_quiz()
        test_diagnostic_overrides_stale_quiz()
        test_skip_stays_with_diagnostic()
        test_skip_falls_back_to_rows()
        test_auto_done_and_schedule()
        test_relapse_keeps_done()
    finally:
        database.DB_PATH = old
        try:
            os.unlink(path)
        except OSError:
            pass
    print("\n%s 通过 %d，失败 %d" % ("FAIL" if FAIL else "ALL PASS", PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main_())
