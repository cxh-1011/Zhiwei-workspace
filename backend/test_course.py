"""课程学习台的离线测试：目录读取、依赖推荐、前置提示、接口边界。

不联网、不调模型。进度写在自己的临时库里，不会动 chats.db 里用户的真实进度。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import database
import course

PASS = 0
FAIL = 0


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


def test_course_tree():
    print("\n[课程树]")
    data = course.load_course()
    check("读到课程标题", bool(data.get("title")), data.get("title"))
    check("章节数 33", len(data["chapters"]) == 33, len(data["chapters"]))
    check("阶段数 10", len(data["stages"]) == 10, len(data["stages"]))

    numbers = [c["no"] for c in data["chapters"]]
    check("章节编号连续", numbers == list(range(1, len(numbers) + 1)), numbers[:5])
    check("每章都有标题", all(c.get("title") for c in data["chapters"]))
    check("每章都有 path", all(c.get("path") for c in data["chapters"]))
    # 阶段挂的章节 id 必须都能在 chapters 里找到，否则前端目录会漏条目
    ids = {c["id"] for c in data["chapters"]}
    stage_ids = [cid for s in data["stages"] for cid in s["chapters"]]
    check("阶段引用的章节都存在", set(stage_ids) <= ids,
          set(stage_ids) - ids)
    check("每个阶段都分到了章节", all(s["chapters"] for s in data["stages"]))


def test_recommend():
    print("\n[依赖推荐]")
    data = course.load_course()
    chapters = data["chapters"]
    for c in chapters:
        c["status"] = "todo"
        c["mastery"] = 0

    nxt = course.recommend_next(chapters)
    check("没学过时推荐第 1 章", nxt and nxt["no"] == 1, nxt and nxt["no"])

    chapters[0]["status"] = "done"
    nxt = course.recommend_next(chapters)
    check("学完第 1 章推荐第 2 章", nxt and nxt["no"] == 2, nxt and nxt["no"])

    # 用户直接跳到第 10 章标记「在学」，应该先回到那一章，而不是继续推第 3 章
    chapters[9]["status"] = "learning"
    nxt = course.recommend_next(chapters)
    check("标了在学的章节优先返回", nxt and nxt["no"] == 10, nxt and nxt["no"])

    chapters[9]["status"] = "todo"
    # 中间挖空：只学完第 1、2 章，后面的都 todo，应该推到第 3 章
    chapters[1]["status"] = "done"
    nxt = course.recommend_next(chapters)
    check("按顺序推进到第 3 章", nxt and nxt["no"] == 3, nxt and nxt["no"])

    for c in chapters:
        c["status"] = "done"
    check("全部学完返回 None", course.recommend_next(chapters) is None)

    check("空课程返回 None", course.recommend_next([]) is None)

    # mastery 不该影响过关判定：用户只点「学完」不评掌握度是常态，
    # 若这里要求 mastery>=2，推荐会一直卡住不动
    for c in chapters:
        c["status"] = "todo"
        c["mastery"] = 0
    chapters[0]["status"] = "done"
    chapters[0]["mastery"] = 0
    nxt = course.recommend_next(chapters)
    check("只看 status 不看 mastery", nxt and nxt["no"] == 2, nxt and nxt["no"])


def test_blocked_by():
    print("\n[前置提示]")
    data = course.load_course()
    chapters = data["chapters"]
    for c in chapters:
        c["status"] = "todo"
        c["mastery"] = 0

    by_id = {c["id"]: c for c in chapters}
    # 第 4 章（s2c1）的前置是第 3 章
    target = by_id["s2c1"]
    missing = course.blocked_by(chapters, target)
    check("跳着学会提示前置", len(missing) == 1 and missing[0]["no"] == 3,
          [m["no"] for m in missing])

    by_id["s1c3"]["status"] = "done"
    check("前置学完后不再提示", course.blocked_by(chapters, target) == [])


def test_load_chapter():
    print("\n[章节读取]")
    payload = course.load_chapter("agent-dev", "s1c1")
    check("拿到章节元信息", payload["chapter"]["id"] == "s1c1")
    check("拿到正文", len(payload["markdown"]) > 500, len(payload["markdown"]))
    check("正文不含 front-matter", not payload["markdown"].startswith("---"))
    check("第 1 章没有上一章", payload["prev"] is None)
    check("第 1 章有下一章", payload["next"] == "s1c2")
    check("序号从 1 开始", payload["index"] == 1)

    second = course.load_chapter("agent-dev", "s1c2")
    check("第 2 章上一章是 s1c1", second["prev"] == "s1c1")

    # 33 章现在都有题库，正文里的 <details> 全部落在「## 自测」段内，会整段切掉。
    # 但切的范围必须刚好：只切自测，不能把后面的「下一章为什么是它」一起吞掉。
    check("有题库的章切掉 md 自测", "## 自测" not in second["markdown"])
    check("切完仍保留下一节", "下一章为什么是它" in second["markdown"])

    sample = ("正文段落\n\n<details><summary>折叠代码</summary>\ncode\n</details>\n\n"
              "## 自测\n\n<details><summary>题</summary>答</details>\n\n"
              "## 下一节\n尾\n")
    trimmed = course.strip_self_test(sample)
    check("只切自测段，保留正文折叠块",
          "<details><summary>折叠代码</summary>" in trimmed, trimmed)
    check("自测段的折叠块被切掉",
          "## 自测" not in trimmed and ">题<" not in trimmed, trimmed)
    check("自测后面的一节还在", "## 下一节" in trimmed, trimmed)

    check("有题库的章仍保留其余正文", len(payload["markdown"]) > 500)


def test_safety():
    print("\n[路径与 id 校验]")
    for bad in ["../main", "../../etc/passwd", "S1C1", "s1c1/../x", ""]:
        try:
            course.load_chapter("agent-dev", bad)
            check("拒绝非法章节 id: %r" % bad, False)
        except course.CourseError:
            check("拒绝非法章节 id: %r" % bad, True)

    try:
        course.load_course("../backend")
        check("拒绝非法课程 id", False)
    except course.CourseError:
        check("拒绝非法课程 id", True)

    try:
        course.load_course("no-such-course")
        check("不存在的课程报错", False)
    except course.CourseError:
        check("不存在的课程报错", True)


def test_progress_api():
    print("\n[进度与接口]")
    db_path, old_path = use_temp_db()
    try:
        from fastapi.testclient import TestClient
        import main

        client = TestClient(main.app)
        check("未登录访问 /course 被拒", client.get("/course").status_code == 401)

        client.cookies.set(main.SESSION_COOKIE, main.create_session_token())

        response = client.get("/course")
        check("登录后拿到课程", response.status_code == 200, response.status_code)
        body = response.json()
        check("接口带进度字段", "progress" in body and "next" in body)
        check("初始进度为 0", body["progress"]["done"] == 0, body["progress"])
        check("初始推荐第 1 章", body["next"]["id"] == "s1c1", body["next"]["id"])

        response = client.get("/course/chapter/s1c1")
        check("拿到章节接口", response.status_code == 200)
        check("接口带 blocked_by", "blocked_by" in response.json())

        response = client.patch("/course/progress",
                                json={"chapter_id": "s1c1", "status": "done", "mastery": 2})
        check("标记学完成功", response.status_code == 200, response.status_code)
        body = response.json()
        check("进度变成 1", body["summary"]["done"] == 1, body["summary"])
        check("推荐推进到第 2 章", body["next"]["id"] == "s1c2", body["next"]["id"])

        response = client.get("/course")
        check("重新读取进度保持", response.json()["progress"]["done"] == 1)

        response = client.patch("/course/progress",
                                json={"chapter_id": "s1c1", "status": "todo"})
        check("撤销学完", response.json()["summary"]["done"] == 0)

        check("非法 status 被拒",
              client.patch("/course/progress",
                           json={"chapter_id": "s1c1", "status": "finished"}).status_code == 400)
        check("非法 mastery 被拒",
              client.patch("/course/progress",
                           json={"chapter_id": "s1c1", "mastery": 9}).status_code == 400)
        check("不存在的章节 404", client.get("/course/chapter/zzz9").status_code == 404)
        check("穿越路径 404",
              client.get("/course/chapter/..%2F..%2Fmain").status_code == 404)
    finally:
        database.DB_PATH = old_path
        try:
            os.unlink(db_path)
        except OSError:
            pass


def test_next_levels():
    """「今天该学什么」要能说出这一段几级、该怎么学。

    三件事钉住：每章都带 `stage_level` / `stage_diag_level`（0 = 没测过，不是
    「0 级」）；诊断值与现值分开报（诊断 2 级被章节自测打回 1 级）；`next` 上也
    带着同一对数——学习台底部那张卡不必再发一次请求去猜。
    """
    print("\n[下一步带等级]")
    import json
    db_path, old_path = use_temp_db()
    try:
        from fastapi.testclient import TestClient
        import main

        api = TestClient(main.app)
        api.cookies.set(main.SESSION_COOKIE, main.create_session_token())

        body = api.get("/course").json()
        check("每章都带 stage_level",
              all("stage_level" in c and "stage_diag_level" in c
                  for c in body["chapters"]))
        check("没测过时等级为 0",
              all(c["stage_level"] == 0 and c["stage_diag_level"] == 0
                  for c in body["chapters"]))
        check("推荐对象上也有等级", "stage_level" in (body["next"] or {}),
              sorted((body["next"] or {}).keys()))

        # 诊断 s1=2 级；随后 s1 被章节自测打回 1 级——现值与诊断必须分开报，
        # 只写「1 级」用户会以为画像没更新，其实是被自己答错的题压回去的。
        database.save_diagnostic("agent-dev", 4, 3, json.dumps({
            "answers": {},
            "stages": {"s1": {"level": 2, "correct": 2, "total": 2},
                       "s2": {"level": 1, "correct": 1, "total": 2}},
        }, ensure_ascii=False))
        database.upsert_profile_skill("agent-dev", "s1", 2, "摸底 2/2 题答对", "diagnostic")
        database.upsert_profile_skill("agent-dev", "s2", 2, "摸底 2/2 题答对", "diagnostic")
        database.upsert_profile_skill("agent-dev", "s1", 1, "章节自测 1/3 题过", "quiz")

        body = api.get("/course").json()
        by_id = {c["id"]: c for c in body["chapters"]}
        check("s1 现值 1 级、诊断 2 级——一个数字看不出被实测打回",
              (by_id["s1c1"]["stage_level"], by_id["s1c1"]["stage_diag_level"]) == (1, 2),
              (by_id["s1c1"]["stage_level"], by_id["s1c1"]["stage_diag_level"]))
        # 诊断卷当初只判 s2 一级，后来章节自测把它升到 2 级——反方向也要分得开。
        check("s2 实测升到 2 级、诊断当初只判 1 级",
              (by_id["s2c1"]["stage_level"], by_id["s2c1"]["stage_diag_level"]) == (2, 1),
              (by_id["s2c1"]["stage_level"], by_id["s2c1"]["stage_diag_level"]))
        check("没测过的段仍是 0",
              (by_id["s5c1"]["stage_level"], by_id["s5c1"]["stage_diag_level"]) == (0, 0),
              (by_id["s5c1"]["stage_level"], by_id["s5c1"]["stage_diag_level"]))

        # s1 整段被跳过，推荐落到 s2 第一张没跳过的章上，等级跟着它所在的段走。
        nxt = body["next"] or {}
        check("推荐落在还没跳过的段", nxt.get("id") == "s2c1", nxt.get("id"))
        check("推荐的等级与那一段一致",
              (nxt.get("stage_level"), nxt.get("stage_diag_level")) == (2, 1),
              (nxt.get("stage_level"), nxt.get("stage_diag_level")))

        # 章节接口也走 decorate，正文顶上那句提示读的是同一份数据。
        chapter = api.get("/course/chapter/s2c1").json()
        check("单章接口也带等级",
              (chapter["chapter"]["stage_level"],
               chapter["chapter"]["stage_diag_level"]) == (2, 1),
              chapter["chapter"].get("stage_level"))
    finally:
        database.DB_PATH = old_path
        try:
            os.unlink(db_path)
        except OSError:
            pass


def test_tutor_prompt():
    print("\n[导师提示词]")
    import agent

    prompt = agent._tutor_prompt("agent-dev", "s2c1")
    check("提示词非空", len(prompt) > 500, len(prompt))
    check("带上所在章节", "第 4 章" in prompt)
    check("带上本章目标", "提示词拆成角色" in prompt or "四段" in prompt)
    check("说明三类意图", "概念没懂" in prompt and "练习卡住" in prompt and "要代码" in prompt)
    check("禁止直接给答案", "不要直接给答案" in prompt)
    check("禁止鼓励话术", "鼓励话术" in prompt)
    check("禁用废弃 API", "ChatCompletion.create" in prompt)

    empty = agent._tutor_prompt("agent-dev", "")
    check("没有章节时也能用", len(empty) > 300 and "第 4 章" not in empty)

    broken = agent._tutor_prompt("no-such-course", "s1c1")
    check("课程不存在时不崩", "学习模式" in broken)


def main_():
    test_course_tree()
    test_recommend()
    test_blocked_by()
    test_load_chapter()
    test_safety()
    test_progress_api()
    test_next_levels()
    test_tutor_prompt()
    print("\n%s 通过 %d，失败 %d" % ("FAIL" if FAIL else "ALL PASS", PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main_())
