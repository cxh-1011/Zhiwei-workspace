from fastapi import FastAPI, UploadFile, File, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StrictBool

import contextlib
import hashlib
import hmac
import json
import os
import time
import logging
import re
from datetime import date


# ======================
# 路径（基于本文件计算，跟你在哪个目录启动无关）
# ======================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
FRONTEND_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "frontend"))
IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024


# ======================
# AI助手角色设定
# ======================

from agent import run_agent, run_agent_stream, request_cancel, resolve_approval
from llm import ModelConfigError, chat_completion, test_connection
import course as course_lib
import quiz as quiz_lib
import profile as profile_lib
import schedule as schedule_lib
import learning_contract as learning_contract_lib
import projects as projects_lib
import checks as checks_lib
import runtimes as runtimes_lib
import envs as envs_lib
import router as router_lib
import model_store
from tools.edits import restore_edits

from config import (
    APP_PASSWORD_HASH,
    APP_SECRET_KEY,
    APP_COOKIE_SECURE
)

from paper_agent import load_paper, ensure_db_loaded, PAPER_SOURCE_PATH, get_paper_chunk_count

from database import (
    init_db, backup_db, create_chat, get_chats, delete_chat, save_message,
    get_messages, update_chat_title, get_recent_messages, save_agent_run,
    get_agent_run, get_agent_runs_for_chat, add_memory, list_memories, delete_memory,
    count_memories,
    save_learning_plan, list_learning_plans, set_learning_plan_status,
    delete_learning_plan, get_learning_plan, add_learning_tasks, list_learning_tasks,
    set_learning_task_status, delete_learning_task, replace_unfinished_learning_tasks,
    list_course_progress, set_course_progress, add_course_question, list_course_questions,
    get_plan_settings, save_plan_settings, list_plan_slots, replace_plan_slots, delete_plan,
    set_parked_chapters,
    get_learning_contract, save_learning_contract,
    set_project_check, delete_project, get_project as get_project_row,
)


logger = logging.getLogger("ai_robot")


# ======================
# 创建APP
# ======================

app = FastAPI(title="AI智能机器人")


# ======================
# 跨域
# ======================

app.add_middleware(

    CORSMiddleware,

    allow_origins=["*"],

    # 页面与 API 部署在同一来源时，登录 Cookie 会由浏览器自动携带。
    # 保留通配 CORS 兼容本地调试；跨来源请求不会使用登录 Cookie。
    allow_credentials=False,

    allow_methods=["*"],

    allow_headers=["*"],

)


# ======================
# 422 的说法
# ======================
# FastAPI 默认把 Pydantic 的错误列表原样放进 detail。前端把 detail 塞进 Error 时，
# 数组会被拼成 "[object Object],[object Object]"——学习契约表单填错一个字，
# 提示栏里就是这串东西。这里统一翻成一句中文：哪个字段、哪里不对。
# detail 保持字符串，任何客户端都不会再拿到数组。

_FIELD_LABELS = {
    "role": "角色", "background": "已有基础", "goal": "学习目标",
    "outcome": "最终成果", "deadline": "目标日期", "weekly_note": "每周特殊安排",
    "workspace_note": "工作区说明", "start_date": "开始日期",
    "weekdays": "学习日", "minutes": "每天学习分钟数",
    "name": "名称", "chapter_id": "章节", "course_id": "课程",
    "item_id": "题号", "answer": "答案", "seconds": "用时",
    "strategy": "调整方式", "note": "备注", "message": "消息",
}

_TYPE_NAMES = {
    "string": "文字", "int": "数字", "float": "数字", "bool": "是或否",
    "date": "日期（YYYY-MM-DD）", "datetime": "日期时间",
}


def _field_key(loc):
    """错误定位里最后一个有意义的名字，如 ("body","role") -> "role"。"""
    parts = [str(part) for part in (loc or ())
             if str(part) not in ("body", "query", "path", "header", "cookie")]
    if not parts:
        return ""
    last = parts[-1]
    # 列表下标（如 must.0.any）对人没有意义，往上取一层
    if last.isdigit() and len(parts) > 1:
        last = parts[-2]
    return last


def _field_label(loc):
    key = _field_key(loc)
    if not key:
        return "请求内容"
    return _FIELD_LABELS.get(key, key)


def _error_reason(err):
    kind = str(err.get("type") or "")
    ctx = err.get("ctx") or {}
    if kind == "missing":
        return "必填"
    if kind in ("string_too_short", "too_short"):
        return "至少 %s 个字" % ctx["min_length"] if "min_length" in ctx else "太短"
    if kind in ("string_too_long", "too_long"):
        return "最多 %s 个字" % ctx["max_length"] if "max_length" in ctx else "太长"
    if kind in ("greater_than_equal", "greater_than"):
        return "不能小于 %s" % ctx.get("ge", ctx.get("gt"))
    if kind in ("less_than_equal", "less_than"):
        return "不能大于 %s" % ctx.get("le", ctx.get("lt"))
    if kind == "value_error":
        # 自定义校验抛的话里通常已经说清楚了，去掉 Pydantic 加的前缀
        return str(err.get("msg") or "").replace("Value error, ", "") or "内容不符合要求"
    if kind.endswith("_parsing") or kind.endswith("_type"):
        base = kind.split("_")[0]
        return "需要填%s" % _TYPE_NAMES.get(base, "有效值")
    return str(err.get("msg") or "格式不对")


def _describe_validation(errors):
    lines = []
    for err in errors or ():
        text = "%s：%s" % (_field_label(err.get("loc")), _error_reason(err))
        if text not in lines:
            lines.append(text)
    if not lines:
        return "提交的内容格式不对"
    text = "；".join(lines[:3])
    if len(lines) > 3:
        text += "；另有 %d 处" % (len(lines) - 3)
    return text


@app.exception_handler(RequestValidationError)
async def describe_validation_error(request, exc):
    errors = list(exc.errors())
    return JSONResponse(
        status_code=422,
        content={
            "detail": _describe_validation(errors),
            # 字段原名留给前端定位，不给整份 Pydantic 原文——里面可能带异常对象
            "fields": sorted({_field_key(e.get("loc")) for e in errors} - {""}),
        },
    )


# ======================
# /api 前缀兼容
# ======================
# 前端统一请求 /api/xxx。这里加一个中间件，把开头的 /api 剥掉，
# 于是 /api/upload_paper 会自动对上下面的 @app.post("/upload_paper")。
#
# 好处：不管服务器上 nginx 有没有配 "/api 反向代理并去前缀"，
#       接口都能正常工作，部署方式随便选。

@app.middleware("http")
async def strip_api_prefix(request, call_next):

    path = request.scope.get("path", "")

    if path.startswith("/api/"):

        request.scope["path"] = path[4:]

        raw = request.scope.get("raw_path")

        if raw:

            request.scope["raw_path"] = raw[4:]

    return await call_next(request)


# Login uses a signed, short-lived, HTTP-only cookie. Every data/API route and
# the /uploads mount is protected; only the login shell and its assets are public.
SESSION_COOKIE = "ai_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
PUBLIC_PATHS = {"/", "/index.html", "/style.css", "/app.js", "/auth/status", "/auth/login",
                # 学习台是另一张页面，它的静态资源必须放行，否则未登录时连登录框都看不到；
                # 真正的数据接口（/course）仍然要登录，页面自己在 boot 里查 /auth/status。
                "/learn.html", "/learn.css", "/learn.js", "/marked.min.js"}


def password_matches(candidate: str) -> bool:
    try:
        salt_hex, expected_hex = APP_PASSWORD_HASH.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except (ValueError, AttributeError):
        return False

    actual = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt, 310_000)
    return hmac.compare_digest(actual, expected)


def create_session_token() -> str:
    expires = str(int(time.time()) + SESSION_TTL_SECONDS)
    signature = hmac.new(APP_SECRET_KEY.encode("utf-8"), expires.encode("ascii"), hashlib.sha256).hexdigest()
    return expires + "." + signature


def valid_session(token: str | None) -> bool:
    if not token:
        return False
    try:
        expires, signature = token.split(".", 1)
        if int(expires) <= int(time.time()):
            return False
    except (ValueError, TypeError):
        return False
    expected = hmac.new(APP_SECRET_KEY.encode("utf-8"), expires.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.scope.get("path", "")
    if path.startswith("/api/"):
        path = path[4:]
    if path in PUBLIC_PATHS or valid_session(request.cookies.get(SESSION_COOKIE)):
        return await call_next(request)
    return JSONResponse(status_code=401, content={"detail": "请先登录或重新登录。"})


# ======================
# 初始化数据库
# ======================

# 先备份再建表：备份的应该是「上一轮运行结束后」的数据，不是刚建出来的空壳
backup_db()

init_db()

# 登记过的项目根只存在内存里，进程重启就空了。少了这一步，重启后第一次进项目
# 会报「未登记的目录」——看起来像权限 bug，其实只是状态没恢复。
# 放在 init_db 之后：projects 表要先建出来。
try:
    projects_lib.register_existing()
except Exception:
    logger.warning("恢复项目登记失败，重新打开项目时会再登记一次", exc_info=True)


# ======================
# 文件目录
# ======================

os.makedirs(UPLOAD_DIR, exist_ok=True)

app.mount(
    "/uploads",
    StaticFiles(directory=UPLOAD_DIR),
    name="uploads"
)


# 启动时尝试恢复上次上传的论文索引（重启后不用重新上传）
ensure_db_loaded()


# ======================
# 数据模型
# ======================

class Message(BaseModel):

    text: str = Field(..., min_length=1, max_length=12000)

    chat_id: int = Field(..., gt=0)
    mode: str = "chat"
    filename: str | None = None
    # 是否允许助手写入学习档案（长期记忆 / 勾选任务）。默认关闭。
    # 用 StrictBool：只接受真正的 true/false，避免 "yes"、1 之类的值被宽松转成真。
    allow_writes: StrictBool = False
    # 是否允许助手只读访问工作区代码（list_dir / read_file / grep_code）。默认关闭。
    allow_workspace: StrictBool = False
    # 是否允许助手修改工作区代码（write_file / edit_file）。默认关闭。
    # 开启后自动带上只读工具：改代码前必须先能读代码。每次写入都会先备份。
    allow_code_edit: StrictBool = False
    # 是否允许助手在工作区内执行命令（run_command）。默认关闭，且与「允许改代码」
    # 分开：跑命令比改文件更危险。需要确认的命令会走 /chat/approve 等用户点击。
    allow_command: StrictBool = False
    # 是否允许助手操作桌面（移动鼠标、敲键盘、截图、打开浏览器）。默认关闭。
    # 这一项不放进「专家模式」一键全开：会动鼠标的能力必须是界面上单独一处、
    # 每次会话重新确认的开关，不能跟着别的开关一起被顺手打开。
    allow_desktop: StrictBool = False
    # 是否请求模型的思考过程（仅部分服务商支持，例如 Qwen3 系列）。默认关闭。
    show_thinking: StrictBool = False
    # 学习模式用：他在哪门课、哪一章。只影响系统提示词里「你现在在哪」这一段，
    # 不决定回答内容——正文由前端直接渲染，模型不重复讲。
    course_id: str = Field("", max_length=32)
    chapter_id: str = Field("", max_length=32)
    # 学习沙箱：带上这个 id，整轮对话的文件读写与命令执行都只在那个项目目录里发生。
    # 不带就是纯答疑（没有文件工具）。它不是「权限开关」，而是「这次工作在哪个根下」——
    # 权限由 backend/projects.sandbox() 决定：有项目才有写和执行的资格。
    project_id: int = Field(0, ge=0)


class PaperQuestion(BaseModel):

    question: str
    chat_id: int | None = None


class LoginRequest(BaseModel):
    password: str


class MemoryRequest(BaseModel):
    content: str
    category: str = "偏好"


class PlanRequest(BaseModel):
    goal: str


class TaskRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=180)
    details: str = Field("", max_length=1200)
    stage: str = Field("", max_length=80)


class TaskStatusRequest(BaseModel):
    status: str


class PlanAdjustmentRequest(BaseModel):
    note: str = Field("", max_length=1000)


@app.get("/auth/status")
def auth_status(request: Request):
    return {"authenticated": valid_session(request.cookies.get(SESSION_COOKIE))}


@app.post("/auth/login")
def login(data: LoginRequest, response: Response):
    if not password_matches(data.password):
        raise HTTPException(status_code=401, detail="密码不正确。")
    response.set_cookie(
        key=SESSION_COOKIE,
        value=create_session_token(),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=APP_COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return {"message": "登录成功"}


@app.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(key=SESSION_COOKIE, path="/")
    return {"message": "已退出登录"}


# ======================
# 聊天
# ======================

MEMORY_INJECT_LIMIT = 20


def _memory_context(include_plans: bool = True) -> str:
    """拼进 system prompt 的记忆片段。

    只带最近 20 条，且**不随记忆条数增长而变长**。这是刻意的：把 100 条全塞进去，
    每轮对话都要为「可能用得上」付 token，条数越多越挤占当前问题，模型反而更容易
    漏掉真正相关的那条。更早的记忆改成按问题检索（recall_memory）。

    末尾那句总数不是装饰：模型看不见「还有多少条没带进来」，就会把「不在上下文」
    当成「没记过」，一口回绝「你之前没跟我说过这个」。
    """
    memories = list_memories(MEMORY_INJECT_LIMIT)
    context = "\n".join(f"[{row[2]}] {row[1]}" for row in memories)
    total = count_memories()
    if total > len(memories):
        context += (
            "\n（以上只是最近 %d 条，共 %d 条；更早的没有放进上下文，"
            "需要时用 recall_memory 检索）" % (len(memories), total)
        )
    if include_plans:
        active_plans = [row for row in list_learning_plans(10) if row[4] == "active"][:3]
        if active_plans:
            context += "\n当前学习计划：\n" + "\n".join(f"- {row[1]}：{row[2]}" for row in active_plans)
    return context


def _chat_context(message: Message) -> dict:
    """校验请求并准备上下文。/chat 与 /chat/stream 共用，保证两条路径行为一致。"""
    if message.mode not in {"chat", "file", "paper", "tutor"}:
        raise HTTPException(status_code=400, detail="未知的对话模式。")
    selected_filename = None
    image_path = None
    project = None
    # 学习沙箱：带了 project_id，就要求它真的存在、目录还在，而且属于当前这门课。
    # 校验放在这里（返回响应之前），流式接口才能给出正常的 4xx，
    # 而不是先 200 建好流、再在流里塞一条错误。
    if message.project_id:
        if message.mode != "tutor":
            raise HTTPException(status_code=400, detail="项目沙箱只在学习模式下可用。")
        try:
            project = projects_lib.validate(message.project_id)
        except projects_lib.ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if project["course_id"] != (message.course_id or course_lib.DEFAULT_COURSE):
            raise HTTPException(status_code=400, detail="这个项目不属于当前课程。")
        # 项目属于某一章。在别的章里对着它对话，验收脚本会对错题——
        # 与其让他看到一堆莫名其妙的失败，不如直接说清楚回哪一章。
        if project["chapter_id"] and message.chapter_id and \
                project["chapter_id"] != message.chapter_id:
            raise HTTPException(
                status_code=400,
                detail="这个项目属于第 %s 章，请回到那一章再打开它。" % project["chapter_id"],
            )
    # 学习模式必须带着章节进来：没有章节的「导师」会退化成普通问答，
    # 与其让它瞎答，不如在这里直接挡掉，前端能立刻提示。
    if message.mode == "tutor":
        if not message.chapter_id:
            raise HTTPException(status_code=400, detail="学习模式需要先选择一章。")
        try:
            course_lib.load_chapter(
                message.course_id or course_lib.DEFAULT_COURSE, message.chapter_id
            )
        except course_lib.CourseError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    selected_filename = None
    image_path = None
    if message.mode == "file":
        selected_filename = os.path.basename((message.filename or "").replace("\\", "/"))
        if not selected_filename or selected_filename != (message.filename or "").replace("\\", "/"):
            raise HTTPException(status_code=400, detail="请选择有效的上传文件。")
        if not os.path.isfile(os.path.join(UPLOAD_DIR, selected_filename)):
            raise HTTPException(status_code=404, detail="指定资料不存在，请重新选择或上传。")
        extension = os.path.splitext(selected_filename)[1].lower()
        if extension in IMAGE_MIME_TYPES:
            if os.path.getsize(os.path.join(UPLOAD_DIR, selected_filename)) > MAX_IMAGE_BYTES:
                raise HTTPException(status_code=413, detail="图片不能超过 10 MB，请压缩后重新上传。")
            image_path = os.path.join(UPLOAD_DIR, selected_filename)

    history = [
        {"role": "assistant" if role == "ai" else "user", "content": content}
        for role, content in get_recent_messages(message.chat_id, 12)
        if role in {"user", "ai"}
    ]
    memory_context = _memory_context()
    # 画像只用来决定讲多深：问答与学习模式都要，文件/论文模式不掺和——
    # 那两种是「读这份材料」，不是「教他这门课」，硬套讲解口径只会让答案走样。
    profile_context = ""
    if message.mode in {"chat", "tutor"}:
        profile_context = profile_lib.style_hint(
            message.course_id or course_lib.DEFAULT_COURSE,
            # 问题文本用来定位「这题属于哪一段」，定位不到才退回当前章节。
            # 定位放在程序里做：让模型自己判断，它会按题型猜档，而不是按人猜档。
            question=message.text,
            chapter_id=(message.chapter_id or "") if message.mode == "tutor" else "",
        )

    return {
        "history": history,
        "filename": selected_filename,
        "image_path": image_path,
        "memory_context": memory_context,
        "profile_context": profile_context,
        "project": project,
    }


def _persist_chat(chat_id: int, question: str, result: dict) -> None:
    update_chat_title(chat_id, question[:15])
    save_message(chat_id, "user", question)
    save_message(chat_id, "ai", result["reply"])
    save_agent_run(chat_id, question, result)


class RouteRequest(BaseModel):
    """判断这一句话该走哪条链路。只带判断需要的三个事实，不传整段历史。

    has_file 是「已上传且可用」，不是「选了个本地文件」——后者还没上传，
    按文件问答发过去只会在后端 404。这个区分放在前端做，因为它才知道
    fileName 与 knownFiles 是否对得上。
    """

    text: str = Field("", max_length=4000)
    has_file: StrictBool = False
    paper_ready: StrictBool = False
    filename: str = Field("", max_length=200)


@app.post("/route")
def route_message(data: RouteRequest):
    """自动选功能：返回 chat / file / paper，以及缺什么材料。

    单独一个接口而不是塞进 /chat：判断要能在发送之前完成——需要材料时前端
    应该先提示上传，而不是先把这句话发进一条注定失败的链路。也不带 chat_id：
    判断与「在哪个会话里」无关，多一个必填参数只会让前端多传一次。
    """
    return router_lib.decide(
        data.text,
        has_file=bool(data.has_file),
        paper_ready=bool(data.paper_ready),
        filename=data.filename,
    )


@app.post("/chat")
def chat(message: Message):
    ctx = _chat_context(message)
    try:
        # 切根必须包住整轮运行：工具在执行时才读活动根，提前或延后切换都等于没切。
        with (projects_lib.sandbox(message.project_id) if message.project_id
              else contextlib.nullcontext()):
            result = run_agent(
                message.text, history=ctx["history"], mode=message.mode,
                filename=ctx["filename"], image_path=ctx["image_path"],
                memory_context=ctx["memory_context"],
                profile_context=ctx["profile_context"],
                allow_writes=message.allow_writes,
                allow_workspace=message.allow_workspace,
                allow_code_edit=message.allow_code_edit,
                allow_command=message.allow_command,
                allow_desktop=message.allow_desktop,
                show_thinking=message.show_thinking,
                course_id=message.course_id,
                chapter_id=message.chapter_id,
                project_id=str(message.project_id or ""),
            )
        _persist_chat(message.chat_id, message.text, result)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Agent 聊天接口失败 | chat_id=%s", message.chat_id)
        raise HTTPException(status_code=502, detail="AI 对话暂时不可用，请稍后重试。") from exc


def _sse(event: dict) -> str:
    """一条 SSE 帧。前端按 \\n\\n 切分，再取 data: 后面的 JSON。"""
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


@app.post("/chat/stream")
def chat_stream(message: Message):
    """流式聊天：边跑边推 token 和工具事件，可用 /chat/cancel/{run_id} 停止。

    请求校验放在返回响应之前，这样参数错误仍然是正常的 HTTP 4xx，而不是流里的一声报错。
    落库放在流末尾的 finally 里：前端中途断开也不会丢记录。
    """
    ctx = _chat_context(message)

    def event_stream():
        result = None
        try:
            # 切根放在流里面，不是包住 return StreamingResponse：
            # 后者在响应对象构造完就退出了 with，真正迭代时活动根已经还原——
            # 页面看起来正常，但工具全都作用在仓库根上，这是最坏的一种失败。
            with (projects_lib.sandbox(message.project_id) if message.project_id
                  else contextlib.nullcontext()):
                for event in run_agent_stream(
                    message.text, history=ctx["history"], mode=message.mode,
                    filename=ctx["filename"], image_path=ctx["image_path"],
                    memory_context=ctx["memory_context"],
                    profile_context=ctx["profile_context"],
                    allow_writes=message.allow_writes,
                    allow_workspace=message.allow_workspace,
                    allow_code_edit=message.allow_code_edit,
                    allow_command=message.allow_command,
                    allow_desktop=message.allow_desktop,
                    show_thinking=message.show_thinking,
                    course_id=message.course_id,
                    chapter_id=message.chapter_id,
                    project_id=str(message.project_id or ""),
                ):
                    if event.get("type") == "done":
                        result = event
                    yield _sse(event)
        except Exception:
            logger.exception("流式对话中断 | chat_id=%s", message.chat_id)
            yield _sse({"type": "error", "message": "流式对话中断，请重试。"})
            return
        finally:
            if result is not None:
                try:
                    _persist_chat(message.chat_id, message.text, result)
                except Exception:
                    logger.exception("保存流式对话记录失败 | chat_id=%s", message.chat_id)

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={
        # 关掉 Nginx 等反向代理的缓冲，否则 token 会被攒成一坨再下发
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
    })


@app.post("/chat/cancel/{run_id}")
def cancel_chat(run_id: str):
    request_cancel(run_id)
    return {"cancelled": True, "run_id": run_id}


class ApprovalPayload(BaseModel):
    approval_id: str = Field(..., min_length=4, max_length=64)
    allow: StrictBool = False


@app.post("/chat/approve/{run_id}")
def approve_command(run_id: str, payload: ApprovalPayload):
    """批准或拒绝一条等待确认的命令。

    审批按「运行号 + 审批号」双键匹配：拿别的运行的审批号点不动；超时后条目
    已从注册表移除，这里如实返回 404，而不是悄悄放行。
    """
    if not resolve_approval(run_id, payload.approval_id, bool(payload.allow)):
        raise HTTPException(status_code=404, detail="这条确认已失效（可能已超时或已被处理）")
    return {"ok": True, "allow": bool(payload.allow), "approval_id": payload.approval_id}


# ======================
# 模型与 API Key
# ======================

class ProviderPayload(BaseModel):
    provider: str = "custom"
    name: str = Field(..., min_length=1, max_length=40)
    base_url: str = Field(..., min_length=1, max_length=300)
    api_key: str = Field("", max_length=400)
    model: str = Field(..., min_length=1, max_length=120)
    vision_model: str = Field("", max_length=120)


class ProviderTestPayload(BaseModel):
    provider_id: int | None = None
    base_url: str = Field("", max_length=300)
    api_key: str = Field("", max_length=400)
    model: str = Field("", max_length=120)


def _clean_provider(data: ProviderPayload) -> dict:
    preset_id = data.provider if data.provider in model_store.PRESETS else "custom"
    preset = model_store.PRESETS[preset_id]
    base_url = (data.base_url or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="接口地址必须以 http:// 或 https:// 开头。")
    return {
        "provider": preset_id,
        "name": (data.name or "").strip() or preset["name"],
        "base_url": base_url,
        "api_key": (data.api_key or "").strip(),
        "model": (data.model or "").strip(),
        "vision_model": (data.vision_model or "").strip(),
    }


@app.get("/models")
def list_models():
    return {
        "providers": model_store.list_providers(),
        "active": model_store.public_active(),
        "presets": model_store.presets(),
    }


@app.post("/models")
def create_model_provider(data: ProviderPayload):
    payload = _clean_provider(data)
    if not payload["api_key"]:
        raise HTTPException(status_code=400, detail="请填写 API Key。")
    row = model_store.create_provider(payload)
    logger.info("新增模型服务商 | id=%s | %s | %s", row["id"], row["name"], row["model"])
    return {"provider": model_store.public_provider(row), "active": model_store.public_active()}


@app.patch("/models/{provider_id}")
def update_model_provider(provider_id: int, data: ProviderPayload):
    payload = _clean_provider(data)
    row = model_store.update_provider(provider_id, payload)
    if row is None:
        raise HTTPException(status_code=404, detail="这个服务商不存在或已被删除。")
    logger.info("更新模型服务商 | id=%s | %s | %s", provider_id, row["name"], row["model"])
    return {"provider": model_store.public_provider(row), "active": model_store.public_active()}


@app.delete("/models/{provider_id}")
def delete_model_provider(provider_id: int):
    if not model_store.delete_provider(provider_id):
        raise HTTPException(status_code=404, detail="这个服务商不存在或已被删除。")
    return {"deleted": True, "active": model_store.public_active()}


@app.post("/models/{provider_id}/activate")
def activate_model_provider(provider_id: int):
    if not model_store.activate_provider(provider_id):
        raise HTTPException(status_code=404, detail="这个服务商不存在或已被删除。")
    active = model_store.public_active()
    logger.info("切换模型服务商 | id=%s | %s", provider_id, (active or {}).get("model"))
    return {"active": active}


@app.post("/models/test")
def test_model_provider(data: ProviderTestPayload):
    """测试连接。允许测还没保存的草稿；Key 留空时用已保存的那条。"""
    api_key = (data.api_key or "").strip()
    base_url = (data.base_url or "").strip()
    model = (data.model or "").strip()
    if data.provider_id:
        stored = model_store.get_provider(data.provider_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="这个服务商不存在或已被删除。")
        api_key = api_key or stored["api_key"]
        base_url = base_url or stored["base_url"]
        model = model or stored["model"]

    try:
        return test_connection(base_url, api_key, model)
    except ModelConfigError as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:
        # 只回传一条精简的原因，避免把整段堆栈或请求细节丢给页面
        logger.warning("模型连接测试失败 | %s | %s", model or "-", type(exc).__name__)
        return {"ok": False, "message": f"连接失败：{str(exc)[:180]}"}


# ======================
# 创建聊天
# ======================

@app.post("/create_chat")
def new_chat(title: str = "新聊天"):

    chat_id = create_chat(title)

    return {

        "message": "创建成功",

        "id": chat_id

    }


# ======================
# 获取聊天列表
# ======================

@app.get("/chats")
def chats():

    return {

        "data": get_chats()

    }


# ======================
# 删除聊天
# ======================

@app.delete("/delete_chat/{id}")
def remove_chat(id: int):

    delete_chat(id)

    return {

        "message": "删除成功"

    }


# ======================
# 获取历史消息
# ======================

@app.get("/messages/{chat_id}")
def messages(chat_id: int):

    return {

        "data": get_messages(chat_id)

    }


# ======================
# 文件上传
# ======================

@app.post("/upload")
async def upload_file(file: UploadFile = File(...)):

    filename = os.path.basename((file.filename or "upload.bin").replace("\\", "/"))

    extension = os.path.splitext(filename)[1].lower()
    if extension not in {".txt", ".pdf", ".docx", *IMAGE_MIME_TYPES}:
        raise HTTPException(status_code=415, detail="支持 TXT、PDF、DOCX、JPG、PNG 和 WEBP 文件。")

    content = await file.read(20 * 1024 * 1024 + 1)
    if not content:
        raise HTTPException(status_code=400, detail="文件内容为空。")
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="文件不能超过 20 MB。")
    if extension in IMAGE_MIME_TYPES and len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="图片不能超过 10 MB。")

    path, duplicate = _store_uploaded_content(filename, content)

    return {

        "filename": os.path.basename(path),

        "duplicate": duplicate,

        "message": "检测到相同文件，已复用已有文件" if duplicate else "上传成功"

    }


# ======================
# 上传论文
# ======================

@app.post("/upload_paper")
async def upload_paper(file: UploadFile = File(...)):

    filename = os.path.basename((file.filename or "paper.pdf").replace("\\", "/"))

    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=415, detail="论文助手仅支持 PDF 文件。")

    content = await file.read(50 * 1024 * 1024 + 1)
    if not content:
        raise HTTPException(status_code=400, detail="PDF 文件内容为空。")
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="论文不能超过 50 MB。")

    digest = hashlib.sha256(content).hexdigest()

    # If this exact PDF is already the active index, reuse both the uploaded
    # file and its vectors instead of paying for embeddings again.
    if ensure_db_loaded() and _active_paper_matches(digest):
        with open(PAPER_SOURCE_PATH, "r", encoding="utf-8") as source_file:
            indexed_name = os.path.basename(json.load(source_file).get("name", filename))
        return {
            "message": "检测到相同论文，已复用已上传文件和解析索引",
            "filename": indexed_name,
            "chunks": get_paper_chunk_count(),
            "duplicate": True,
            "reused_index": True,
        }

    path, duplicate = _store_uploaded_content(filename, content)

    try:
        count = load_paper(path)
    except RuntimeError as exc:
        # load_paper 的 RuntimeError 都是能给用户看的说明（缺少 Embedding Key、扫描版 PDF 等）
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {

        "message": "检测到相同文件，已复用文件并重新建立论文索引" if duplicate else "论文解析完成",

        "filename": os.path.basename(path),

        "chunks": count,

        "duplicate": duplicate,

        "reused_index": False

    }


# ======================
# 论文问答
# ======================

@app.post("/paper_chat")
def paper_chat(data: PaperQuestion):
    return _run_legacy_agent(data.question, data.chat_id, mode="paper")


@app.get("/paper_status")
def paper_status():
    return {"ready": ensure_db_loaded()}


# ======================
# 文件列表
# ======================

@app.get("/files")
def files():

    return {

        "files": sorted(
            name for name in os.listdir(UPLOAD_DIR)
            if os.path.splitext(name)[1].lower() in {".txt", ".pdf", ".docx", *IMAGE_MIME_TYPES}
        )

    }


# ======================
# 文件读取
# ======================

def read_file(path):

    if not os.path.isfile(path):
        raise FileNotFoundError("没有找到这个文件，请检查文件名或先上传文件。")

    text = ""

    extension = os.path.splitext(path)[1].lower()

    if extension == ".txt":

        with open(

            path,

            "r",

            encoding="utf-8",

            errors="ignore"

        ) as f:

            text = f.read()

    elif extension == ".pdf":

        from pypdf import PdfReader

        reader = PdfReader(path)

        for page in reader.pages:

            result = page.extract_text()

            if result:

                text += result

    elif extension == ".docx":

        from docx import Document

        doc = Document(path)

        for p in doc.paragraphs:

            text += p.text

    else:
        raise ValueError("目前只支持读取 TXT、PDF 和 DOCX 文件。")

    if not text.strip():
        raise ValueError("没有从文件中读取到可用文字。扫描版 PDF 请先进行 OCR。")

    return text


# ======================
# 文件问答
# ======================

@app.post("/chat_file")
def chat_file(filename: str, question: str, chat_id: int | None = None):
    safe_name = os.path.basename(filename.replace("\\", "/"))
    if safe_name != filename.replace("\\", "/"):
        raise HTTPException(status_code=400, detail="文件名无效。")
    if not os.path.isfile(os.path.join(UPLOAD_DIR, safe_name)):
        raise HTTPException(status_code=404, detail="没有找到这份资料。")
    return _run_legacy_agent(question, chat_id, mode="file", filename=safe_name)


def _unique_upload_path(filename: str) -> str:
    stem, ext = os.path.splitext(filename)
    candidate = os.path.join(UPLOAD_DIR, filename)
    number = 2
    while os.path.exists(candidate):
        candidate = os.path.join(UPLOAD_DIR, f"{stem} ({number}){ext}")
        number += 1
    return candidate


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as uploaded_file:
        for block in iter(lambda: uploaded_file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _find_existing_upload(content: bytes, extension: str) -> str | None:
    """Find byte-identical uploads while keeping existing filenames stable."""
    expected_size = len(content)
    expected_digest = hashlib.sha256(content).hexdigest()
    for name in sorted(os.listdir(UPLOAD_DIR)):
        path = os.path.join(UPLOAD_DIR, name)
        if os.path.splitext(name)[1].lower() != extension.lower() or not os.path.isfile(path):
            continue
        try:
            if os.path.getsize(path) == expected_size and _file_sha256(path) == expected_digest:
                return path
        except OSError:
            continue
    return None


def _store_uploaded_content(filename: str, content: bytes) -> tuple[str, bool]:
    existing = _find_existing_upload(content, os.path.splitext(filename)[1])
    if existing:
        return existing, True
    path = _unique_upload_path(filename)
    with open(path, "wb") as uploaded_file:
        uploaded_file.write(content)
    return path, False


def _active_paper_matches(digest: str) -> bool:
    try:
        with open(PAPER_SOURCE_PATH, "r", encoding="utf-8") as source_file:
            source_name = os.path.basename(json.load(source_file).get("name", ""))
        source_path = os.path.join(UPLOAD_DIR, source_name)
        return bool(source_name and os.path.isfile(source_path) and _file_sha256(source_path) == digest)
    except (OSError, ValueError, TypeError):
        return False


def _run_legacy_agent(question: str, chat_id: int | None, mode: str, filename: str | None = None):
    try:
        history = []
        result = run_agent(question, history=history, mode=mode, filename=filename,
                           memory_context=_memory_context())
        if chat_id is not None:
            update_chat_title(chat_id, question[:15])
            save_message(chat_id, "user", question)
            save_message(chat_id, "ai", result["reply"])
            save_agent_run(chat_id, question, result)
        return result
    except Exception as exc:
        logger.exception("兼容问答接口失败")
        raise HTTPException(status_code=502, detail="AI 对话暂时不可用，请稍后重试。") from exc


@app.get("/agent_runs/{run_id}")
def agent_run(run_id: str):
    result = get_agent_run(run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="没有找到这次 Agent 运行记录。")
    return result


@app.get("/agent_runs")
def agent_runs(chat_id: int):
    return {"items": get_agent_runs_for_chat(chat_id)}


# ======================
# 代码改动的撤销
# ======================

@app.post("/code/undo/{run_id}")
def undo_code_edits(run_id: str):
    """把某次运行里的文件改动整体还原。

    依据 agent_steps 里记录的备份路径**逆序**还原（同一文件改两次时，先还后一次再还前一次，
    结果才是运行前的样子）；新建的文件直接删除。
    如果某个文件在这次改动之后又被改过，跳过并在 skipped 里说明，绝不覆盖用户后来的编辑。
    """
    record = get_agent_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="没有找到这次运行记录。")
    try:
        result = restore_edits(record["steps"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    logger.info(
        "撤销代码改动 | run_id=%s | 还原 %d | 删除 %d | 跳过 %d",
        run_id, len(result["restored"]), len(result["removed"]), len(result["skipped"]),
    )
    if not result["changed"] and not result["skipped"]:
        return {**result, "message": "这次运行没有需要撤销的文件改动。"}
    return result


@app.get("/memories")
def memories():
    """记忆列表。顺带告诉前端「每轮只带最近几条」，界面上就能把机制说清楚，
    省得用户以为存进来 100 条就全都会被记住。"""
    items = [
        {"id": row[0], "content": row[1], "category": row[2], "created_at": row[3],
         "source": row[4] if len(row) > 4 else "user"}
        for row in list_memories(100)
    ]
    return {"items": items, "total": len(items), "inject_limit": MEMORY_INJECT_LIMIT, "cap": 100}


@app.post("/memories")
def create_memory(data: MemoryRequest):
    content = data.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="记忆内容不能为空。")
    memory_id = add_memory(content, data.category.strip() or "偏好")
    return {"id": memory_id, "message": "已保存到长期记忆。"}


@app.delete("/memories/{memory_id}")
def remove_memory(memory_id: int):
    if not delete_memory(memory_id):
        raise HTTPException(status_code=404, detail="没有找到这条记忆。")
    return {"message": "记忆已删除。"}


@app.get("/learning_plans")
def learning_plans():
    items = []
    for row in list_learning_plans(50):
        tasks = _serialize_plan_tasks(row[0])
        completed = sum(task["status"] == "done" for task in tasks)
        items.append({
            "id": row[0], "title": row[1], "goal": row[2], "content": row[3],
            "status": row[4], "created_at": row[5], "tasks": tasks,
            "completed_tasks": completed, "total_tasks": len(tasks),
        })
    return {"items": items}


def _serialize_plan_tasks(plan_id: int):
    return [
        {"id": row[0], "title": row[1], "details": row[2], "stage": row[3], "status": row[4],
         "sort_order": row[5], "created_at": row[6], "completed_at": row[7]}
        for row in list_learning_tasks(plan_id)
    ]


def _extract_task_payload(text: str):
    """Read the model's JSON while keeping a useful fallback when it deviates."""
    raw = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
    candidates = [fenced.group(1).strip()] if fenced else []
    candidates.append(raw)
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        tasks = payload.get("tasks")
        if not isinstance(tasks, list):
            continue
        normalized = []
        for task in tasks[:21]:
            if not isinstance(task, dict):
                continue
            title = str(task.get("title", "")).strip()
            if title:
                normalized.append({
                    "title": title,
                    "details": str(task.get("details", "")).strip(),
                    "stage": str(task.get("stage", "")).strip(),
                })
        if normalized:
            overview = str(payload.get("overview", "")).strip()[:4000]
            title = str(payload.get("title", "")).strip()[:160]
            return title, overview, normalized
    return "", raw[:4000], []


def _generate_plan_payload(goal: str, context: str, completed_tasks=None, note: str = ""):
    completed_tasks = completed_tasks or []
    progress = "\n".join(
        f"- [{task['status']}] {task['stage']} {task['title']}" for task in completed_tasks
    ) or "暂无任务进度。"
    prompt = [
        {"role": "system", "content": "你是一位适合研究生新手的学习规划助手。请按用户目标生成现实、循序渐进、可检查的待办。只返回 JSON，不要 Markdown 或代码块。JSON 格式：{\"title\":\"计划标题\",\"overview\":\"简短说明\",\"tasks\":[{\"stage\":\"第 1 天\",\"title\":\"具体动作\",\"details\":\"完成标准或操作说明\"}]}。任务数量为 5 到 12 条，每条都必须可勾选完成。不要假设用户已掌握高级知识。"},
        {"role": "user", "content": f"学习目标：{goal}\n个人背景与记忆：\n{context or '暂未提供'}\n已有进度：\n{progress}\n调整说明：{note or '无'}"},
    ]
    response, _ = chat_completion(prompt, tools=None, timeout=35)
    content = getattr(response, "content", None) or ""
    title, overview, tasks = _extract_task_payload(content)
    if not tasks:
        tasks = [{"stage": "开始", "title": goal[:180], "details": "完成后在学习档案中勾选，并补充下一步学习目标。"}]
    return title, overview or "已为你创建可勾选的学习待办。", tasks


@app.post("/learning_plans/generate")
def generate_learning_plan(data: PlanRequest):
    goal = data.goal.strip()[:1000]
    if not goal:
        raise HTTPException(status_code=400, detail="请先写下学习目标。")
    context = "\n".join(f"[{row[2]}] {row[1]}" for row in list_memories(20))
    try:
        generated_title, content, tasks = _generate_plan_payload(goal, context)
    except ModelConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("生成学习计划失败")
        raise HTTPException(status_code=502, detail="学习计划暂时无法生成，请稍后重试。") from exc
    title = generated_title or "一周学习计划：" + goal[:60]
    plan_id = save_learning_plan(title, goal, content)
    created_tasks = add_learning_tasks(plan_id, tasks)
    return {"id": plan_id, "title": title, "goal": goal, "content": content, "status": "active", "tasks": created_tasks}


@app.post("/learning_plans/{plan_id}/tasks")
def create_learning_task(plan_id: int, data: TaskRequest):
    if not get_learning_plan(plan_id):
        raise HTTPException(status_code=404, detail="学习计划不存在。")
    tasks = add_learning_tasks(plan_id, [{"title": data.title, "details": data.details, "stage": data.stage}])
    if not tasks:
        raise HTTPException(status_code=400, detail="任务标题不能为空。")
    return tasks[0]


@app.patch("/learning_plans/{plan_id}/tasks/{task_id}")
def update_learning_task(plan_id: int, task_id: int, data: TaskStatusRequest):
    if not set_learning_task_status(plan_id, task_id, data.status):
        raise HTTPException(status_code=404, detail="任务不存在或状态不正确。")
    return {"message": "任务状态已更新。"}


@app.delete("/learning_plans/{plan_id}/tasks/{task_id}")
def remove_learning_task(plan_id: int, task_id: int):
    if not delete_learning_task(plan_id, task_id):
        raise HTTPException(status_code=404, detail="任务不存在。")
    return {"message": "任务已删除。"}


@app.post("/learning_plans/{plan_id}/adjust")
def adjust_learning_plan(plan_id: int, data: PlanAdjustmentRequest):
    plan = get_learning_plan(plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="学习计划不存在。")
    task_items = _serialize_plan_tasks(plan_id)
    context = "\n".join(f"[{row[2]}] {row[1]}" for row in list_memories(20))
    try:
        _, overview, tasks = _generate_plan_payload(plan[2], context, task_items, data.note.strip())
    except Exception as exc:
        logger.exception("调整学习计划失败")
        raise HTTPException(status_code=502, detail="暂时无法调整计划，请稍后重试。") from exc
    created = replace_unfinished_learning_tasks(plan_id, tasks)
    return {"message": "已保留完成任务，并替换未完成任务。", "overview": overview, "tasks": created}


@app.patch("/learning_plans/{plan_id}")
def update_learning_plan(plan_id: int, status: str):
    if not set_learning_plan_status(plan_id, status):
        raise HTTPException(status_code=404, detail="计划不存在或状态不正确。")
    return {"message": "学习计划状态已更新。"}


@app.delete("/learning_plans/{plan_id}")
def remove_learning_plan(plan_id: int):
    if not delete_learning_plan(plan_id):
        raise HTTPException(status_code=404, detail="没有找到这份学习计划。")
    return {"message": "学习计划已删除。"}


# ======================
# 前端页面（必须放在最后）
# ======================
# 把 frontend 目录挂在根路径上，这样：
#   /            -> index.html
#   /app.js      -> 前端脚本
#   /debug.html  -> 接口自检页
# 一个服务（8000 端口）就把网页和后端接口全包了，不需要另起前端服务。

# ======================
# 课程学习台
# ======================
# 课程正文是文件，进度是数据库。这几个接口只做搬运，不生成内容——
# 内容由 scripts/build_curriculum.py 离线生成、人工校对，运行时不再让模型现编，
# 否则同一门课每次打开目录都不一样。

class CourseProgressRequest(BaseModel):
    chapter_id: str = Field(..., min_length=2, max_length=32)
    status: str | None = None
    mastery: int | None = None
    notes: str | None = Field(None, max_length=4000)


@app.get("/course")
def get_course(course_id: str = course_lib.DEFAULT_COURSE):
    try:
        return course_lib.decorate(course_lib.load_course(course_id), course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/course/chapter/{chapter_id}")
def get_course_chapter(chapter_id: str, course_id: str = course_lib.DEFAULT_COURSE):
    try:
        payload = course_lib.load_chapter(course_id, chapter_id)
        # 用 decorate 过的章节：blocked_by 要靠 skipped 标记判断前置是不是被诊断跳过了。
        # 直接 load_course 拿到的章节没有这个标记，会退化成「只认手点的学完」，
        # 表现就是刚做完摸底、点开第 20 章还被提示先去补第 3 章。
        chapters = course_lib.decorate(course_lib.load_course(course_id), course_id)["chapters"]
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 他可能直接点开了第 20 章，这里把「还差哪些前置」一起给他，前端画黄条
    payload["blocked_by"] = course_lib.blocked_by(chapters, payload["chapter"])
    # load_chapter 给的是原文章节，没经过 decorate；等级那对数在 decorate 过的
    # 同名章节上，拷过来，正文顶上那句「这段你几级」才说得出口。
    for row in chapters:
        if row.get("id") == payload["chapter"].get("id"):
            payload["chapter"]["stage_level"] = row.get("stage_level", 0)
            payload["chapter"]["stage_diag_level"] = row.get("stage_diag_level", 0)
            break
    return payload


@app.patch("/course/progress")
def update_course_progress(
    data: CourseProgressRequest, course_id: str = course_lib.DEFAULT_COURSE
):
    if data.status is not None and data.status not in {"todo", "learning", "done"}:
        raise HTTPException(status_code=400, detail="status 只能是 todo / learning / done")
    if data.mastery is not None and not 0 <= data.mastery <= 3:
        raise HTTPException(status_code=400, detail="mastery 只能是 0 到 3")
    try:
        course_lib.load_course(course_id)  # 先确认课程存在，别往库里写脏 id
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    mastery = data.mastery
    if data.status == "done":
        # 手点「学完」不能自称掌握度：没有答题记录最多给 1，三题全过才给 2。
        # 这一条不改就等于留了个后门——点三次就能把 33 章刷成 mastery=2，
        # 判分做得再准也没有输入。
        try:
            cap = quiz_lib.manual_done_mastery(data.chapter_id, course_id)
        except quiz_lib.QuizError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mastery = cap if mastery is None else min(mastery, cap)

    progress = set_course_progress(
        course_id, data.chapter_id,
        status=data.status, mastery=mastery, notes=data.notes,
    )
    decorated = course_lib.decorate(course_lib.load_course(course_id), course_id)
    return {"progress": progress, "summary": decorated["progress"], "next": decorated["next"]}


class QuizSubmitRequest(BaseModel):
    item_id: str = Field(..., min_length=2, max_length=64)
    answer: str = Field("", max_length=4000)
    seconds: int = Field(0, ge=0, le=3600)


@app.post("/quiz/{chapter_id}/submit")
def submit_quiz_answer(
    chapter_id: str, data: QuizSubmitRequest, course_id: str = course_lib.DEFAULT_COURSE
):
    """答一道题：判分 → 落库 → 回写成绩与掌握度，一次做完。

    三件事绑在一个接口里，是为了让前端不可能「只提交不记录」。
    explain 只在这里返回，GET 章节时不下发——发了就等于把答案公开。
    """
    try:
        quiz_data = quiz_lib.load_quiz(chapter_id, course_id)
    except quiz_lib.QuizError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    item = next((row for row in quiz_data["items"] if row.get("id") == data.item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="这一章没有这道题：%s" % data.item_id)

    # 本地判分已经确定时不会走模型；只有「说到一部分但不够」才兜一次
    result = quiz_lib.grade_with_model(item, data.answer)
    result, state = quiz_lib.record(
        chapter_id, item, data.answer,
        seconds=data.seconds, course_id=course_id, result=result,
    )
    # 两个副作用提到顶层：`quiz` 是「这一章的逐题状态」，这两个是「这次提交干了什么」。
    # pop 掉而不是复制一份——同一件事留两份，迟早有一份忘记改。
    state = dict(state)
    auto_done = bool(state.pop("auto_done", False))
    profile_changes = state.pop("profile", []) or []
    return {
        "item_id": item.get("id"),
        "score": result["score"],
        "passed": result["passed"],
        "detail": result["detail"],
        "grader": result["grader"],
        "explain": item.get("explain") or "",
        "quiz": state,
        "mastery": state.get("mastery"),
        "auto_done": auto_done,
        "profile_changes": profile_changes,
    }


# ---------- 摸底诊断 ----------
# 路径刻意不放在 /quiz/ 下面：/quiz/diagnostic/submit 和 /quiz/{chapter_id}/submit
# 段数完全一样，谁先注册谁赢。写成 /diagnostic 就没有这个歧义——
# 靠注册顺序躲冲突，下次有人挪一行代码就会静默走错分支。


@app.get("/diagnostic")
def get_diagnostic(course_id: str = course_lib.DEFAULT_COURSE):
    """摸底卷。题目盲测：不带 stage，id 也换成 d1/d2…，否则一看就知道考哪段。"""
    try:
        diagnostic = quiz_lib.load_diagnostic(course_id)
    except quiz_lib.QuizError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "title": diagnostic.get("title") or "摸底诊断",
        "description": diagnostic.get("description") or "",
        "minutes": int(diagnostic.get("minutes") or 0),
        "total": len(diagnostic.get("items") or []),
        "items": quiz_lib.public_diagnostic(diagnostic),
        **profile_lib.summary(course_id),
    }


@app.get("/profile")
def get_profile(course_id: str = course_lib.DEFAULT_COURSE):
    """能力画像：10 个阶段各自的等级、依据、时间，以及章节实测的反面证据。

    单独一个接口而不是塞进 /course：目录每刷一次都会拉 /course，而画像要读
    题库文件、统计作答、算过期天数，属于「点开画像才该付的钱」。
    """
    try:
        return profile_lib.overview(course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class DiagnosticSubmitRequest(BaseModel):
    # 键是 d1/d2…，值是作答。整体一次交，不逐题提交——
    # 诊断要的是「这一刻的水平」，边答边看结果会影响后面的题。
    answers: dict[str, str] = Field(default_factory=dict)


@app.post("/diagnostic/submit")
def submit_diagnostic(
    data: DiagnosticSubmitRequest, course_id: str = course_lib.DEFAULT_COURSE
):
    """交卷：算分 → 存诊断 → 覆盖画像 → 回结果与逐题解析。

    刻意不写 course_progress：诊断判 level 2 是「这段可以跳过」，
    写成「这些章学完了」会让进度条瞬间跳到 60%，而正文一章没读。
    """
    try:
        diagnostic = quiz_lib.load_diagnostic(course_id)
    except quiz_lib.QuizError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # 前端只认识 dN，这里映射回真 id（按题目顺序，确定映射，不需要会话）
    mapped = quiz_lib.diagnostic_answers(diagnostic, data.answers)
    scored = quiz_lib.score_diagnostic(diagnostic, mapped)
    result = profile_lib.apply(diagnostic, scored, mapped, course_id)
    return {
        **result,
        "review": quiz_lib.diagnostic_review(diagnostic, mapped),
    }


# ---------- 学习排期 ----------
# 排期是「接下来每天学什么」的完整方案，不是流水账：整份重建、整份替换。
# 这里只做搬运和组装，算术全在 schedule.py——日期和分钟必须能被测试逐条验，
# 放进接口里就没人测得动了。


class PlanBuildRequest(BaseModel):
    start_date: str | None = Field(None, max_length=10)
    # "1,2,3,4,5" 或 "1 2 3"，1=周一。前端用勾选框拼这个串。
    weekdays: str | None = Field(None, max_length=32)
    minutes: int | None = Field(None, ge=10, le=480)
    include_skipped: bool = False
    # 模型只给「先动哪几章」的顺序，不给日期、不给分钟。默认关：
    # 没配模型时点一下要等超时，比不给这个按钮更糟。
    use_model: bool = False
    note: str = Field("", max_length=2000)


class LearningContractRequest(BaseModel):
    role: str = Field(..., min_length=2, max_length=120)
    background: str = Field(..., min_length=2, max_length=1000)
    goal: str = Field(..., min_length=4, max_length=1000)
    outcome: str = Field(..., min_length=4, max_length=1000)
    deadline: str = Field("", max_length=10)
    weekly_note: str = Field("", max_length=500)
    workspace_note: str = Field("", max_length=500)
    # 首次建立契约时顺手生成可执行周计划；后端仍是唯一的日期与依赖计算者。
    start_date: str | None = Field(None, max_length=10)
    weekdays: str | None = Field(None, max_length=32)
    minutes: int | None = Field(None, ge=10, le=480)


class ProjectCreateRequest(BaseModel):
    # 名字是给人看的，只限长度；目录名由后端从它转出来（中文转不出就用章节号兜底）。
    name: str = Field(..., min_length=1, max_length=40)
    chapter_id: str = Field("", max_length=32)
    course_id: str = Field(course_lib.DEFAULT_COURSE, max_length=32)


class PlanRescheduleRequest(BaseModel):
    strategy: str = Field("shift", max_length=16)


@app.get("/learning-contract")
def get_learning_contract_view(course_id: str = course_lib.DEFAULT_COURSE):
    try:
        course = course_lib.decorate(course_lib.load_course(course_id), course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _contract_payload(course, course_id)


@app.put("/learning-contract")
def update_learning_contract(data: LearningContractRequest,
                             course_id: str = course_lib.DEFAULT_COURSE):
    """保存学习契约，并在用户给出时间投入时生成第一版可执行周计划。"""
    deadline = (data.deadline or "").strip()
    if deadline:
        try:
            if date.fromisoformat(deadline) < date.today():
                raise ValueError("past")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="目标日期应是今天或之后的 YYYY-MM-DD") from exc
    try:
        course = course_lib.decorate(course_lib.load_course(course_id), course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    save_learning_contract(
        course_id, data.role.strip(), data.background.strip(), data.goal.strip(),
        data.outcome.strip(), deadline, data.weekly_note.strip(), data.workspace_note.strip(),
    )

    # 只有用户实际填写了时间设置才排期。修改职业目标不该悄悄改掉他已经安排好的日子。
    plan = None
    if data.start_date is not None or data.weekdays is not None or data.minutes is not None:
        existing = get_plan_settings(course_id) or {}
        settings = {
            "start_date": data.start_date or existing.get("start_date"),
            "weekdays": data.weekdays or existing.get("weekdays"),
            "minutes": data.minutes if data.minutes is not None else existing.get("minutes"),
            "include_skipped": bool(existing.get("include_skipped")),
            "catch_up": existing.get("catch_up") or "shift",
        }
        try:
            built = schedule_lib.build(course, settings)
        except schedule_lib.PlanError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        normalized = built["settings"]
        save_plan_settings(
            course_id, normalized["start_date"],
            ",".join(str(day) for day in normalized["weekdays"]), normalized["minutes"],
            normalized["include_skipped"], normalized["catch_up"],
            schedule_lib.signature(course, normalized["include_skipped"]),
        )
        set_parked_chapters(course_id, [])
        slots = replace_plan_slots(course_id, built["slots"])
        plan = _plan_payload(course, get_plan_settings(course_id), slots, course_id)

    payload = _contract_payload(course, course_id)
    payload["plan"] = plan
    return payload


def _stage_levels(course_id):
    """每段两个等级（现值 / 诊断值）。口径在 `profile.stage_levels`。

    不在这里自己算：`course.decorate` 也要往章节和「下一步」上贴同一对数，
    「今天该学什么」和排期表各算一套，迟早会出现同一段两个等级。
    等级只贴展示，不参与分钟与天数——要排哪些章走 `course.skip_stages`。
    """
    return profile_lib.stage_levels(course_id)


def _contract_payload(course, course_id):
    """学习契约和里程碑的唯一组装点，目录页和独立页不各算一份。"""
    try:
        projects = projects_lib.list_for(course_id)
    except Exception:
        logger.warning("读取学习契约的项目映射失败", exc_info=True)
        projects = []
    return learning_contract_lib.overview(
        course, get_learning_contract(course_id), projects,
    )


def _plan_payload(course, settings_row, slots, course_id=course_lib.DEFAULT_COURSE):
    """把课程、设置、槽位拼成前端要的形状。槽位里带上章节信息，
    前端不必再拿着一堆 id 去课程树里翻。"""
    today = date.today()
    chapters = course.get("chapters") or []
    chapter_map = {c["id"]: c for c in chapters}
    progress = {c["id"]: {"status": c.get("status")} for c in chapters}
    settings = schedule_lib.normalize_settings(settings_row, today)
    # 等级只贴在槽位上给前端讲「这段你已经到几级」，不算进分钟、不影响排几天。
    levels, diag_levels = _stage_levels(course_id)

    items, groups = [], {}
    for slot in slots:
        chapter = chapter_map.get(slot["chapter_id"])
        # 课程改版后章可能没了。跳过而不是画一个点不开的空槽——
        # 那种槽用户点进去只会看到 404。
        if not chapter:
            continue
        day = schedule_lib.parse_day(slot["day"])
        if not day:
            continue
        done = chapter.get("status") == "done"
        stage = str(chapter.get("stage") or "")
        item = {
            "id": slot.get("id"),
            "day": slot["day"],
            "weekday": schedule_lib.weekday_label(day),
            "seq": slot.get("seq") or 0,
            "chapter_id": chapter["id"],
            "no": chapter.get("no"),
            "title": chapter.get("title") or "",
            "stage": stage,
            "stage_title": chapter.get("stage_title") or "",
            # 现值与诊断值分开报，前端才能说「诊断 2 级 → 现 1 级」。
            # 0 表示没测过，不是「0 级」。
            "stage_level": levels.get(stage, 0),
            "stage_diag_level": diag_levels.get(stage, 0),
            "minutes": int(slot.get("minutes") or 0),
            "done": done,
            "overdue": day < today and not done,
        }
        items.append(item)
        group = groups.setdefault(slot["day"], {
            "day": slot["day"],
            "weekday": item["weekday"],
            "is_today": day == today,
            "is_past": day < today,
            "minutes": 0,
            "done": 0,
            "items": [],
        })
        group["minutes"] += item["minutes"]
        group["done"] += 1 if done else 0
        group["items"].append(item)

    stats = schedule_lib.summarize(items, progress, today)
    current_sig = schedule_lib.signature(course, settings["include_skipped"])
    # 签名只记「诊断判了哪几段」，看不见两种进度变化：学完几章后依赖链解锁、
    # 整段跳过权才生效（计划里还排着已不必学的章）；被跳过的章答错一题、
    # 又回到学习范围（计划里没有它）。这两种都不改段 id 集合，光看签名会一声不响，
    # 所以要再比一次「计划里的未学章」与「真实可学章」对不对得上。
    # 没排过的时候没有「计划」可比，差额一律报 0——否则会报出「27 章要学但没排进来」，
    # 而它本来就是还没排。
    planned = bool(settings_row) and bool(items)
    gap = (schedule_lib.plan_gap(course, items, settings["include_skipped"],
                                 parked=(settings_row or {}).get("parked"))
           if planned else {"dropped": 0, "added": 0})
    moved = gap["dropped"] + gap["added"]
    sig_changed = ((settings_row or {}).get("basis_sig") or "") != current_sig
    stale = planned and (sig_changed or moved > 0)
    return {
        "planned": planned,
        "today": today.isoformat(),
        "settings": settings,
        "slots": items,
        "days": sorted(groups.values(), key=lambda g: g["day"]),
        "stats": stats,
        # 画像变了但没重排：页面上会出现「这张表排 33 章、画像说只学 23 章」的
        # 自相矛盾。只提示，不自动重排——自动改日子等于替用户决定哪天学什么。
        "stale": stale,
        # 两种 stale 说法不同：画像换了（profile）要说「按上次画像排的」，
        # 进度漂移（gap）则是「这几章已经不必学 / 那几章还没排进来」。
        # 用一句话糊住两件事，用户会以为诊断又变了。
        "stale_kind": ("profile" if sig_changed else "gap") if stale else "",
        "stale_gap": gap,
        # basis 不依赖槽位：还没排期时也要能说清「画像帮你省掉几章」，
        # 否则用户不知道为什么这门课忽然只剩 23 章。
        "basis": schedule_lib.basis(course, settings["include_skipped"]),
        "next": course.get("next"),
        "skip": course.get("skip"),
    }


@app.get("/plan")
def get_plan(course_id: str = course_lib.DEFAULT_COURSE):
    try:
        course = course_lib.decorate(course_lib.load_course(course_id), course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _plan_payload(course, get_plan_settings(course_id), list_plan_slots(course_id),
                         course_id)


@app.post("/plan/build")
def build_plan(data: PlanBuildRequest, course_id: str = course_lib.DEFAULT_COURSE):
    """按当前画像重排整门课。

    没传的参数沿用上次设置——用户只想改「每天 60 分钟」，不该被迫重填开始日。
    没排过时用默认值（今天开始、每天 90 分钟、每天都学）。
    """
    try:
        course = course_lib.decorate(course_lib.load_course(course_id), course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    existing = get_plan_settings(course_id) or {}
    settings = {
        "start_date": data.start_date or existing.get("start_date"),
        "weekdays": data.weekdays or existing.get("weekdays"),
        "minutes": data.minutes or existing.get("minutes"),
        "include_skipped": data.include_skipped,
        "catch_up": existing.get("catch_up") or "shift",
    }

    order, source, reason = [], "default", ""
    if data.use_model:
        try:
            picked = schedule_lib.model_order(
                schedule_lib.classify(course, settings["include_skipped"])["learnable"],
                data.note,
            )
        except Exception as exc:  # model_order 自己会兜，这里再兜一层，排期不能因模型挂掉
            logger.warning("模型排期不可用：%s", exc)
            picked = {"ok": False, "order": [], "reason": str(exc)}
        if picked.get("ok"):
            order, source, reason = picked["order"], "model", picked.get("reason") or ""
        else:
            reason = picked.get("reason") or "模型不可用，按课程顺序排"

    try:
        result = schedule_lib.build(course, settings, order=order)
    except schedule_lib.PlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    normalized = result["settings"]
    save_plan_settings(
        course_id, normalized["start_date"],
        ",".join(str(d) for d in normalized["weekdays"]),
        normalized["minutes"], normalized["include_skipped"], normalized["catch_up"],
        schedule_lib.signature(course, normalized["include_skipped"]),
    )
    # 重排就是「全都要」：上一轮主动欠着的章，这次一并排回来
    set_parked_chapters(course_id, [])
    saved = replace_plan_slots(course_id, result["slots"])
    payload = _plan_payload(course, get_plan_settings(course_id), saved, course_id)
    payload["order_source"] = source
    payload["order_reason"] = reason
    return payload


@app.post("/plan/reschedule")
def reschedule_plan(data: PlanRescheduleRequest, course_id: str = course_lib.DEFAULT_COURSE):
    """掉队之后重排。三种策略见 schedule.reschedule——它们对「没学完的章」
    态度不同，不能合成一个自动判断。"""
    existing = get_plan_settings(course_id)
    if not existing:
        raise HTTPException(status_code=404, detail="还没有排期，先排一次再谈掉队。")
    try:
        course = course_lib.decorate(course_lib.load_course(course_id), course_id)
    except course_lib.CourseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        result = schedule_lib.reschedule(
            course, list_plan_slots(course_id), existing, data.strategy,
        )
    except schedule_lib.PlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved = replace_plan_slots(course_id, result["slots"])
    # 这次重排是照着「现在这张画像 + 现在这份进度」排的，签名必须一起更新，
    # 否则刚排完页面还挂着「这份排期是按上次画像排的」，用户会反复点那个按钮。
    normalized = result["settings"]
    save_plan_settings(
        course_id, normalized["start_date"],
        ",".join(str(d) for d in normalized["weekdays"]),
        normalized["minutes"], normalized["include_skipped"], normalized["catch_up"],
        schedule_lib.signature(course, normalized["include_skipped"]),
    )
    # 放弃策略欠下的章记下来：它们不在计划里是用户的选择，不是漏排
    set_parked_chapters(course_id, result["dropped"])
    payload = _plan_payload(course, get_plan_settings(course_id), saved, course_id)
    payload["strategy"] = data.strategy
    payload["capacity"] = result["capacity"]
    payload["dropped"] = result["dropped"]
    return payload


@app.delete("/plan")
def clear_plan(course_id: str = course_lib.DEFAULT_COURSE):
    """清空排期。只删计划和设置，不动任何学习记录——用户说「别给我排了」，
    不等于要把已经学完的章也忘掉。"""
    delete_plan(course_id)
    return {"message": "排期已清空。"}


# ======================
# 学习沙箱：项目
# ======================
#
# 四个接口对应四个动作：看看有什么 / 建一个 / 跑验收 / 从列表里移除。
# 没有「删除项目」：删文件的按钮不属于这个页面，见 projects.delete_project 的注释。

@app.get("/projects")
def get_projects(course_id: str = course_lib.DEFAULT_COURSE, chapter_id: str = ""):
    try:
        items = projects_lib.list_for(course_id, chapter_id or None)
    except Exception:
        # 旧库没有 projects 表：当成「还没有项目」，页面不能因此打不开
        logger.warning("读取项目列表失败", exc_info=True)
        items = []
    return {
        "items": items,
        # 哪些章有验收脚本：前端据此决定要不要显示「跑验收」
        "checkable": checks_lib.list_chapters(course_id),
        # 这一章的验收要求（checks/<章>.md）。放在章级而不是每个项目里：
        # 同章的项目要求完全一样，重复 33 遍没有意义。没带 chapter_id 时为空。
        "brief": checks_lib.brief(chapter_id, course_id) if chapter_id else "",
    }


@app.post("/projects")
def create_project(payload: ProjectCreateRequest):
    try:
        row = projects_lib.create(payload.name, payload.chapter_id, payload.course_id)
    except projects_lib.ProjectError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return projects_lib.decorate(row)


@app.get("/projects/{project_id}")
def get_project(project_id: int):
    try:
        row = projects_lib.validate(project_id)
    except projects_lib.ProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    item = projects_lib.decorate(row)
    item["tree"] = projects_lib.tree(project_id)
    item["check_available"] = checks_lib.available(row["chapter_id"], row["course_id"])
    item["brief"] = checks_lib.brief(row["chapter_id"], row["course_id"])
    return item


@app.post("/projects/{project_id}/check")
def run_project_check(project_id: int):
    """跑一次验收。结果同时写回项目行，所以列表里能直接看到上次结果。

    「验收没过」返回 200 而不是 4xx：它不是请求错误，是一次成功的检查，
    结论写在 `ok` 字段里。用 4xx 会让前端把「没通过」渲染成「请求失败」。
    """
    try:
        row = projects_lib.validate(project_id)
    except projects_lib.ProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 清单改过就先重装，再验收。不这么做的话，学生刚把 requests 写进清单、
    # 转头点「跑验收」，看到的是「ModuleNotFoundError: requests」——他明明
    # 写了依赖，却要自己猜到「还得再点一次装依赖」。装失败也不拦着验收：
    # 那几条检查的结果他还是要看的，缺包的原因写在 deps 里。
    #
    # JS 项目不装 Python 依赖：验收跑在 node 上，pip 装的东西它一个都用不到。
    # 真去装只会让他多等半分钟，而且还是「明明装了却没生效」。
    if runtimes_lib.student_language(row["path"]) == "python":
        deps = envs_lib.sync(row["path"])
    else:
        deps = {"changed": False, "installed": False, "state": "skip",
                "packages": [], "added": [], "removed": [], "error": "",
                "kind": "", "elapsed_ms": 0}
    try:
        result = checks_lib.run(row["path"], row["chapter_id"], row["course_id"])
    except checks_lib.CheckError as exc:
        # 没有验收脚本是「这章没出验收」，不是用户的错，别写成 500
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    set_project_check(
        project_id, result["ok"] if result["available"] else None,
        result.get("passed", 0), result.get("total", 0),
    )
    result["deps"] = deps
    result["project"] = projects_lib.decorate(get_project_row(project_id))
    return result


@app.post("/projects/{project_id}/env")
def prepare_project_env(project_id: int):
    """给项目建一个独立的 Python 环境（venv）。

    为什么是用户点一下才建：`python -m venv` 在本机要十几秒。放在「新建项目」
    里会让新建按钮卡住，放在「跑验收」里会让每次验收都重付这个代价。
    建好之后一直用：验收脚本、`run_command` 的 python/pip/pytest 全用它。
    """
    try:
        row = projects_lib.validate(project_id)
    except projects_lib.ProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        result = envs_lib.ensure(row["path"])
    except envs_lib.EnvError as exc:
        # 磁盘满、杀毒软件锁目录：原因原样给用户，不要包成 500
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "created": result["created"],
        "python_source": "venv",
        "version": envs_lib.version(result["python"]),
        "env": envs_lib.info(row["path"]),
        "project": projects_lib.decorate(get_project_row(project_id)),
    }


@app.post("/projects/{project_id}/deps")
def install_project_deps(project_id: int):
    """按 requirements.txt 往项目环境里装依赖。

    联网动作，只从用户点击进来：agent 能写 requirements.txt，装不装、什么时候
    装由用户决定。模型没有「自己 pip install」的工具，这一条是刻意的。
    """
    try:
        row = projects_lib.validate(project_id)
    except projects_lib.ProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        result = envs_lib.install(row["path"])
    except envs_lib.EnvError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "packages": result["packages"],
        "created": result["created"],
        "output": result["output"],
        "env": envs_lib.info(row["path"]),
        "project": projects_lib.decorate(get_project_row(project_id)),
    }


@app.delete("/projects/{project_id}")
def remove_project(project_id: int):
    """只从列表里移除登记，磁盘目录原样保留。

    想真删的话请自己去资源管理器删——这个页面不该有一个「删掉我写了三小时」
    的按钮，而「清理列表」和「删文件」长得几乎一样。
    """
    try:
        row = projects_lib.validate(project_id)
    except projects_lib.ProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    delete_project(project_id)
    return {"message": "已从列表移除，目录还在：%s" % row["path"]}


if os.path.isdir(FRONTEND_DIR):

    app.mount(

        "/",

        StaticFiles(directory=FRONTEND_DIR, html=True),

        name="frontend"

    )

else:

    @app.get("/")
    def index_placeholder():

        return {

            "message": "没找到 frontend 目录，接口已就绪，可访问 /docs 查看接口文档",

            "frontend_dir": FRONTEND_DIR

        }
