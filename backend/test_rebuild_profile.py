"""整表重算（`rebuild_profile.py`）的离线测试。

不联网、不调模型、临时库。要验三件事：重算的结论和答题时的增量回写一致；
`--dry-run` 一个字都不写；`--reset` 真的只信章节实测。
"""

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import course
import database
import profile
import quiz
import rebuild_profile as rebuild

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
    for item in quiz.load_quiz(chapter_id, COURSE)["items"]:
        if only and item["id"] not in only:
            continue
        database.add_quiz_attempt(
            COURSE, chapter_id, item["id"], item["kind"], "答案",
            score=100 if passed else 20, passed=1 if passed else 0, grader=grader,
        )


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


def rows_of(plan_rows):
    return {row["stage"]: row for row in plan_rows}


def skill(stage="s1"):
    return database.list_profile_skills(COURSE).get(stage) or {}


def run_main(argv):
    """跑 CLI，返回 (退出码, 全部输出)。"""
    buffer = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buffer):
        try:
            code = rebuild.main(argv)
        except SystemExit as exc:  # argparse 的 --apply/--dry-run 互斥走这里
            code = int(exc.code or 0)
    return code, buffer.getvalue()


# ---------- 预演不写库 ----------

def test_empty_db_writes_nothing():
    print("\n[空库：十段都没证据，一行也不写]")
    reset()
    plan = rows_of(rebuild.plan(COURSE))
    check("十段都判不出结论", all(row["after"] is None for row in plan.values()), len(plan))
    check("没有一段标变更", not any(row["change"] for row in plan.values()))
    check("apply 写 0 行", rebuild.apply(COURSE, list(plan.values())) == 0)
    check("画像表仍为空", database.list_profile_skills(COURSE) == {})


def test_dry_run_does_not_write():
    print("\n[dry-run：算得出 2 级，但库里一个字都没动]")
    reset()
    for chapter in S1:
        answer(chapter)
    plan = rows_of(rebuild.plan(COURSE))
    # 三章九题全过 + 开放题都由本地规则判过 → 3 级（能讲）。这是最高档，
    # 只有「开放题也过了」才够得着，和 2 级的差别就在这里。
    check("s1 算得 3 级", plan["s1"]["after"] == 3, plan["s1"])
    check("标记为会变", plan["s1"]["change"] is True)

    code, out = run_main(["--dry-run"])
    check("退出码 0", code == 0, code)
    check("打印了「会变 1 段」", "会变 1 段" in out, out[-200:])
    check("提示这是预演", "没有写库" in out, out[-120:])
    check("库里仍是 0 行", database.list_profile_skills(COURSE) == {})


# ---------- 写库 ----------

def test_apply_writes():
    print("\n[--apply：真的写进去，来源标成章节实测]")
    reset()
    for chapter in S1:
        answer(chapter)
    code, out = run_main(["--apply"])
    check("退出码 0", code == 0, code)
    check("打印了写入行数", "已写库：1 行" in out, out[-160:])
    check("s1 是 3 级", skill()["level"] == 3, skill())
    check("来源是章节实测", skill()["source"] == "quiz", skill())
    check("依据写了几章全过", "3 章" in (skill().get("evidence") or ""), skill())
    check("别的段没被顺手写", set(database.list_profile_skills(COURSE)) == {"s1"},
          database.list_profile_skills(COURSE))


def test_model_grader_caps_at_two():
    print("\n[开放题是模型判的：只到 2 级，不给「一句话结论」]")
    reset()
    for chapter in S1:
        answer(chapter, grader="model")
    plan = rows_of(rebuild.plan(COURSE))
    check("s1 只到 2 级", plan["s1"]["after"] == 2, plan["s1"])
    check("依据没提开放题", "开放题" not in plan["s1"]["reason"], plan["s1"]["reason"])


def test_idempotent():
    print("\n[再跑一次：0 行可写，updated_at 不被刷]")
    before = skill().get("updated_at")
    plan = rows_of(rebuild.plan(COURSE))
    check("s1 不再标变更", plan["s1"]["change"] is False, plan["s1"])
    check("apply 写 0 行", rebuild.apply(COURSE, list(plan.values())) == 0)
    check("updated_at 没变", skill().get("updated_at") == before,
          (before, skill().get("updated_at")))
    code, out = run_main(["--apply"])
    check("CLI 也说写 0 行", "已写库：0 行" in out, out[-120:])


# ---------- 与增量回写同口径 ----------

def test_same_as_sync():
    print("\n[重算的结论必须和答题时的增量回写一致]")
    reset()
    answer("s1c1")
    answer("s1c2", passed=False)
    sync = {row["stage"]: row for row in profile.sync_quiz_levels(COURSE)}
    rebuilt = rows_of(rebuild.plan(COURSE))
    check("s1 两边都是 1 级",
          sync["s1"]["after"] == rebuilt["s1"]["after"] == 1,
          (sync.get("s1"), rebuilt.get("s1")))
    check("依据文案一致", sync["s1"]["reason"] == rebuilt["s1"]["reason"],
          (sync["s1"]["reason"], rebuilt["s1"]["reason"]))
    check("s2 两边都判不出", sync.get("s2", {}).get("after", 0) in (None, 0)
          and rebuilt["s2"]["after"] is None, (sync.get("s2"), rebuilt.get("s2")))


def test_half_chapter_untouched():
    print("\n[只答两题：证据不够，不动]")
    reset()
    answer("s1c1", only={"s1c1-q1", "s1c1-q2"})
    plan = rows_of(rebuild.plan(COURSE))
    check("s1 判不出结论", plan["s1"]["after"] is None, plan["s1"])
    check("CLI 说「会变 0 段」", "会变 0 段" in run_main(["--dry-run"])[1])


# ---------- --reset ----------

def test_reset_ignores_diagnostic():
    print("\n[--reset：诊断的 2 级不再兜着，只信实测]")
    reset()
    submit_diagnostic({"s1"})          # 诊断把 s1 判成 2 级
    answer("s1c1")                     # 实测只答满一章
    check("诊断先写了 2 级", skill()["level"] == 2, skill())

    kept = rows_of(rebuild.plan(COURSE))
    check("默认（沿用现值）仍是 2 级", kept["s1"]["after"] == 2, kept["s1"])
    check("默认不改这一行", kept["s1"]["change"] is False)

    reset_by_plan = rows_of(rebuild.plan(COURSE, from_zero=True))
    check("--reset 算得 1 级", reset_by_plan["s1"]["after"] == 1, reset_by_plan["s1"])
    check("--reset 标为会变", reset_by_plan["s1"]["change"] is True)
    check("打印里标出「按 0 算」",
          "按 0 算" in run_main(["--reset"])[1], run_main(["--reset"])[1][:200])

    rebuild.apply(COURSE, list(reset_by_plan.values()))
    check("应用后真的降到 1", skill()["level"] == 1, skill())
    check("来源仍是章节实测", skill()["source"] == "quiz", skill())


# ---------- 边界 ----------

def test_orphan_stage_reported():
    print("\n[课程树里没有的段：提示但不删]")
    reset()
    database.upsert_profile_skill(COURSE, "s99", 2, "手工塞的", "manual")
    check("orphans 报出来", rebuild.orphans(COURSE) == ["s99"], rebuild.orphans(COURSE))
    check("plan 不处理它", "s99" not in rows_of(rebuild.plan(COURSE)))
    code, out = run_main(["--dry-run"])
    check("CLI 里有一句提醒", "课程树已不存在的段 s99" in out, out[-200:])
    check("提醒之后那行还在", (database.list_profile_skills(COURSE).get("s99") or {}).get("level") == 2)


def test_json_output():
    print("\n[--json：给对拍用]")
    reset()
    answer("s1c1")
    code, out = run_main(["--json"])
    check("退出码 0", code == 0, code)
    data = json.loads(out)
    check("带 course 与 rows", data.get("course") == COURSE and len(data.get("rows") or []) == 10,
          list(data)[:5])
    check("mode 是 dry-run", data.get("mode") == "dry-run", data.get("mode"))
    check("s1 那行带 before/after", data["rows"][0]["after"] == 1, data["rows"][0])


def test_args_conflict():
    print("\n[--apply 和 --dry-run 互斥]")
    code, out = run_main(["--apply", "--dry-run"])
    check("以退出码 2 拒绝", code == 2, code)


def main_():
    path, old = use_temp_db()
    try:
        test_empty_db_writes_nothing()
        test_dry_run_does_not_write()
        test_apply_writes()
        test_idempotent()
        test_same_as_sync()
        test_model_grader_caps_at_two()
        reset()
        test_half_chapter_untouched()
        test_reset_ignores_diagnostic()
        test_orphan_stage_reported()
        test_json_output()
        test_args_conflict()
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
