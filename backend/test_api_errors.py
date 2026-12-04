"""422 的中文说法：用户看到的是「角色：必填」，不是「[object Object]」。

为什么单独测这一层：Pydantic 的错误列表是给开发者看的，直接漏到界面上
就是一串 [object Object]。学习契约表单首屏就会碰到（漏填、少打一个字），
所以这里把文案钉住——它属于用户能看见的行为，不是实现细节。

注意：main 一 import 就会 backup_db() + init_db()，必须在 import 之前
把 database.DB_PATH 指到临时库，否则会动真实 chats.db。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import database

_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
database.DB_PATH = _TMP.name

import main as app_main  # noqa: E402  必须在改完 DB_PATH 之后导入
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0

GOOD = {
    "role": "计算机硕士",
    "background": "会 Python 和 FastAPI，没做过向量检索",
    "goal": "能独立设计并解释一个研究型 Agent",
    "outcome": "做出一个可演示的文献检索 Agent，带 README 和评测记录",
}


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, detail))


def client(authenticated=True):
    instance = TestClient(app_main.app)
    if authenticated:
        instance.cookies.set(app_main.SESSION_COOKIE, app_main.create_session_token())
    return instance


def put_contract(body):
    return client().put("/learning-contract", json=body)


def detail_of(response):
    return (response.json() or {}).get("detail")


def test_contract_form():
    print("\n[学习契约表单]")

    only_role = dict(GOOD)
    only_role.pop("role")
    r = put_contract(only_role)
    check("漏填角色是 422", r.status_code == 422, r.status_code)
    check("缺字段说「必填」", detail_of(r) == "角色：必填", detail_of(r))

    r = put_contract({**GOOD, "role": "a"})
    check("太短说清下限", detail_of(r) == "角色：至少 2 个字", detail_of(r))

    r = put_contract({**GOOD, "role": "字" * 121})
    check("太长说清上限", detail_of(r) == "角色：最多 120 个字", detail_of(r))

    r = put_contract({**GOOD, "minutes": 5})
    check("分钟数越界说区间", detail_of(r) == "每天学习分钟数：不能小于 10", detail_of(r))

    r = put_contract({**GOOD, "minutes": "很多"})
    check("类型不对说「需要填数字」", "需要填数字" in str(detail_of(r)), detail_of(r))

    r = put_contract({**GOOD, "role": 123})
    check("要文字的地方给了数字", "需要填文字" in str(detail_of(r)), detail_of(r))

    r = put_contract({})
    check("整份空的时候也说得清", "角色：必填" in str(detail_of(r)), detail_of(r))
    check("整份空时不只报一处",
          str(detail_of(r)).count("；") >= 2, detail_of(r))


def test_shape():
    print("\n[返回形状]")
    r = put_contract({**GOOD, "role": "", "minutes": 5})
    body = r.json()
    check("detail 是字符串，不是列表", isinstance(body.get("detail"), str), type(body.get("detail")))
    check("任何 422 都不出现 [object Object]",
          "[object Object]" not in str(body), body)
    check("多错时最多列三处 + 汇总",
          str(body.get("detail")).count("；") <= 3, body.get("detail"))
    check("fields 给的是原字段名，供前端定位",
          set(body.get("fields") or []) == {"role", "minutes"}, body.get("fields"))
    check("不回传 Pydantic 原文",
          "errors" not in body, sorted(body))

    r = put_contract(GOOD)
    check("正常提交仍是 200", r.status_code == 200, r.status_code)
    check("正常提交带回契约", bool((r.json() or {}).get("contract")))
    check("没填时间就不排期", (r.json() or {}).get("plan") is None, (r.json() or {}).get("plan"))

    r = put_contract({**GOOD, "minutes": 60})
    check("填了时间就排期", bool((r.json() or {}).get("plan")))

    r = put_contract({**GOOD, "deadline": "2000-01-01"})
    check("过去日期仍是 400", r.status_code == 400, r.status_code)
    check("过去日期给的是中文句子", "目标日期" in str(detail_of(r)), detail_of(r))


def test_other_endpoints():
    print("\n[别的接口同样受益]")
    r = client().post("/projects", json={"chapter_id": "s1c1"})
    check("建项目缺名字 422", r.status_code == 422, r.status_code)
    check("同样是中文一句", detail_of(r) == "名称：必填", detail_of(r))

    r = client().post("/projects", json={"name": "名" * 41})
    check("项目名超长也有上限提示", "最多 40 个字" in str(detail_of(r)), detail_of(r))

    r = TestClient(app_main.app).put("/learning-contract", json={})
    check("没登录还是 401，不被 422 处理吞掉", r.status_code == 401, r.status_code)


def main():
    test_contract_form()
    test_shape()
    test_other_endpoints()
    print("\n%d 项通过，%d 项失败" % (PASS, FAIL))
    if not FAIL:
        print("ALL PASS")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
