"""摸底诊断的落库与能力画像。

两件事分开：
- `quiz.score_diagnostic()` 只算分，纯函数，不碰库；
- 本模块负责把分数变成「档案」：存这次诊断、按阶段写画像。

画像有两个去处：排期绕开已会的阶段，对话按他的基础决定讲多深（`style_hint`）。
后者只影响措辞，不改任何学习记录。

刻意**不写 course_progress**。诊断判 level 2 的意思是「这一段可以跳过」，
一旦把它写成「这些章学完了」，进度条会瞬间跳到 60%，而用户一章正文都没读。
真正该做的是让排期器绕开这些章（第三优先），不是伪造学习记录。
什么时候写、怎么写，得单独决定一次。
"""

import json
import re
from datetime import datetime, timedelta

import database
import course as course_lib

# level 的含义与 mastery 同一套：0 未测 / 1 听过 / 2 能写 / 3 能讲。
# 诊断卷封顶 2——选择和填空能证明「认得」，证明不了「能讲」。
LEVEL_LABELS = {0: "未测", 1: "听过", 2: "能写", 3: "能讲"}


def level_label(level, tested):
    """等级文案。0 级有两种，必须分开说。

    「没测过」和「测了但一题没答对」在数据里都是 `level=0`，但它们说的不是一件事：
    前者是「还没有结论」，后者是一个**明确的结论**——他就是从零开始。空卷入学的
    人十个阶段全是 0，全画成「未测」，等于把他刚交的卷子当没发生。

    `tested` 只认「这段有没有被测过」（有一条画像行或一次诊断结论），不看分数。
    """
    level = max(0, min(3, int(level or 0)))
    if level > 0:
        return LEVEL_LABELS.get(level, "")
    return "0 级" if tested else "未测"
# 等级是谁给的。画像上要写清来源，否则「2 级」看起来像官方评定，
# 实际可能只是两张选择题。
SOURCE_LABELS = {"diagnostic": "摸底诊断", "quiz": "章节实测", "manual": "你自己评的"}
# 画像会过期：半年前的摸底结论再拿来跳章，是拿旧事实做新决定。
# 只做提示，不自动清空——清空等于把用户刚测出的结论偷偷作废。
STALE_DAYS = 30


def _kept_by_quiz(skill):
    """这一行是不是「未过期的实测结论」——是的话，诊断不许覆盖它。

    两条理由，缺一条都会出错：
    - 实测（每段 6~12 题、含开放题）比诊断（每段 2 题、只有选择填空）更可信；
      2 道粗测题顶掉刚打回来的 1 级，用户会觉得「我刚答错三题它当没看见」；
    - 但实测也会过期。放了三个月的结论拿来做决定，就是拿旧事实判现在，
      所以过了 `STALE_DAYS` 允许新诊断接手。
    """
    if (skill or {}).get("source") != "quiz":
        return False
    age = _days_since(skill.get("updated_at"))
    return age is not None and age < STALE_DAYS


def apply(diagnostic, scored, answers, course_id):
    """存一次诊断，并按阶段覆盖画像。返回给界面看的摘要。

    payload 存每题作答而不是只存分数：以后判分规则改了，要能用同一份作答
    重跑一遍，看结论差在哪。只存分数的话，历史数据永远没法复核。

    覆盖不是无条件的：某段已有未过期的实测结论时，只存这次的作答（payload），
    不改那一行的等级（理由见 `_kept_by_quiz`）。返回的 `levels` 是**生效后**的
    现实——被保留的那段会带 `kept: True` 和实测的等级，界面才不会显示一个
    根本没写进去的分数。
    """
    payload = json.dumps(
        {"answers": answers, "stages": scored.get("stages") or {}},
        ensure_ascii=False,
    )
    diagnostic_id = database.save_diagnostic(
        course_id, scored.get("total") or 0, scored.get("correct") or 0, payload,
    )

    try:
        existing = database.list_profile_skills(course_id)
    except Exception:
        existing = {}  # 旧库没这张表：按「没有任何实测」处理

    levels = {}
    for stage, row in (scored.get("stages") or {}).items():
        level = int(row.get("level") or 0)
        evidence = "诊断卷 %d/%d 题答对" % (row.get("correct") or 0, row.get("total") or 0)
        current = existing.get(stage) or {}
        if _kept_by_quiz(current):
            kept = max(0, min(3, int(current.get("level") or 0)))
            levels[stage] = {
                "level": kept,
                "label": LEVEL_LABELS.get(kept, ""),
                "correct": int(row.get("correct") or 0),
                "total": int(row.get("total") or 0),
                "evidence": current.get("evidence") or "",
                "kept": True,
            }
            continue
        database.upsert_profile_skill(course_id, stage, level, evidence, "diagnostic")
        levels[stage] = {
            "level": level,
            "label": LEVEL_LABELS.get(level, ""),
            "correct": int(row.get("correct") or 0),
            "total": int(row.get("total") or 0),
            "evidence": evidence,
            "kept": False,
        }

    return {
        "diagnostic_id": diagnostic_id,
        "title": (diagnostic or {}).get("title") or "摸底诊断",
        "total": scored.get("total") or 0,
        "correct": scored.get("correct") or 0,
        "max_level": scored.get("max_level") or 0,
        "levels": levels,
    }


def summary(course_id):
    """最近一次诊断的概况 + 当前画像。没测过时 last 为 None，界面据此显示入口。

    阶段分数不重算，只回画像里的现值：存档里的每题作答是用来复核规则的，
    拿它重算会让「上次测出什么」跟着规则改动变，失去对照价值。
    """
    last = database.latest_diagnostic(course_id)
    skills = database.list_profile_skills(course_id)
    levels = {}
    for stage, row in skills.items():
        level = int(row.get("level") or 0)
        # 画像表里有这一行，就说明这一段被测过（0 分也是结论）
        tested = True
        levels[stage] = {
            "level": level,
            "label": level_label(level, tested),
            "tested": tested,
            "evidence": row.get("evidence") or "",
            "updated_at": row.get("updated_at"),
        }
    return {
        "last": None if not last else {
            "id": last["id"], "at": last.get("finished_at") or last.get("created_at"),
            "total": last["total"], "correct": last["correct"],
        },
        "levels": levels,
    }


# ---------- 实测回写：章节自测也能改等级 ----------
#
# 断点在哪儿：`apply()` 是全仓唯一写 profile_skills 的地方，而它只被摸底诊断调用；
# 章节自测走 `quiz.record()`，只写 quiz_attempts 和 course_progress.mastery。
# 于是跳章、讲解口径、导师上下文读到的永远是开学那 10 个数字。
#
# 这一节补第二条证据链，并把「谁说了算」定死：
# - 实测（每段 6~12 题，含开放题）是第一证据；摸底只是开局定位，不随时重置；
# - 等级只管「讲多深」，跳过权仍归摸底（见 course.skip_stages）；
# - 判定不碰模型：模型只判单题，不判「这一段几级」。

# 实测能给到的最高级。3 级会把讲法压成「一句结论 + 最多三条」，
# 拿一次模型抬分去换这个风险不对等，所以开到 3 但要求开放题全部由本地规则判过。
MAX_LEVEL_FROM_QUIZ = 3


def decide_level(stats, current=0):
    """按章节实测判这一段几级。纯函数：不读库、不写库、不看模型。

    `stats` 是 `quiz.stage_stats()` 的一行，`current` 是画像现值。
    返回 `(level, reason)`；`level` 为 `None` 表示「证据不够，不动」。

    六条按顺序判，命中即停（顺序本身就是规则，别改成集合判断）：

    1. 一题没答 → 不动。0 级表示「没测过」，不是「不会」；
    2. 有章**答满**且没过 → 1。这条优先于「别的章全过」：一段里既有全过的章、
       又有答满还错的章，说明底线不牢，给 2 是虚的。只降不升的理由也在这——
       3 级会把讲法压到最省，一次答满还错就不该继续最省；
    3. 每章都有题库且每章全过，且开放题齐全由本地规则判过 → 3；
    4. 每章都有题库且每章全过 → 2；
    5. 至少一章全过 → `max(现值, 1)`。不直接给 1：他已经全过一章，
       不能因为「别的章还没测」把他的 2 级打下来；
    6. 其余（答过但没答满一章、也没答错）→ 不动。

    第 2 条要求「答满」，是因为半章里错一题不足以否定整段——
    与掌握度那边 `mastery_target` 的取舍一致，两处口径别分叉。
    """
    current = max(0, min(3, int(current or 0)))
    if int(stats.get("answered") or 0) <= 0:
        return None, ""

    rows = stats.get("chapter_rows") or []
    failed = [row for row in rows if row.get("complete") and row.get("failed")]
    if failed:
        head = failed[0]
        detail = "%s 有题没过（%d/%d）" % (
            head.get("id"), head.get("passed") or 0, head.get("total") or 0)
        if len(failed) > 1:
            detail += "，另有 %d 章" % (len(failed) - 1)
        return 1, "章节实测：" + detail

    with_quiz = int(stats.get("with_quiz") or 0)
    full = int(stats.get("full") or 0)
    passed = int(stats.get("passed") or 0)
    if with_quiz > 0 and full >= with_quiz:
        rubric = int(stats.get("rubric") or 0)
        local = int(stats.get("rubric_local_passed") or 0)
        if MAX_LEVEL_FROM_QUIZ >= 3 and rubric >= 1 and local >= rubric:
            return 3, "章节实测：%d 章 %d 题全过，%d 道开放题均由规则判过" % (
                full, passed, rubric)
        return 2, "章节实测：%d 章 %d 题全过" % (full, passed)

    if full >= 1:
        chapters = int(stats.get("chapters") or 0)
        tested = int(stats.get("tested") or 0)
        untested = max(0, chapters - tested)
        started = max(0, tested - full)
        detail = "%d 章全过" % full
        if untested:
            detail += "，另 %d 章未测" % untested
        if started:
            detail += "，%d 章答过但没答满" % started
        return max(current, 1), "章节实测：" + detail

    return None, ""


def sync_quiz_levels(course_id, chapter_id=""):
    """按实测重算一至十段的等级，只写真的变了的行。返回变更列表。

    `chapter_id` 只用来排查「是哪次作答触发的」，不缩小判定范围——
    等级是段级的，只拿一章算会得出错的结论（例如同段另一章答满还错，就漏判了）。

    三条写库纪律，缺一条画像就不可信：
    - 等级没变**不写**：`updated_at` 不能被每次答题刷掉，否则 `stale` 永远不触发；
    - `source` 只在真的改写时写 `quiz`；不动等级就不动来源（诊断写的字样留着）；
    - 每次重读现值，所以同一份作答连判两次，第二次 `changed` 全是 False。

    返回 `[{stage, title, before, after, changed, reason}]`，
    只含「判定有结论」的段，给答题结果里的提示用。
    """
    import quiz as quiz_lib  # 局部导入：quiz 顶部 import 了 course，而 course 又用本模块

    stats = quiz_lib.stage_stats(course_id)
    try:
        skills = database.list_profile_skills(course_id)
    except Exception:
        skills = {}  # 旧库没这张表：当作全未测，不能因此让答题接口 500

    changes = []
    for stage_id, row in stats.items():
        current = int((skills.get(stage_id) or {}).get("level") or 0)
        level, reason = decide_level(row, current)
        if level is None:
            continue
        changed = level != current
        if changed:
            database.upsert_profile_skill(course_id, stage_id, level, reason, "quiz")
        changes.append({
            "stage": stage_id,
            "title": row.get("title") or stage_id,
            "before": current,
            "after": level,
            "changed": changed,
            "reason": reason,
        })
    return changes


def diagnostic_levels(course_id):
    """最近一次诊断每段的结论：`{stage: {level, correct, total}}`。

    为什么要单独解 payload：`profile_skills` 会被实测改写，改写之后「诊断当初判了
    几级」就没地方看了；而跳过权只归诊断（见 `course.skip_stages`），
    等级一降又不能让整段被拉回计划，所以必须留住诊断那一份结论。

    解不出来（旧库 payload 为空、格式变了）就退回读 `source='diagnostic'` 的行；
    两者都没有就返回 `{}`，调用方按「没测过」处理，不抛错。
    """
    try:
        last = database.latest_diagnostic(course_id)
    except Exception:
        last = None
    if last and last.get("payload"):
        try:
            payload = json.loads(last["payload"])
            stages = (payload or {}).get("stages") or {}
        except (ValueError, TypeError, AttributeError):
            stages = {}
        levels = {}
        for stage, row in stages.items():
            try:
                levels[str(stage)] = {
                    "level": max(0, min(3, int(row.get("level") or 0))),
                    "correct": int(row.get("correct") or 0),
                    "total": int(row.get("total") or 0),
                }
            except (TypeError, ValueError):
                continue
        if levels:
            return levels

    try:
        rows = database.list_profile_skills(course_id)
    except Exception:
        return {}
    return {
        stage: {"level": int(row.get("level") or 0), "correct": None, "total": None}
        for stage, row in rows.items()
        if (row.get("source") or "") == "diagnostic"
    }


def stage_levels(course_id):
    """每段两个等级：现在几级、摸底当初判几级。返回 `(current, diag)`。

    现值读 `profile_skills.level`（章节自测会改写它），诊断值读最近一次卷子。
    两个都报，是因为「诊断 2 级、实测被打回 1 级」只给一个数字看不出真相——
    用户会以为画像根本没更新。0 表示没测过，不是「0 级」。

    **只给展示用，不参与排期算术**：要排哪些章走 `course.skip_stages`，它只认
    诊断快照。若这里参与判定，答错三题就能把整段拉回计划——跳过权会变成
    跟着最近一次自测抖动的开关。
    """
    try:
        rows = database.list_profile_skills(course_id) or {}
    except Exception:
        rows = {}  # 旧库没有这张表：当全未测，页面不能因此打不开
    current = {
        str(stage): int((row or {}).get("level") or 0) for stage, row in rows.items()
    }
    try:
        diag = diagnostic_levels(course_id) or {}
    except Exception:
        diag = {}
    return current, {
        str(stage): int((row or {}).get("level") or 0) for stage, row in diag.items()
    }


# ---------- 画像页：10 个阶段各自什么水平 ----------

def _days_since(text):
    """SQLite 的 CURRENT_TIMESTAMP 是 UTC，这里也按 UTC 算，别混本地时间。"""
    if not text:
        return None
    try:
        stamp = datetime.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return None
    return max(0, (datetime.utcnow() - stamp).days)


def _last_diagnostic(course_id):
    try:
        last = database.latest_diagnostic(course_id)
    except Exception:
        return None  # 旧库没这张表：当作没测过，画像页照常渲染
    if not last:
        return None
    at = last.get("finished_at") or last.get("created_at")
    return {
        "id": last["id"], "at": at, "age_days": _days_since(at),
        "total": last.get("total") or 0, "correct": last.get("correct") or 0,
    }


def overview(course_id):
    """画像页要的全部事实：每个阶段判几级、凭什么、什么时候测的、实测推没推翻。

    只读不写。这里刻意**不重算等级**——等级是写入时留下的结论，
    重算会让「上次测出什么」随着规则调整而变，画像就没有对照价值了。

    实测的结论已经写进 `level`（`sync_quiz_levels`），所以这里要同时给出
    `diag_level`：诊断当初判了几级。两者不一致时，界面才说得清
    「摸底说你会，章节实测打回来了」——只给一个 `level` 是看不出这件事的。
    """
    import quiz as quiz_lib  # 局部导入：quiz 顶部 import 了 course

    course = course_lib.load_course(course_id)
    chapters = course.get("chapters") or []

    try:
        skills = database.list_profile_skills(course_id)
    except Exception:
        skills = {}  # 旧库未迁移：当成全未测，页面不能因此打不开
    try:
        diag = diagnostic_levels(course_id)
    except Exception:
        diag = {}
    try:
        totals = quiz_lib.quiz_totals(course_id)
    except Exception:
        totals = {}
    try:
        answered_map = database.quiz_pass_summary(course_id)
    except Exception:
        answered_map = {}

    by_stage = {}
    for chapter in chapters:
        by_stage.setdefault(str(chapter.get("stage") or ""), []).append(chapter)

    rows = []
    for index, stage in enumerate(course.get("stages") or []):
        stage_id = str(stage.get("id") or "")
        own = by_stage.get(stage_id) or []
        with_quiz = tested = fully = failed = 0
        for chapter in own:
            total = int(totals.get(chapter["id"]) or 0)
            if total <= 0:
                continue  # 这章还没出题库，不算覆盖
            with_quiz += 1
            counts = answered_map.get(chapter["id"]) or {}
            answered = int(counts.get("answered") or 0)
            passed = int(counts.get("passed") or 0)
            if answered:
                tested += 1
            if answered >= total and passed >= total:
                fully += 1
            if answered > passed:
                failed += 1

        skill = skills.get(stage_id) or {}
        level = max(0, min(3, int(skill.get("level") or 0)))
        source = skill.get("source") or ""
        age = _days_since(skill.get("updated_at"))
        diag_row = diag.get(stage_id) or {}
        diag_level = max(0, min(3, int(diag_row.get("level") or 0)))
        # 「测过」= 有画像行或有一次诊断结论，跟分数无关。只用来分清 0 级的两种含义，
        # 不参与跳过、排期、过期这些真正的判定。
        # 变量名不能叫 tested：上面 `with_quiz = tested = fully = failed = 0` 里那个
        # tested 是「答过几章的计数」，覆盖掉它，页面就会写「实测 true/3 章答过」。
        judged = bool(skill) or bool(diag_row)
        diag_tested = bool(diag_row)
        diag_evidence = ""
        if diag_row:
            if diag_row.get("total") is not None:
                diag_evidence = "诊断卷 %d/%d 题答对" % (
                    diag_row.get("correct") or 0, diag_row.get("total") or 0)
            else:
                diag_evidence = "诊断判 %d 级" % diag_level
        rows.append({
            "id": stage_id,
            "no": index + 1,
            "title": stage.get("title") or stage_id,
            "level": level,
            "label": level_label(level, judged),
            "tested": judged,
            "evidence": skill.get("evidence") or "",
            "source": source,
            "source_label": SOURCE_LABELS.get(source, ""),
            "updated_at": skill.get("updated_at"),
            "age_days": age,
            "diag_level": diag_level,
            "diag_tested": diag_tested,
            "diag_label": level_label(diag_level, diag_tested),
            "diag_evidence": diag_evidence,
            # 跳过权只归诊断：实测把等级降下来不能把整段拉回计划，
            # 也不能反过来把没测过的章说成可跳过（见 course.skip_stages）
            "skip": diag_level >= course_lib.SKIP_LEVEL,
            "quiz": {
                "chapters": len(own),
                "with_quiz": with_quiz,
                "tested": tested,
                "fully_passed": fully,
                "failed": failed,
            },
            # 「诊断说会，现在不会了」：判据是诊断≥2 且现值更低。
            # 不能写成「level≥2 且实测没过」——等级已经被实测降下来了，
            # 那个写法永远为假，这行提示就再也不会出现。
            "challenged": diag_level >= course_lib.SKIP_LEVEL and level < diag_level,
            "stale": bool(level > 0 and age is not None and age >= STALE_DAYS),
        })

    return {
        "course": {"id": course_id, "title": course.get("title") or ""},
        "stages": rows,
        "last": _last_diagnostic(course_id),
        # 画像的刻度是 0-3（能讲算满分），不是诊断卷的 0-2：诊断测不到 3 级，
        # 但章节开放题能。用 2 当满分会让「能讲」永远画成溢出。
        "max_level": 3,
        "skip_level": course_lib.SKIP_LEVEL,
        "stale_days": STALE_DAYS,
        "totals": {
            "measured": sum(1 for row in rows if row["level"] > 0),
            "skipping": sum(1 for row in rows if row["skip"]),
            "challenged": sum(1 for row in rows if row["challenged"]),
        },
    }


# ---------- 对话里的讲解口径 ----------

# 画像的用处不止「跳过哪几段」：同一句「token 是什么」，对 1 级的人要从
# 「你每天打字发微信」说起，对 3 级的人一句「切词后的最小单位，决定上下文长度」
# 就够了。
#
# 这段是被真机反复打回来才定成这样的，结论有两条：
#
# ① 档位必须由程序定。把三档并列交给模型，它不会按「这个人会不会」选，而是按
#    「这题看起来基础不基础」选——问 s1 的 token 时，明明 s1 没测过，它照样用
#    术语讲，还顺手把「你是 2 级」写进回答。
# ② 指令必须短。同一段 600 字的讲解要求，接在 SYSTEM_PROMPT 后面，模型照样
#    输出 1300 字、带 emoji 和表格；压成「不要 emoji、表格、小标题，200 字内」
#    这一句，立刻变成 185 字的白话。长指令会被长提示淹没，短指令才落地。
#
# 所以这里只留一句格式要求，不列等级表、不写理由、不给示例。等级只在句首出现
# 一次，并且明令不许念给用户。
LEVEL_RULES = {
    0: "一段话，150 字内：先说它解决什么问题，配一个他日常见过的场景，术语第一次出现就解释。",
    2: "先一句定义和适用边界，再给机制或最短可跑代码，500 字内；不打比方、不复述入门概念。",
    3: "一句话结论，再最多三条取舍或坑，200 字内；不解释定义、不铺垫。",
}
# 1 级按 0 级写：听过和没听过，在「要不要解释术语」上没有区别。
LEVEL_RULES[1] = LEVEL_RULES[0]

# 问题定位不用章节文本打分：试过 recall 的二元组匹配，短问句命中率太低——
# 「怎么让模型调用工具」一章都匹配不到，「ReAct 是什么」还会被《多智能体真有用吗》
# 抢走。关键词表是手写的，但可测、可解释、零延迟；换课程时要跟着换。
STAGE_KEYWORDS = {
    "s1": ("token", "上下文窗口", "上下文", "embedding", "向量", "采样", "temperature",
           "注意力", "幻觉", "词表"),
    "s2": ("提示词", "prompt", "system prompt", "few-shot", "少样本", "结构化输出", "json"),
    "s3": ("工具调用", "调用工具", "function calling", "tool call", "工具", "参数 schema"),
    "s4": ("react", "agent 循环", "循环", "规划", "plan", "反思", "观察", "推理链"),
    "s5": ("记忆", "memory", "长期记忆", "召回", "遗忘"),
    "s6": ("rag", "检索", "知识库", "切块", "chunk", "重排", "rerank", "向量库"),
    "s7": ("工程化", "部署", "重试", "超时", "并发", "成本", "日志", "可观测", "缓存"),
    "s8": ("评测", "评估", "eval", "benchmark", "准确率", "回归", "打分"),
    "s9": ("多智能体", "multi-agent", "编排", "workflow", "langgraph"),
    "s10": ("收尾", "作品", "上线", "项目演示"),
}


def _hit(word, text):
    """英文词按词边界，中文按子串：否则 react 会在 reaction、plan 会在 planet 里命中。"""
    word = word.lower()
    if word.isascii():
        return re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(word), text) is not None
    return word in text


def _stage_by_keywords(question):
    """命中词最多的那一段；平票取更靠前的（更基础，宁可讲细一点）。"""
    text = str(question or "").lower()
    if not text.strip():
        return ""
    best, best_hits = "", 0
    for stage, words in STAGE_KEYWORDS.items():
        hits = sum(1 for word in words if _hit(word, text))
        if hits > best_hits:
            best, best_hits = stage, hits
    return best


def _stage_for_question(question="", chapter_id="", course_id=None):
    """问题属于哪一段：先看关键词，问不出来再用他打开的那一章。"""
    stage = _stage_by_keywords(question)
    if stage:
        return stage
    if chapter_id:
        try:
            chapters = course_lib.decorate(course_lib.load_course(course_id))["chapters"]
        except Exception:
            return ""
        chapter = next((c for c in chapters if c.get("id") == chapter_id), None)
        if chapter:
            return str(chapter.get("stage") or "")
    return ""


def style_hint(course_id, with_levels=True, question="", chapter_id=""):
    """一句话说明这次该怎么讲。没测过（全 0）返回空串，不做任何猜测。

    没测过就不注入，是这条功能的边界：模型宁愿中性作答，也不能因为「看不出来」
    就自己给用户安一个水平——那等于凭语气猜学历。

    with_levels 只为兼容调用方保留：等级表已经整段删掉，它既稀释那句关键的
    格式要求，也没有实际作用（模型只需要本次这一档）。导师模式的等级事实由
    course.tutor_context 提供。
    """
    try:
        data = overview(course_id)
    except Exception:
        return ""  # 旧库没画像表：当作没测过，对话照常
    if not any(int(row.get("level") or 0) > 0 for row in data["stages"]):
        return ""

    target = _stage_for_question(question, chapter_id, course_id)
    row = next((item for item in data["stages"] if item["id"] == target), None) if target else None
    if row is None:
        # 闲聊、写作、改代码不该被套上教学口吻；只有明显在问课程概念时才退回入门档。
        return ("【讲解格式 · 内部，别念出来】没定位到题目属于哪一段：如果是课程概念，"
                "按入门讲——" + LEVEL_RULES[0] + "不是课程内容就正常回答。"
                "不要 emoji、表格、小标题。")

    level = int(row.get("level") or 0)
    # 诊断说会、实测没过的那几段按 1 级讲：他听过，但没写出来过。
    if row.get("challenged"):
        level = min(level, 1)
    if level <= 0:
        head = "本题属第 %s 段 %s，这一段还没测过。" % (row["no"], row["title"])
    else:
        head = "本题属第 %s 段 %s，他 %d 级。" % (row["no"], row["title"], level)
    if row.get("stale"):
        # 只加四个字：过期结论不该当成刚测的，但也不值得为此多写一句。
        head += "（这条测得较早）"
    return ("【讲解格式 · 内部，别念出来】" + head + "按这个写："
            + LEVEL_RULES.get(level, LEVEL_RULES[0])
            + "不要 emoji、表格、小标题，也不要提等级。")
