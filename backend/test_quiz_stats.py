"""只读证据层的离线测试：`database.latest_attempts()` 与 `quiz.stage_stats()`。

这一步不动任何写路径，所以这里验的也不是「等级会不会变」，而是
「统计出来的数是不是事实」——第 2 步的判级全靠这组数字，数错了，
后面判得再准也是错的。

三条重点：
- 「每题取最近一次」与 chapter_state / quiz_pass_summary 必须同一口径；
- 「全过」「有没过」「开放题本地判过」各自的边界；
- 只读：跑完不许改任何一张表。
"""

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import course
import database
import quiz

PASS = 0
FAIL = 0
COURSE = course.DEFAULT_COURSE
CHAPTERS = [c["id"] for c in course.load_course(COURSE)["chapters"]]
TOTAL_ITEMS = sum(quiz.quiz_totals(COURSE).values())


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


def reset_db():
    conn = sqlite3.connect(database.DB_PATH)
    conn.execute("DELETE FROM quiz_attempts")
    conn.execute("DELETE FROM course_progress")
    conn.execute("DELETE FROM profile_skills")
    conn.commit()
    conn.close()


def attempt(chapter_id, item_id, kind="choice", passed=True, grader="local"):
    """直接写一条作答。这一步只验读取，所以不经判分器——判分规则另有测试。"""
    return database.add_quiz_attempt(
        COURSE, chapter_id, item_id, kind, "答案", score=100 if passed else 20,
        passed=1 if passed else 0, grader=grader,
    )


def stage_of(chapter_id):
    for chapter in course.load_course(COURSE)["chapters"]:
        if chapter["id"] == chapter_id:
            return str(chapter.get("stage") or "")
    raise KeyError(chapter_id)


def answer_chapter(chapter_id, passed=True, kind_map=None, grader="local"):
    """把一章的题都答一遍。kind_map 可以覆盖某一题的 kind/grader/passed。"""
    for item in quiz.load_quiz(chapter_id, COURSE)["items"]:
        spec = (kind_map or {}).get(item["id"]) or {}
        attempt(
            chapter_id, item["id"],
            kind=spec.get("kind", item["kind"]),
            passed=spec.get("passed", passed),
            grader=spec.get("grader", grader),
        )


# ---------- database.latest_attempts ----------

def test_latest_attempts_empty():
    print("\n[latest_attempts：空库]")
    check("没有作答时返回空列表", database.latest_attempts(COURSE) == [])


def test_latest_attempts_latest_wins():
    print("\n[latest_attempts：每题取最近一次]")
    attempt("s1c1", "s1c1-q1", passed=False)
    attempt("s1c1", "s1c1-q1", passed=True)
    attempt("s1c1", "s1c1-q1", passed=False)
    rows = database.latest_attempts(COURSE)
    check("同一题答三次只留一条", len(rows) == 1, len(rows))
    check("留下的是最后一次（没过）", rows[0]["passed"] is False, rows[0])


def test_latest_attempts_fields():
    print("\n[latest_attempts：字段]")
    attempt("s1c2", "s1c2-q3", kind="rubric", passed=True, grader="model")
    row = next(r for r in database.latest_attempts(COURSE) if r["item_id"] == "s1c2-q3")
    check("带 kind", row["kind"] == "rubric", row["kind"])
    check("带 grader", row["grader"] == "model", row["grader"])
    check("带 created_at", bool(row["created_at"]), row["created_at"])


def test_latest_attempts_scope():
    print("\n[latest_attempts：只取本课程]")
    before = len(database.latest_attempts(COURSE))
    database.add_quiz_attempt("other-course", "s1c1", "s1c1-q1", "choice", "x",
                              score=100, passed=1)
    check("别的课的作答不会混进来", len(database.latest_attempts(COURSE)) == before, before)


def test_latest_attempts_matches_summary():
    print("\n[latest_attempts：与 quiz_pass_summary 同口径]")
    attempt("s1c3", "s1c3-q1", passed=True)
    attempt("s1c3", "s1c3-q2", passed=False)
    rows = [r for r in database.latest_attempts(COURSE) if r["chapter_id"] == "s1c3"]
    summary = database.quiz_pass_summary(COURSE).get("s1c3") or {}
    check("答过几题一致", len(rows) == summary.get("answered"), (len(rows), summary))
    check("过了几题一致",
          sum(1 for r in rows if r["passed"]) == summary.get("passed"), summary)


# ---------- quiz.stage_stats ----------

def test_stats_empty():
    print("\n[stage_stats：空库]")
    stats = quiz.stage_stats(COURSE)
    stages = course.load_course(COURSE).get("stages") or []
    check("十个阶段一行不少", len(stats) == len(stages), (len(stats), len(stages)))
    check("章数合计等于课程章数",
          sum(r["chapters"] for r in stats.values()) == len(CHAPTERS))
    check("题数合计等于题库题数",
          sum(r["items"] for r in stats.values()) == TOTAL_ITEMS,
          (sum(r["items"] for r in stats.values()), TOTAL_ITEMS))
    check("没有作答时已答全是 0",
          all(r["answered"] == 0 for r in stats.values()))
    check("没有作答时全过/有没过都是 0",
          all(r["full"] == 0 and r["failed"] == 0 for r in stats.values()))
    check("段标题带上了", all(r["title"] for r in stats.values()))


def test_stats_partial_chapter():
    print("\n[stage_stats：答了一章里的两题]")
    attempt("s1c1", "s1c1-q1", passed=True)
    attempt("s1c1", "s1c1-q2", passed=True)
    row = quiz.stage_stats(COURSE)[stage_of("s1c1")]
    check("考过 1 章", row["tested"] == 1, row["tested"])
    check("已答 2 题", row["answered"] == 2, row["answered"])
    check("已过 2 题", row["passed"] == 2, row["passed"])
    check("未答满不算全过", row["full"] == 0, row["full"])
    check("两题都对不算有没过", row["failed"] == 0, row["failed"])


def test_stats_full_chapter():
    print("\n[stage_stats：一章三题全过]")
    answer_chapter("s1c1")
    row = quiz.stage_stats(COURSE)[stage_of("s1c1")]
    check("全过 1 章", row["full"] == 1, row["full"])
    check("有没过 0 章", row["failed"] == 0, row["failed"])
    check("已答 3 题", row["answered"] == 3, row["answered"])
    check("开放题计 1 道", row["rubric"] == 1, row["rubric"])
    check("本地判过 1 道", row["rubric_local_passed"] == 1, row["rubric_local_passed"])


def test_stats_failed_chapter():
    print("\n[stage_stats：全过之后又答错一题]")
    attempt("s1c1", "s1c1-q2", passed=False)
    row = quiz.stage_stats(COURSE)[stage_of("s1c1")]
    check("不再算全过", row["full"] == 0, row["full"])
    check("有没过 1 章", row["failed"] == 1, row["failed"])
    check("点得出是哪一章", row["failed_chapters"] == ["s1c1"], row["failed_chapters"])
    check("已答仍是 3 题（只是有一条没过）", row["answered"] == 3, row["answered"])
    check("已过降到 2 题", row["passed"] == 2, row["passed"])


def test_stats_rubric_grader():
    print("\n[stage_stats：开放题由谁判的]")
    reset_db()
    answer_chapter("s1c2", grader="local")
    row = quiz.stage_stats(COURSE)[stage_of("s1c2")]
    check("全本地判：开放题 1、本地 1",
          (row["rubric"], row["rubric_local_passed"]) == (1, 1), row)
    reset_db()
    answer_chapter("s1c2", grader="model")
    row = quiz.stage_stats(COURSE)[stage_of("s1c2")]
    check("模型判：全过但本地判过的仍是 0",
          (row["full"], row["rubric"], row["rubric_local_passed"]) == (1, 1, 0), row)


def test_stats_cross_chapters():
    print("\n[stage_stats：同一段里两章]")
    reset_db()
    answer_chapter("s1c1")
    answer_chapter("s1c2", passed=False)
    stats = quiz.stage_stats(COURSE)
    row = stats[stage_of("s1c1")]
    check("考过 2 章", row["tested"] == 2, row["tested"])
    check("全过 1 章", row["full"] == 1, row["full"])
    check("有没过 1 章", row["failed"] == 1, row["failed"])
    check("已答 6 题", row["answered"] == 6, row["answered"])
    check("已过 3 题", row["passed"] == 3, row["passed"])
    check("没答过的那段不受影响",
          stats[stage_of("s2c1")]["answered"] == 0, stats[stage_of("s2c1")]["answered"])


def test_stats_not_leaking_across_stages():
    print("\n[stage_stats：别的段不串味]")
    reset_db()
    answer_chapter("s2c1")
    stats = quiz.stage_stats(COURSE)
    s1 = stats[stage_of("s1c1")]
    s2 = stats[stage_of("s2c1")]
    check("s2 有 3 题已答", s2["answered"] == 3, s2["answered"])
    check("s1 仍是 0", s1["answered"] == 0, s1["answered"])
    check("s1 与 s2 不是同一行", s1["id"] != s2["id"])


def test_stats_readonly():
    print("\n[stage_stats：只读]")
    reset_db()
    answer_chapter("s1c1")
    conn = sqlite3.connect(database.DB_PATH)
    before = (
        conn.execute("SELECT COUNT(*) FROM quiz_attempts").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM profile_skills").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM course_progress").fetchone()[0],
    )
    conn.close()
    quiz.stage_stats(COURSE)
    database.latest_attempts(COURSE)
    conn = sqlite3.connect(database.DB_PATH)
    after = (
        conn.execute("SELECT COUNT(*) FROM quiz_attempts").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM profile_skills").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM course_progress").fetchone()[0],
    )
    conn.close()
    check("三张表行数都没变", before == after, (before, after))


def main_():
    path, old = use_temp_db()
    try:
        test_latest_attempts_empty()
        test_latest_attempts_latest_wins()
        test_latest_attempts_fields()
        test_latest_attempts_scope()
        test_latest_attempts_matches_summary()
        reset_db()
        test_stats_empty()
        reset_db()
        test_stats_partial_chapter()
        reset_db()
        test_stats_full_chapter()
        test_stats_failed_chapter()
        test_stats_rubric_grader()
        test_stats_cross_chapters()
        test_stats_not_leaking_across_stages()
        test_stats_readonly()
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
