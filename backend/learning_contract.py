"""学习契约与课程—项目里程碑的确定性映射。

模型可以帮学生解释和写代码，但不该临时发明「为什么这一周要学这些」。这里把
契约、课程阶段和项目验收连成可检查的关系：相同的输入总能得到相同的里程碑。
"""

from __future__ import annotations


MILESTONE_SPECS = (
    {
        "id": "foundation",
        "stages": ("s1", "s2"),
        "title": "打好模型调用与提示词地基",
        "deliverable": "一个可配置模型调用脚本：能比较参数和提示词对输出的影响。",
    },
    {
        "id": "tool-agent",
        "stages": ("s3", "s4"),
        "title": "做出能调用工具的 Agent",
        "deliverable": "一个有工具 schema、循环终止条件和运行 trace 的小型 Agent。",
    },
    {
        "id": "knowledge-agent",
        "stages": ("s5", "s6"),
        "title": "让 Agent 能记忆并检索资料",
        "deliverable": "一个带长期记忆或资料检索、能说明引用依据的知识助手。",
    },
    {
        "id": "ship",
        "stages": ("s7", "s8", "s9", "s10"),
        "title": "把 Agent 做成可验证的成果",
        "deliverable": "一个有评测、失败处理、成本意识和部署说明的可演示项目。",
    },
)


def _project_summary(projects, chapter_ids):
    related = [p for p in (projects or []) if p.get("chapter_id") in chapter_ids]
    accepted = [p for p in related if p.get("check_ok") is True]
    return {
        "count": len(related),
        "accepted": len(accepted),
        "items": [
            {"id": p.get("id"), "name": p.get("name") or "未命名项目",
             "chapter_id": p.get("chapter_id") or "", "check_ok": p.get("check_ok")}
            for p in related[:5]
        ],
    }


def milestones(course, contract=None, projects=None):
    """按固定阶段给出项目里程碑；状态只来自课程进度与项目验收。"""
    chapters = list((course or {}).get("chapters") or [])
    rows = []
    for spec in MILESTONE_SPECS:
        selected = [c for c in chapters if c.get("stage") in spec["stages"]]
        chapter_ids = [c.get("id") for c in selected if c.get("id")]
        done = [c for c in selected if c.get("status") == "done" or c.get("skipped")]
        project = _project_summary(projects, chapter_ids)
        complete = len(done) == len(selected) and bool(selected) and project["accepted"] > 0
        started = bool(done) or project["count"] > 0
        rows.append({
            "id": spec["id"],
            "title": spec["title"],
            "deliverable": spec["deliverable"],
            "chapter_ids": chapter_ids,
            "chapters_total": len(selected),
            "chapters_ready": len(done),
            "project": project,
            "status": "done" if complete else ("doing" if started else "next"),
        })

    # 最终成果来自用户自己写下的交付目标，绝不由模型替他猜一个职业方向。
    final_outcome = (contract or {}).get("outcome") or "完成一个能展示、能验收的 Agent 项目"
    if rows:
        rows[-1]["deliverable"] = final_outcome
    return rows


def overview(course, contract, projects):
    return {
        "contract": contract,
        "needs_onboarding": not bool(contract and contract.get("goal") and contract.get("outcome")),
        "milestones": milestones(course, contract, projects),
    }
