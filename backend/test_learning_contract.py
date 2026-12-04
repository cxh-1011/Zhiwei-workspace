"""学习契约：数据可回读，目标映射不依赖模型，且阶段边界稳定。"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import database


tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp.close()
database.DB_PATH = tmp.name
database.init_db()

import course  # noqa: E402
import learning_contract  # noqa: E402


passed = 0
failed = 0


def check(name, value, detail=""):
    global passed, failed
    if value:
        passed += 1
        print("  ok   %s" % name)
    else:
        failed += 1
        print("  FAIL %s -> %r" % (name, detail))


def run():
    course_id = "agent-dev"
    check("初始没有学习契约", database.get_learning_contract(course_id) is None)

    saved = database.save_learning_contract(
        course_id, "计算机硕士", "会 Python，没做过 Agent 评测",
        "独立设计 Agent", "交付一个带评测的研究助手", "2027-02-01",
        "周三只复习", "D:/Agent-Labs",
    )
    check("契约可回读", saved["outcome"] == "交付一个带评测的研究助手", saved)
    check("工作区偏好只作为契约事实记录", saved["workspace_note"] == "D:/Agent-Labs", saved)

    decorated = course.decorate(course.load_course(course_id), course_id)
    overview = learning_contract.overview(decorated, saved, [])
    milestones = overview["milestones"]
    check("保存后不再需要入门", not overview["needs_onboarding"], overview)
    check("映射为四个里程碑", len(milestones) == 4, milestones)
    check("第一里程碑覆盖 s1 与 s2", all(
        cid.startswith(("s1", "s2")) for cid in milestones[0]["chapter_ids"]
    ), milestones[0])
    check("最终交付来自用户契约", milestones[-1]["deliverable"] == saved["outcome"], milestones[-1])

    # 映射只读课程和项目证据。没有验收项目时，哪怕课程章节都做完也不能显示完成。
    for chapter in decorated["chapters"]:
        if chapter["id"] in milestones[0]["chapter_ids"]:
            database.set_course_progress(course_id, chapter["id"], status="done", mastery=2)
    completed_course = course.decorate(course.load_course(course_id), course_id)
    again = learning_contract.overview(completed_course, saved, [])["milestones"][0]
    check("没有项目验收不把里程碑伪装成完成", again["status"] == "doing", again)
    with_project = learning_contract.overview(completed_course, saved, [{
        "id": 1, "name": "模型调用实验", "chapter_id": again["chapter_ids"][0], "check_ok": True,
    }])["milestones"][0]
    check("课程完成且项目验收后里程碑完成", with_project["status"] == "done", with_project)

    # API 也要走一遍：学习台从这里读写，不能只测到数据库函数。
    from fastapi.testclient import TestClient
    import main as app_main
    api = TestClient(app_main.app)
    api.cookies.set(app_main.SESSION_COOKIE, app_main.create_session_token())
    initial = api.get("/learning-contract")
    check("契约接口可读取", initial.status_code == 200, initial.text[:200])
    response = api.put("/learning-contract", json={
        "role": "机器学习工程师", "background": "会 Python", "goal": "做可控 Agent",
        "outcome": "交付一个带验收的 Agent 项目", "deadline": "2027-03-01",
        "start_date": "2027-01-01", "weekdays": "1,3,5", "minutes": 60,
    })
    body = response.json() if response.status_code == 200 else {}
    check("保存契约会生成初始排期", response.status_code == 200 and body.get("plan", {}).get("planned"), response.text[:300])
    check("接口路线使用用户的最终交付", (body.get("milestones") or [{}])[-1].get("deliverable") == "交付一个带验收的 Agent 项目", body)
    bad = api.put("/learning-contract", json={
        "role": "学生", "background": "Python", "goal": "学习 Agent", "outcome": "完成项目交付",
        "deadline": "2020-01-01",
    })
    check("过去的目标日期被拒绝", bad.status_code == 400, bad.text[:200])

    print("\n%d passed, %d failed" % (passed, failed))
    return failed == 0


if __name__ == "__main__":
    ok = run()
    try:
        os.unlink(tmp.name)
    except OSError:
        pass
    raise SystemExit(0 if ok else 1)
