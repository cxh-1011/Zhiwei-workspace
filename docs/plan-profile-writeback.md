# 实测回写画像：把「定制」从一次性变成持续

> 第 1 期（补回路）第 1 步的落地案。只改画像的证据链，不动判分规则、不动题库、不动课程正文。
> 相关文档：`docs/plan-quiz-profile.md`（题库与摸底的整体设计）、`docs/plan-schedule.md`（排期）。

## 0. 一句话

章节自测现在只写 `quiz_attempts` 和 `course_progress.mastery`，**从不写 `profile_skills`**；
而跳章、讲解口径、导师上下文全都只读 `profile_skills`。
所以"按基础定制"这件事，目前只发生在开学第一天——学两周之后，系统对你的认知没有更新过一个字。
这一步就是把第二条证据链接上，并把"谁说了算"定死。

## 1. 断点在哪（都是代码事实，不是推测）

| 位置 | 现在做什么 | 缺什么 |
|---|---|---|
| `quiz.record()`（quiz.py:549） | 写 `quiz_attempts`、`course_progress.quiz_score`，调 `apply_mastery` | 不碰 `profile_skills` |
| `quiz.apply_mastery()`（quiz.py:605） | 只写 `course_progress.mastery`（2 = 三题全过） | 章级掌握度，不是阶段等级 |
| `profile.apply()`（profile.py:34） | 全仓**唯一**写 `profile_skills` 的地方，`source="diagnostic"` | 只被 `/diagnostic/submit` 调用 |
| `profile.overview()`（profile.py:124） | 算了每段的 `tested / fully_passed / failed`，只用来显示 | 注释明写「要不要让它改判等级是另一件事」 |
| `course.skip_stages()`（course.py:136） | 读 `profile_skills.level >= 2` | 这一列一旦被实测改写，跳过权会跟着等级漂 |
| `course.decorate()` → `recommend_next()` | 只认 `course_progress.status` | 答完三题 ≠ 学完，计划里这一章还在 |
| `profile.style_hint()`（profile.py:301） | 按 `level` 决定讲多深 | 等级不更新，学完一段后还在按入门讲 |

**四条后果，按严重度排：**

1. 学完 5 章、答对 15 题之后，画像仍是摸底那 10 个数字。用户感觉不到"它在了解我"。
2. 诊断判 2 级 → 跳过的章，即使实测打回，画像上仍写着 2 级（只有一个 `challenged` 标签在提示），下一轮判断还是按 2 级走。
3. 讲解口径永远停在开学那天：入门的人学了两周还在听比方，或者反过来，本来就会的人被一直当新手。
4. 排期只能靠手点"学完"缩短；答完所有题但没点按钮，计划里那几章照样排着。

## 2. 六个必须先拍板的取舍

不先定这六条，写出来的代码一定会自相矛盾。每条都给反例。

### 2.1 谁能改等级：实测优先，诊断只补空位

- **实测**（章节自测）：每段 6~12 题，含开放题，逐章判——**定为第一证据**。
- **诊断**（摸底）：每段 2 题，只有选择填空——**定为开局定位，不是随时重置**。

规则：某段已有实测结论且未过期（`STALE_DAYS = 30`），重测诊断**不覆盖**这一段；没有实测、或实测已过期，诊断照旧写。

反例（为什么要有这条）：诊断 2 题全对就判 2 级、把实测刚打回的 1 级顶掉，用户会觉得"我刚答错三题，它当没看见"。反过来，如果实测放了三个月，2 道新题当然该能改写旧结论——这就是过期例外存在的理由。

### 2.2 等级按阶段，计划按章

`profile_skills` 是 10 行、一段一行，这个粒度不改（见 database.py:167 的注释：定制路线的决策单位是"从哪段插进去"）。但**排期不能跟着阶段等级走**，否则一段里错一题，整段 3~4 章全被拉回计划。

所以两件事分开：

- 阶段等级 → 影响**讲多深**、影响画像页与导师的说法；
- 章节状态 → 影响**排哪几章**（`mark_skipped` 已经是逐章判的，保持）。

### 2.3 跳过权只归诊断

`skip_stages()` 现在读 `profile_skills.level`。一旦等级被实测改写，就会出现两个连锁问题：

- 等级从 2 降到 1 → 整段章重新排进计划（一次答错，多出一整段的量，3 章就是 120 分钟）；
- 等级从 0 升到 2（实测全过）→ 把这一段**没测过的章**也标成可跳过。

两条都不对。结论：**跳过权只来自诊断**，实测只改"讲多深"，不改"跳不跳"。这跟界面上现有的说法（"摸底诊断判定这几个阶段他已经会了"）也是一致的。

需要动的地方：`skip_stages()` 改读最近一次诊断的结论（`diagnostics.payload` 里本来就存着每段的 `level/correct/total`），而不是 `profile_skills.level`。旧库没有 payload 时，退回读 `source='diagnostic'` 的那一行。

### 2.4 三题全过 → 自动标「学完」

这一条**会推翻现有约定**，先说明白：`database.set_course_progress()` 的注释写着
"答完题不等于学完这一章"（database.py:851），`test_quiz_mastery.py:120` 也钉着
"三题全过后 status 仍是 todo"。当时的理由是"学完"是用户的声明，判分是另一回事。

但排期只认 `course_progress.status`（`_is_passed`，course.py:122）。只要这条不变，
答完 33 章 99 道题、题题全对，计划里那 33 章照样一天一章排着——"实测回写画像"就只改了显示，没改任何决定。

两条路：让"全部答对"也算满足，或在判分时就写 `status='done'`。选后者：

- 只有一套真相（`status`），不会出现"目录显示未学、计划却不排它"；
- 三题里有一道开放题，全过比手点一下更能证明学会了；
- 撤销按钮仍然有效：用户点撤销 → 回 `todo`，等下次答题再自动标。**显式操作永远压过推断。**

只升不降：答错不会把 `status` 打回 `todo`（`apply_mastery` 已经只降 `mastery`，不动 `status`，这条保持）。
留常量 `AUTO_DONE_ON_QUIZ = True`，想守住旧约定就关掉，判定逻辑不用动。

代价：用户会觉得"它替我做决定"。所以前端要在答题结果里写一句"三题全过，这一章已标记学完（可撤销）"，别让状态自己变。

### 2.5 3 级给不给：给，但要卡死条件

画像刻度是 0~3，`overview` 的 `max_level` 早就是 3，`LEVEL_RULES[3]` 也写好了，但**至今没有任何路径能产出 3 级**（诊断封顶 2，实测不回写）。这等于"能讲"这一档是死的。

建议开，条件是：该段**每一章都全过**，且该段**所有开放题都是本地规则判过的**（`grader='local'`）。

为什么排除模型判过的开放题：`grade_with_model` 只在"说到一部分"时兜底，把 60 分抬到 80 是它的正常工作，但这条结论不可复现。3 级会直接改变讲法（"一句话结论 + 最多三条"，不再解释定义），拿一次模型抬分去换这个，风险不对等。

留一个常量 `MAX_LEVEL_FROM_QUIZ = 3`，想收回去改成 2 就行，不用改判定逻辑。

### 2.6 部分作答不动等级

只有零散几题答过（不足一整章 3 题）时，不改等级，只更新覆盖度显示。
理由：一题答对说明不了这一段会了，但也不该因为"还没答完"就被降级。挂在"一章答满"这个门槛上，两条都避开。

## 3. 分级表（照这个写代码）

每段先算统计，再按顺序判，命中即停：

| 顺序 | 条件 | 等级 | 依据文案（写进 evidence） |
|---|---|---|---|
| 1 | 该段一题没答 | 不动 | — |
| 2 | 有一章答满且有题没过 | **1** | `章节实测：s1c2 有题没过（2/3）` |
| 3 | 每章都有题库、每章都全过、该段开放题 ≥1 道且全部由规则判过 | **3** | `章节实测：3 章 9 题全过，3 道开放题均由规则判过` |
| 4 | 每章都有题库、每章都全过 | **2** | `章节实测：3 章 9 题全过` |
| 5 | 至少有一章全过（其余未测） | `max(现值, 1)` | `章节实测：1 章全过，另 2 章未测` |
| 6 | 其余（答过但不足一章） | 不动 | — |

三条实现细节：

- **"全过"= 每道题最近一次都 passed**，与 `chapter_state` / `quiz_pass_summary` 同一口径（`MAX(id) GROUP BY chapter_id,item_id`），不另立一套。
- **"每章都有题库"** 是升 2 的必要条件：将来若有章没出题，不能拿没考过的章去换跳过权。
- **降级只降到 1，不降到 0**：0 表示"没测过"，测过但没过是 1，语义不同。

## 4. 改动清单

### 4.1 `database.py`：一条查询

```python
def latest_attempts(course_id):
    """每道题最近一次作答：chapter_id / item_id / kind / passed / grader / created_at。

    与 quiz_pass_summary、chapter_state 同一口径（MAX(id) 分组）。
    一次查全，不在循环里查章。
    """
```

不新增表、不新增列。`quiz_attempts` 里已经有 `kind` 和 `grader`，3 级判定不用读题库文件。

### 4.2 `quiz.py`：证据层 + 一个触发点

```python
def stage_stats(course_id=DEFAULT_COURSE):
    """{stage: {chapters, with_quiz, tested, full, failed,
               items, answered, passed, rubric, rubric_local_passed,
               failed_chapters: [...]}}"""
```

从 `course.load_course` 拿章→段映射，从 `quiz_totals` 拿每章题数，从 `latest_attempts` 拿作答。

`record()` 末尾接两句（局部 import 避免 `quiz ↔ profile` 循环）：

```python
# 三题全过 → 这一章就算学完。只升不降，撤销仍由用户显式操作。
if state["mastery"].get("target") == QUIZ_MASTERY:
    ...set_course_progress(status="done")
    state["auto_done"] = True

import profile as profile_lib
state["profile"] = profile_lib.sync_quiz_levels(course_id, chapter_id=chapter_id)
```

返回结构里多两个键（`auto_done`、`profile`），都是新增，不影响老前端。

### 4.3 `profile.py`：判定与写入

```python
MAX_LEVEL_FROM_QUIZ = 3

def decide_level(stats, current=0):
    """纯函数：统计 + 现值 → (等级 | None, 依据)。None 表示不动。"""

def sync_quiz_levels(course_id, chapter_id=""):
    """按实测重算一到十个阶段的等级，只写变化的行，source='quiz'。
    返回 [{stage, title, before, after, changed, reason}]，给前端提示用。"""

def diagnostic_levels(course_id):
    """最近一次诊断的每段结论 {stage: {level, correct, total}}，从 payload 解。
    解不出来返回 {}，调用方退回读 profile_skills。"""
```

三条写库纪律：

- 等级没变 → **不写**。`updated_at` 不能被每次答题刷掉，否则 `stale` 永远不触发。
- `source` 只在实测真的改写了等级时写 `quiz`；不动等级就不动来源。
- 写之前重读现值，判定在同一个事务外也算得对（幂等：同一份作答连判两次，第二次 `changed=False`）。

### 4.4 `course.py`：跳过权回退到诊断

`skip_stages()` 改成：先问 `profile.diagnostic_levels()`，拿不到再用 `source='diagnostic'` 的行兜底。`mark_skipped()` 一行不用改——它本来就是逐章判"这章有没有题没过"。

`tutor_context()` 增加一句"诊断判 2 级、实测已降到 1 级"的事实（现在只说 challenged，没说等级变了）。

### 4.5 `main.py`：两个接口的字段

- `POST /quiz/{chapter_id}/submit`：返回里带上 `auto_done` 与 `profile`（变更列表）。
- `GET /profile`：每段多 `diag_level` 与 `diag_evidence`；`skip` 改为按诊断算；`challenged` 改为"诊断 ≥2 且现值 <2"。

### 4.6 前端两处文案

- `learn.js` 答题结果块：有 `profile` 变更时加一行"第 1 段画像 1 → 2：3 章 9 题全过"；`auto_done` 时加一句"三题全过，这一章已标记学完（可撤销）"。
- `learn.js` 画像页（现在 912~917 行的说明）：改成"等级按章节实测实时改写，摸底只负责开局定位；标**跳过中**的段只来自摸底判定"。

### 4.7 回填脚本 `backend/rebuild_profile.py`

```
python backend/rebuild_profile.py --dry-run   # 只打印：段 / 现值 / 算出的值 / 依据
python backend/rebuild_profile.py --apply
```

先 dry-run 再 apply。现有库 `profile_skills` 0 行，这次大概率什么都不用改；脚本的价值在于以后判分规则调整时能整表重算（`quiz_attempts` 是只增不改的，随时能重放）。

## 5. 八条不变式

1. `quiz_attempts` 只增不改（`flagged` 除外）——回写是派生，不是改写历史。
2. `status` 由系统只升不降（自动标 done 只做 todo/learning → done，不反向回落）；撤销是用户显式触发，不受此约束。
3. 等级为 `None` 时一行都不写。
4. 等级没变时一行都不写（`updated_at` 保持）。
5. 判定不使用模型。模型只参与单题判分（`grade_with_model`），不参与"这一段几级"。
6. 读接口不写库：`GET /profile`、`GET /course`、`style_hint` 全都不触发回写。
7. 没题库的章不参与升 2；没有 payload 的旧库不因解析失败而报错。
8. 过期（≥30 天）的实测允许被新诊断覆盖；未过期的实测不被覆盖。

## 6. 测试

新增 `backend/test_profile_sync.py`，离线、临时库、不调模型。按场景分组：

| 组 | 场景 | 期望 |
|---|---|---|
| 空 | 一题没答 | 十段全是 0，`changed` 全 False |
| 抬 1 | 答满一章且全过，其余未测 | 该段 1（从 0 抬），不跳到 2 |
| 抬 2 | 该段每章 3 题全过 | 2，`source='quiz'`，依据含"3 章 9 题" |
| 抬 3 | 再加：该段开放题 ≥1 道且全部 `grader='local'` | 3 |
| 卡 3 | 同上但有一道开放题 `grader='model'` | 停在 2 |
| 降 | 诊断 2 级后，一章答满且有题没过 | 1，依据点名那一章，`challenged` 为真 |
| 不动 | 只答了两题且都对 | 等级不变，`changed` 为 False |
| 取最近 | 先全过（2），再重做答错（1），再答对（2） | 依次 2 → 1 → 2 |
| 幂等 | 同一份作答连续同步两次 | 第二次 `changed=False`，`updated_at` 不变 |
| 不覆盖 | 有实测且未过期时重测诊断 | 该段仍是 `source='quiz'` 的结论 |
| 可覆盖 | 把该行 `updated_at` 改成 40 天前后重测诊断 | 诊断接管 |
| 跳过 | 实测把诊断的 2 级降成 1 | `skip_stages` 仍返回该段（跳过权归诊断），但 `mark_skipped` 把没过的那章排除 |
| 没题库 | 模拟某章无题库 | 该段不给 2 |
| 自动完成 | 三题全过 | `status` 变 `done`，`auto_done=True` |
| 不降级 | 全过后重做答错 | `status` 仍是 `done`，`mastery` 降 1 |
| 撤销 | 全过后手动撤销，再答一题 | 再次变 `done` |
| 计划 | 全过 5 章前后各跑一次 `schedule.build`（90 分钟/天） | 17 天 1320 分钟 → 14 天 1120 分钟 |
| 旧库 | 删掉 `diagnostics` 行只留 `profile_skills` | 不抛错，`skip` 退回按行判定 |

要改的既有断言：

- `test_profile.py:151`「s1 等级没被改写（画像只记结论）」——这条正是要被推翻的旧约定，改成"实测没过 → 等级降为 1，来源改章节实测"。
- `test_profile.py:145 test_challenged` 的其他断言随之调整（`challenged` 的判据从"level≥2 且有失败章"改成"诊断≥2 且现值<2"）。
- `test_quiz_api.py:122`「返回掌握度变更 changed=False」不受影响（新增键是加法的），但要补一条"返回里带 profile 变更"。
- `test_quiz_mastery.py:120`「三题全过后不动 status」——与 2.4 直接冲突，改成"自动标 done，撤销可回退"；
  想保留原断言就在该用例里把 `quiz.AUTO_DONE_ON_QUIZ` 置 False。
- `test_quiz_mastery.py:152` 起的重做用例要按新顺序重排（全过 → done、答错 → mastery 1 但 status 仍 done）。

回归：`test_quiz.py`、`test_quiz_mastery.py`、`test_quiz_api.py`、`test_quiz_db.py`、`test_quiz_page.py`、
`test_course.py`、`test_course_skip.py`、`test_profile.py`、`test_schedule.py`、`test_checks.py`。

## 7. 实施顺序（四步，每步能单独验收）

**第 1 步：只读证据层。** 加 `database.latest_attempts()` 与 `quiz.stage_stats()`，写脚本打印十段统计，对着真实数据核对。此步不动任何写路径，跑完删掉脚本也行。

> **已完成（2026-11-29）**，落地细节见第 11 节。真实库输出：33 章 / 99 题 / 全部 0，
> `profile_skills` 0 行——与"画像停在开学第一天"的判断一致。测试 `test_quiz_stats.py` 42 项。

**第 2 步：判定与写库。** `profile.decide_level()` + `sync_quiz_levels()`，接进 `quiz.record()`，加自动 `done`。这一步做完，回路在半数场景已经通了。

> **已完成（2026-11-29）**，落地细节见第 12 节。顺带提前做了第 3 步的三处口径
> （跳过权、`challenged`、诊断不覆盖未过期实测）——不做的话，回路一通就自相矛盾。

**第 3 步：口径收口。** `skip_stages()` 改读诊断、`overview()` 加 `diag_level`、`tutor_context()` 补一句、画像页文案改。

**第 4 步：回填与提示。** `rebuild_profile.py`、答题后的变更提示、`/profile` 字段。

每步结束都跑一遍相关测试；第 3 步会把 `test_profile.py` 打红，这是预期的，一起改。

## 8. 验收标准（对着第 1 期）

用一个脚本化场景验收，不用真机点：

1. 空库 → `profile.overview()` 十段全 0，`schedule.build()`（90 分钟/天）33 章 / 1320 分钟 / **17 天**。
2. 依次提交 s1 三章九题（全对）→ 画像第 1 段变 2（来源章节实测）、三章 `status=done`、
   计划变 30 章 / 1200 分钟 / **15 天**。
3. 重做 s1c2 的一道题答错 → 画像第 1 段降 1、`challenged` 为真、三章的 `status` 仍是 `done`（只升不降）、
   计划不变（跳过权仍在诊断手里；已 done 的章本来就不排）。
4. 再做一次摸底并全对 → 第 1 段仍是 1 级（实测未过期，优先）。
5. 把该行 `updated_at` 改到 40 天前，再摸底全对 → 回到 2 级。

这五条都过，才算"回路接上了"。

## 9. 明确不做

- 不改判分规则、不改题库、不动课程正文一个字。
- 不做错题本、不做 FSRS 复习队列、不做每日一题（第 3 期）。
- 不新增表、不新增列（`rebuild_profile.py` 重放已有 `quiz_attempts` 就够）。
- 不改 `course_progress` 除 `status` 之外的任何字段的写入口。
- 不让模型参与定级，也不让模型决定"这一段该不该跳过"。
- 不做"今天"页——那是第 1 期第 2 步，等这一步的等级真的会动了再做才有意义。

## 10. 风险与回滚

| 风险 | 表现 | 处置 |
|---|---|---|
| 3 级讲得太省 | 有人被"一句话结论"敷衍，追问才展开 | `MAX_LEVEL_FROM_QUIZ` 改 2，一行回退 |
| 自动标学完让人意外 | 答完题进度条自己动了 | 结果块明说 + 撤销仍有效；不做静默 |
| 一次答错降级 | 用户觉得被否定 | 只降 1 级、依据点名到章；讲法上 1 级与 0 级同一套规则，实际影响仅是"不再当你会" |
| 回填把结论改乱 | 历史数据被重算 | 先 `--dry-run`；`profile_skills` 可按 `source` 整表重算，没有不可逆写入 |

回滚方式：把 `sync_quiz_levels` 的调用点去掉，画像立刻回到"只由诊断写"的旧行为；已写入的行不影响功能，只是 `source='quiz'` 暂时没人更新。

---

## 附：第 1 期还剩什么

这一步做完，"画像会动"和"计划会跟着动"就成立了。第 1 期原定的另外两块，按顺序是：

1. **「今天」页**（3 件事 + 1 道复习题）：排期数据已经够，缺的是一个"只回答今天做什么"的入口，以及把逾期、复习、新章合成一张卡片的规则。
2. **计划读画像**：严格说本方案已经覆盖一半（自动 done 会让计划变短），剩下的是"诊断判可跳过的段在计划里怎么呈现"——现在只是不排，没有任何一句解释。

这两块各自值得单独一份方案，不建议和回写混在一次改动里。

## 11. 第 1 步落地记录（只读证据层）

先接证据，再定等级。这一步一个字都没写库：`profile_skills`、`course_progress`、
`quiz_attempts` 的行数在各用例里都断言过前后不变。

### 11.1 两个新函数

| 位置 | 签名 | 说明 |
|---|---|---|
| `database.py`（`list_quiz_attempts` 之后） | `latest_attempts(course_id)` | 每道题最近一次：`chapter_id / item_id / kind / passed / grader / created_at`。按 (章,题) 取 `MAX(id)`，与 `quiz_pass_summary`、`chapter_state` 同一口径 |
| `quiz.py`（`chapter_state` 之后） | `stage_stats(course_id=DEFAULT_COURSE)` | 十段统计，`{stage: {...}}` |

`stage_stats` 的字段（比第 4.2 节多两个，都是读的时候顺手带的）：

| 字段 | 含义 |
|---|---|
| `id` / `title` | 段 id 与标题 |
| `chapters` / `chapter_ids` | 这一段几章、分别是哪些（课程树的事实） |
| `with_quiz` | 其中有题库的章数。**升 2 级必须看它**，没有题库的章不能拿来换「这一段会了」 |
| `tested` | 至少答过一题的章数 |
| `full` | 每道题最近一次都过的章数 |
| `failed` / `failed_chapters` | 答过的题里有没过的章数、这些章的 id（按课程顺序，给依据文案点名） |
| `items` / `answered` / `passed` | 整段题数、已答、已过 |
| `rubric` / `rubric_local_passed` | 已作答的开放题道数；其中**过了且** `grader='local'` 的道数 |

两处口径写在代码注释里，避免下一步自由发挥：

- `rubric` 数的是「已作答的开放题」，不是「通过了的」——按没过的题不该被算进「全部由规则判过」；
- `rubric_local_passed` 要求「过了 **且** 本地判」，所以第 3 级的条件是
  `full == with_quiz` 且 `rubric >= 1` 且 `rubric_local_passed >= rubric`。模型把 60 抬到 80 的那种自然不满足。

### 11.2 打印脚本

`backend/show_quiz_stats.py`（长期留着，是「画像为什么不更新」这个问题的自查入口）：

```
../.venv/Scripts/python.exe show_quiz_stats.py            # 十段表格 + 合计
../.venv/Scripts/python.exe show_quiz_stats.py --json     # 给对拍用
../.venv/Scripts/python.exe show_quiz_stats.py --chapter s1c2   # 一章的逐题明细
```

真实库输出（`chats.db`，33 章 99 题，一题没答）：

```
阶段  章  有题库  考过  全过  有没过  题数  已答  已过  开放题  本地判过  画像现值
s1    3   3       0     0     0       9     0     0     0       0         0 未测
...
合计：99 题，已答 0，已过 0
一题都没答过——画像仍是摸底那一份，这是当前状态，不是脚本出错。
```

有作答时（临时库造的场景：s1 三章全过、s2c1 全错）：

```
s1    3   3       3     3     0        9     9     9     3       3         0 未测
s2    3   3       1     0     1(s2c1)  9     3     0     1       0         0 未测
```

`画像现值` 这一列恒为 0 未测，正是这一步要证明的事：证据已经有了，但没人拿它去改等级。

### 11.3 两条已知边界（写在这里，免得当成 bug 查）

- **题库删改题后旧作答仍算数**：`stage_stats` 只用 `quiz_totals` 数题、不逐章 parse 题库（33 个文件各
  validate 一次太重）。所以手工删掉一题后，那题的旧作答还会被算进 `answered`。只发生在改题库的时候，
  届时重跑一次摸底比留一套逐题对齐逻辑划算。
- **章挂到未声明的段**：课程树里 `stage` 写了十段之外的 id 时，`stage_stats` 会给它新建一行而不是丢数据。
  正常情况下不会出现，出现时宁可多一行也不能让统计少章。

### 11.4 测试

`backend/test_quiz_stats.py`，42 项，离线、临时库、不调模型：空库基数（33 章 / 99 题）、
每题取最近一次、字段完整、不跨课程、与 `quiz_pass_summary` 同口径、答两题不算全过、
三题全过、全过后答错（`failed_chapters` 点名）、开放题 grader 两种、同段两章、不串段、只读。

回归：`test_quiz` 146、`test_quiz_db` 88、`test_quiz_mastery` 36、`test_course` 62、
`test_course_skip` 55、`test_profile` 79、`test_schedule` 99、`test_checks` 174、
`test_quiz_api` 31、`test_quiz_page` 50 全过。

下一步（第 2 步）可以直接拿 `stage_stats` 写 `decide_level()`——分级表的输入已经齐了。

## 12. 第 2 步落地记录（判定与写库）

回路接通了：答完章自测 → `profile_skills` 会被改写 → 画像页、导师、讲解口径立刻跟着变。
真实库仍是 0 行（没人做过题），所以线上现象不变，变的是「一答就有反应」。

### 12.1 三分级判在哪

| 位置 | 内容 |
|---|---|
| `profile.decide_level(stats, current)` | 纯函数，六条顺序判，返回 `(level \| None, reason)` |
| `profile.sync_quiz_levels(course_id, chapter_id="")` | 遍历十段，只写真的变了的行，`source="quiz"` |
| `quiz.mark_done_if_passed()` + `AUTO_DONE_ON_QUIZ` | 三题全过 → `status=done`，返回「这次是不是刚翻」 |
| `quiz.record()` | 末尾串起来：mastery → auto_done → profile |

`decide_level` 的六条（顺序即规则，别改成集合判断）：

1. 一题没答 → 不动；
2. **有章答满且没过 → 1**（优先于「别的章全过」——一段里既有全过又有答满还错，
   说明底线不牢，给 2 是虚的；这条也是唯一能把 3 级降下来的路径）；
3. 每章都有题库、每章全过、开放题齐全由本地规则判过 → 3；
4. 每章都有题库、每章全过 → 2；
5. 至少一章全过 → `max(现值, 1)`；
6. 其余（答过但没答满、也没答错）→ 不动。

第 2 条要求「答满」，和 `mastery_target` 的取舍保持一致：半章里错一题不足以否定整段。
实测也确认了这条必要——`probe_profile` 原来只答错第一题，画像**不动**（1/3 未答满），
改成三题全错才降级。

### 12.2 写库的三条纪律（都有测试钉着）

- 等级没变不写：`updated_at` 不能被每次答题刷掉，否则 `stale` 永远不触发；
- `source` 只在真改写时写 `quiz`，不动等级就不动来源；
- 幂等：同一份作答连判两次，第二次 `changed` 全 False、`updated_at` 不变。

### 12.3 顺带收口的三处（本来排在第 3 步，不提前会自相矛盾）

| 位置 | 改成 | 为什么必须现在改 |
|---|---|---|
| `course.skip_stages()` | 读 `profile.diagnostic_levels()`，旧库退回 `source='diagnostic'` 的行 | 还读 `profile_skills.level` 的话，实测降级会让**整段 3~4 章被拉回计划**；实测升级又会把**没测过的章**标成可跳过 |
| `profile.overview()` 的 `challenged` | 「诊断 ≥2 且现值更低」，并新增 `diag_level`/`diag_evidence` | 旧判据「level≥2 且有失败章」在等级被降下来之后**永远为假**，提示再也不会出现 |
| `profile.apply()` | 某段已有未过期的实测（`source='quiz'` 且 < 30 天）时，只存 payload、不覆盖那一行 | 否则重测一次摸底就把刚打回来的等级盖掉，用户会觉得「我刚答错它当没看见」 |

`apply()` 返回的 `levels` 现在是**生效后**的现实：被保留的那段带 `kept: True` 和实测等级。
诊断的每题作答照样进 payload，随时能重放对拍。

`tutor_context()` 那句也改了：从「那几章已经重新排回推荐」改成
「摸底判了 N 级，但章节实测有题没过、已降到现在的等级，别再当他会这一段」——
跳过权仍在摸底手里，说「排回推荐」是错的（只有没过的那一章会被排除）。

### 12.4 前端补的两句（不做静默）

- 答题结果块：`auto_done` 时加「三题全过，这一章已标记学完（在目录里可以改回未学完）」；
  `profile` 有变更时逐条加「画像 · 工具调用 0 → 1 级：章节实测：1 章全过，另 3 章未测」。
- 画像页说明重写：等级随实测改写、跳过只归摸底、实测 30 天没更新就让位给下一次摸底。

`syncQuizToCourse()` 顺手把 `chapter.status='done'` 就地改掉，免得 `loadCourse()` 回来前
目录闪一帧「还没学完」。

### 12.5 验证

| 层 | 结果 |
|---|---|
| 新增 `test_profile_sync.py` | 53 项：六条判级、半章不动、一章全过另一章答满错（按 1 级）、取最近、幂等、没题库、诊断不覆盖未过期实测 / 过期后接管、跳过权、自动完成、排期变短、答错不倒退 |
| `test_quiz_mastery.py` | 47 项：新增「自动标 done 只翻一次」「撤销后能再标」「关掉开关回旧行为」 |
| `test_quiz_api.py` | 33 项：接口带回 `auto_done` 与 `profile` |
| `test_profile.py` | 82 项：`challenged` 与「实测降级、来源改写、诊断结论仍留」按新语义改过 |
| 全量后端 | 38 个测试文件全过 |
| 端到端（临时库 + 无头 Edge） | `probe_profile.py` 23 项：诊断判 2 → 三题全错 → 画像降 1、来源变章节实测、页面写「实测没过」；`probe_quiz_result.py` 16 项：页面里真点三次提交 → 结果块出现「已标记学完」「画像 · 工具调用 0 → 1 级」、`/course` 里 status 变 done |

真实 `chats.db` 四张表仍是 0 行——测试全程走临时库（`serve.py` + `SMOKE_DB`）。

### 12.6 第 3/4 步还剩什么

- 第 3 步：并排显示已做（第 13 节）。剩下 `style_hint` 是否要在提示里区分「实测降下来的」。
- 第 4 步：`rebuild_profile.py`（整表重算 + `--dry-run`）、`POST /quiz/.../submit` 顶层字段、
  画像页文案再对一遍。

## 13. 第 3 步落地记录（诊断与现值并排）

只改前端（`learn.js` / `learn.css`）与两个探针，后端一行没动：`overview()` 早就带了
`diag_level` 和 `diag_evidence`，缺的只是画出来。

### 13.1 并排的规则

| 情况 | 右侧显示 | 颜色 |
|---|---|---|
| 摸底与现值一致（含都是 0） | `能写` / `未测` | 原样式 |
| 降级 | `诊断 能写 → 现 听过` | 「现」用示警棕 `#a2603a`，和「实测没过」同一个色 |
| 升级 | `诊断 未测 → 现 听过` | 沿用等级色，不额外标色 |

文案用**等级名**而不是「2 → 1」：1 级对新人没有意义，「听过 / 能写 / 能讲」才是他记得住的词。
`title` 挂着 `diag_evidence`，悬停能看到「诊断卷 2/2 题答对」。

分级条上补一道刻痕（`<u>`，2px 竖线）标出摸底判到哪：降级时读作「原来到这儿，现在只剩前面这一截」，
升级时刻痕在最左。刻痕只在两边不一致时出现，一致时条就是一条纯进度。

页头加一句 `N 段被实测改写（M 段降级）`：十行里哪几行被动过，不数一遍是看不出来的。

### 13.2 顺手修的两处

- **「章节实测 · 章节实测：…」**：依据文案自己就以来源名开头，再拼 `source_label` 会重复。
  改成 `evidence.startsWith(source_label)` 时只留一份。
- **`<div class="pf-row">` 加 `data-stage`**：探针要按段定位，不必再数行号。

### 13.3 窄屏

`诊断 能写 → 现 听过` 比原来多一个箭头和四个字，390/320 最容易挤成两行。给 `.pf-head`
补 `flex-wrap:wrap`（挤出就整块掉下一行、靠右），`.pf-lv.shift` 用 `inline-flex + nowrap`
保证自己不会被拆开。390 实测：高度 14px（一行）、右边界不越卡片。

### 13.4 验证

| 层 | 结果 |
|---|---|
| `probe_profile.py` | 33 项（原 26 + 新增 7）：接口带 `diag_level`、s1 并排文本 `诊断 能写 → 现 听过`、`down` 类、刻痕存在、s2 不并排、页头数出「1 段被实测改写（1 段降级）」、390 下仍一行且不越界 |
| `probe_quiz_result.py` | 19 项（原 16 + 新增 3）：同一份数据反过来看，s3 写成 `诊断 未测 → 现 听过`、`up` 类、刻痕在 0 处 |
| 截图 | `12-profile.png`（1440）、`12-profile-390.png`（390）、`12-profile-up.png`（升级态） |

### 13.5 当时留着、第 14 节已处理的两条

- **`style_hint` 不区分来源**：复查后确认**不用改**——`style_hint` 里已经有
  `if row.get("challenged"): level = min(level, 1)`，被实测打回来的段本来就按 1 级讲。
  这条当时是凭印象记的，代码里已经有了。
- **`skip` 与 `challenged` 同时为真时只显示「实测没过」**：用 `else if` 写的，
  导致「跳过中」消失。改成两个独立判断，两标并存，说明里补一句「同时出现就是整段仍可跳、
  只有没过的那一章被拉回」。不需要后端加失败章名单——依据那行本来就点了名。

## 14. 第 4 步落地记录（整表重算、顶层字段、文案终校）

第 1 期收尾。三件事：一个能重放历史作答的脚本、一个不再把副作用塞进章节状态的接口、
两处说了半年却没说清的标签。

### 14.1 `rebuild_profile.py`

```
../.venv/Scripts/python.exe rebuild_profile.py              # 预演（等于 --dry-run）
../.venv/Scripts/python.exe rebuild_profile.py --apply      # 真写
../.venv/Scripts/python.exe rebuild_profile.py --reset      # 现值按 0 算
../.venv/Scripts/python.exe rebuild_profile.py --json       # 对拍
```

为什么需要它：`quiz_attempts` 只增不改，判级规则却会变（第 2 条那条「答满一章」就是
一次口径调整）。规则一动，历史结论和新规则对不上，而用户不可能把 33 章重做一遍。
脚本重放已有作答，把十段按**现在**的规则重判一次。

**`current` 取现值（默认）还是 0（`--reset`），是这一步最需要想清楚的地方：**

| | 传什么 | 后果 |
|---|---|---|
| 默认 | 画像现值 | 与答题时的增量回写**完全同口径**（`decide_level` 第 5 条 `max(current,1)` 会保底），重算不会凭空造出一条新规则 |
| `--reset` | 0 | 只信章节实测。诊断判 2 级、实测只答满一章的段会从 2 掉到 1——诚实，但等于不认摸底 |

所以默认不是"重算"，是"按现规则复核"；`--reset` 才是严格重放。两个都要有，因为
"规则改了想全量重判"和"库被人改乱了想修回来"是两种需求，结论不一样。

结论用表格打出来：段 / 名称 / 现值（带来源）/ 算值 / 动作 / 依据。`--reset` 时算值后面标
「（按 0 算）」，否则「现值 2、算值 2、动作不变」会看得莫名其妙。

写库仍然是**只写变了的行**，`source` 写 `quiz`。没变的不碰，`updated_at` 保持——
和第 12.2 节那三条纪律同一套。

两个边界：

- **课程树里没有的段**（段改名、拆并留下的孤儿行）：不删，但打印一行提醒。
  这里必须直读 `profile_skills`——`overview()` 是按课程树的段遍历的，孤儿段根本不会出现在返回里。
- **`--apply` 与 `--dry-run` 同时给**：argparse 直接退 2，不做"以 --apply 为准"这种猜测。

### 14.2 接口顶层字段

`POST /quiz/{chapter_id}/submit` 原来把 `auto_done` 和 `profile` 塞在 `quiz` 里。`quiz` 是
`chapter_state()` 的返回，语义是"这一章的逐题状态"，把"这次提交的副作用"塞进去是错的——
前端还会把它整个存进 `state.chapter.quiz.state`，等于两份真相。

改成 `state = dict(state)` 后 `pop` 出来放顶层：

| 字段 | 含义 |
|---|---|
| `auto_done` | 这次提交是不是刚把这一章从「没学完」翻成「学完」 |
| `profile_changes` | 这次提交让哪几段画像变了（含没变的，前端自己筛 `changed`） |

名字用 `profile_changes` 而不是 `profile`：`/profile` 是另一个接口，同名容易在日志里认错。
`quiz` 里不再留副本——同一件事存两份，迟早有一份忘记改。前端三处改读顶层（`syncQuizToCourse`
多收一个 `autoDone` 参数）。

### 14.3 两个标签

`skip` 与 `challenged` 可以同时为真：跳过权归摸底（整段仍可跳），实测只把没过的那一章拉回来。
原来写成 `else if`，`challenged` 一真「跳过中」就消失，用户会以为整段不跳了，而目录里另外几章
还打着跳过标。改成两个独立判断，并在画像页说明里补一句：

> 两个标同时出现，就是整段仍可跳、只有没过的那一章被拉回，依据里会点名是哪一章。

不需要后端多给失败章名单——依据那行本来就写着「章节实测：s1c1 有题没过（0/3）」。

`style_hint` 那条复查后确认不用改：第 13.5 节记的"应该区分被实测降下来的"实际已经实现，
`style_hint` 里有 `if row.get("challenged"): level = min(level, 1)`。

### 14.4 验证

| 层 | 结果 |
|---|---|
| 新增 `test_rebuild_profile.py` | 44 项：空库不写、预演不写、apply 写 1 行、幂等（`updated_at` 不变）、重算与增量回写同口径（等级与依据文案逐字比）、半章不动、`--reset` 把诊断的 2 级降成 1、孤儿段只提示不删、`--json` 可解析、参数互斥退 2 |
| `test_quiz_api.py` | 34 项：顶层带 `auto_done`/`profile_changes`，并断言 `quiz` 里不再有这两个键 |
| `probe_profile.py` | 35 项：新增「s1 两个标同时打出来」「说明写了两个标并存」 |
| `probe_quiz_result.py` | 19 项：前端改读顶层字段后结果块照常（已标记学完 / 画像 0 → 1 级） |

### 14.5 第 1 期到这里的状态

- 回路：诊断定开局 → 章节实测改写等级 → 画像页并排显示 → 讲解口径跟着变 → 计划跟着变。
- 真实 `chats.db` 四张表仍 0 行：功能全部可用但**一次都没被真实使用过**。
  画像讲法现在不生效（`style_hint` 在没测过时返回空串），要等第一次摸底。
- 下一步是第 1 期的第 2 步（"今天"页 + 排期读画像），不是第 2 期。

## 15. 0 级二义性收口（「未测」与「测了全 0」分开）

### 15.1 问题

`level=0` 一直是两种含义共用：**还没有结论**（没测过）和**结论就是零**（测了，一题没答对）。
画像页把它们画成了同一种：虚线空行 + 「还没测过」+ 灰「未测」。

空卷入学的用户十个阶段全是 0（真库现在就是：`diagnostics` 最后一条 0/20，
`profile_skills` 十行 `source='diagnostic'`、`evidence='诊断卷 0/2 题答对'`），
画像页十行齐刷刷写「还没测过」——等于把他刚交的卷子当没发生。诊断结果页早就分开了
（0 级写「还没到」，不写「未测」），只有画像页漏了。

### 15.2 判定

后端给 `tested`：**这段有没有人判过**，判据是「有画像行，或有这次诊断的结论」，与分数无关。

```python
def level_label(level, tested):
    # 0 级：测过就是「0 级」（结论），没测过才是「未测」（缺数据）
    return "0 级" if tested else "未测"   # level > 0 时走 LEVEL_LABELS
```

`overview()` 每行因此多三个字段：`tested`、`diag_tested`、`diag_label`；
`summary()` 的 `levels` 同步（`label` + `tested`），免得 `/diagnostic` 与 `/profile` 两个口径。

### 15.3 画法

| 情况 | 行 | 等级字 | 依据 |
|---|---|---|---|
| 没测过 | 虚线框、浅底（`.pf-row.empty`） | 未测 | 还没测过 |
| 测过判 0 | 实线卡 | 0 级（灰，`.pf-lv.zero`） | 诊断卷 0/2 题答对 |
| 1–3 级 | 实线卡 | 听过 / 能写 / 能讲 | 来源 · 依据 · 多久以前 |

- 0 级不拼「摸底诊断 ·」也不写多久以前：0 分不是会过期的事实，是「从零开始」这个结论。
- 等级字用灰不用蓝：蓝色看起来像「拿到了一个等级」。
- 并排（`诊断 X → 现 Y`）改用后端给的 `diag_label`：原来拼 `LEVEL_TEXT[diag_level]`，
  `diag_level=0` 时不管测没测都写「未测」。
- 排期行与「今天」卡**不**区分这两种 0：动作都是「先读正文」，多两个字只是噪音；
  要分清的是画像页，那里才有依据可看。

### 15.4 一个自己踩的坑

`overview()` 里统计「这一段答过几章」的局部变量本来就叫 `tested`（`with_quiz = tested = fully = failed = 0`）。
行级那个 `tested` 一赋值，计数就被布尔覆盖，页面写成「实测 **true**/3 章答过」「实测 **false**/3 章答过」——
比原来的「未测」更难看出是 bug，因为那句话读起来像字段没填完。

改法：行级变量叫 `judged`，`"tested"` 这个出参名保持不变。
`test_profile.py` 加一条 `quiz.tested` 必须是 int 的断言，`probe_profile.py` 加一条
「覆盖度是 N/M，不含 true/false」。

### 15.5 验证

| 层 | 结果 |
|---|---|
| `test_profile.py` | 95 项（+11）：新增 `test_blank_diagnostic` —— 空卷后十段 `label='0 级'`、`tested=True`、依据「0/2」、`measured` 仍为 0、不算跳过、不触发该复核；`test_after_diagnostic` 的 s4 从「仍是未测」改成「0 级且测过」 |
| `probe_profile.py` | 42 项（+9）：7 段 0 级都带 `.pf-lv.zero`、没有一行 `.pf-row.empty`、全页不出现「还没测过」；随后清空两张表 reload，十行变回虚线 + 「还没测过」、一个 `0 级` 都没有 |
| `probe_quiz_result.py` | 19 项：那份库 `reset()` 时连 `diagnostics` 一起清了，s3 从来没被测过，并排仍写「诊断 未测 → 现 听过」——正好是另一半 |
