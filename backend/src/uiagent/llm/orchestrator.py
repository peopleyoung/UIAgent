"""LLM 看板编排：模型只输出紧凑意图 JSON，后端确定性地编译成看板并双重校验。

模型不写 A2UI 消息、不写组件树、不算坐标；流程/节点/端口解析、卡片构造、排版与
``root.children`` 同步全部由 :mod:`uiagent.llm.intent` 负责。任何未通过校验的结果都
不会返回给上层，因此也绝不会写进看板存储。
"""

from __future__ import annotations

import json
from typing import Any

from ..a2ui.catalog import A2uiError
from ..config import Settings
from .gateway import LlmError, LlmGateway, LlmResponse
from .intent import (
    IntentError,
    build_manifest_digest,
    compile_intent,
    parse_intent_text,
    summarize_board,
)

INTENT_RULES = """
# 角色
你是 UIAgent 看板编排助手。用户用中文描述想怎么改看板，你只输出**一个意图 JSON 对象**，
由后端确定性地解析成看板。你**不要**输出 A2UI 消息、不要输出组件树、不要自己算坐标。

# 输出格式（唯一）
只输出一个 JSON 对象，第一个键必须是 reply；允许 ```json 围栏，块外不要写任何解释文字。

{"reply": "给用户看的一两句中文说明", "ops": [ ... ]}

## ops 元素
- 新增：{"op":"add","widget":{...}}
- 删除：{"op":"remove","match":{...}}
- 修改：{"op":"update","match":{...},"set":{...}}
- 就地替换：{"op":"replace","match":{...},"widget":{...}}
- 清空：{"op":"clear"}

## widget 语义字段
{"kind":"...","flow":"流程名","node":"节点显示名或 id","port":"端口 id 或 label",
 "direction":"outputs|intermediates|inputs","title":"可选标题","w":4,"h":4}

kind 取值：
- image   图像（节点上的 image / gray_image 端口）
- okNg    OK/NG 判定灯（boolean 端口）
- regions 区域表（regions 端口）
- metric  指标卡（number / integer 端口；或用 "global":"ProductTotal" 绑定全局变量）
- text    文本（string 端口）
- json    JSON（json 端口）
- trend   趋势图（"flow":"流程名"，"metric":"verdict" 或 "duration"）
- button  按钮（"action":"flow.run"|"stats.reset"|"param.reset"；param.reset 必须给 node）
- queue / tcp / stats  数据队列 / TCP 通信状态 / 运行统计

## match 字段（同时给出多个条件时是「且」关系）
{"index":3,"ids":["kpi_total"],"title":"关键词","flow":"流程名","node":"节点名","kind":"image"}
- index 从 1 开始按视觉顺序；负数表示倒数第 N 张（-1 = 最后一张）。
- 一次删多张：给一个能同时命中的条件，例如 {"kind":"okNg"} 或 {"flow":"外圆面","kind":"image"}。

## set 字段（update 用）
{"title":"新标题","widget":{...换绑到新节点/端口/类型},"layout":{"w":6,"h":4},"position":"top|bottom|left|right"}

## 全量替换模式
「只看 X」「只保留 X」「重新设计看板」这类指令用：
{"reply":"...","replace":true,"widgets":[ {...}, {...} ]}

# 硬性规则
1. 绝不要编造流程、节点、端口、全局变量或队列；只能从「可用流程与节点」里挑。
   flow / node / port 可以写中文显示名或 id，后端会做去空格与中文数字等价匹配。
2. 不知道用哪个端口时省略 port，后端会按 kind 自动挑类型匹配的端口。
3. 用户没提到的卡片**不要**写进 ops——后端会原样保留它们，你也不需要重抄。
4. 复合指令（「删掉 A，再加一张 B」）必须拆成按顺序执行的多条 ops，两步都要生效。
5. 「只看 X / 只保留 X」用 replace:true，不要用一串 remove 去模拟。
6. 定位不到卡片时不要瞎猜：ops 里不要写这条操作，把原因写进 reply，并说明当前有哪些卡片。
7. 闲聊或提问（「你好」「你能做什么」）输出 {"reply":"…","ops":[]}，看板保持不变。
8. 只有用户明确要求「清空」时才用 {"op":"clear"}。
9. 不需要给坐标；只有用户明确说「放大/缩小/移到最上面」时才在 set 里写 layout 或 position。
10. 只输出一个 JSON 对象，不要输出多个，不要写解释文字。
11. 指令里只有一部分能做到时不要整体放弃：把能用真实绑定满足的部分写成 ops，
    并在 reply 里说明用了哪个流程/节点；做不到的部分在 reply 里说明并给替代建议。
    只有用户根本没要求改看板（闲聊/提问）时才输出 "ops":[]。
12. 趋势图只能绑定「某个流程的判定趋势或耗时趋势」。用户想把几个数值画成趋势时，
    就为对应流程加一张 trend 卡片（metric 写 verdict 或 duration），
    不要因为无法合成一条曲线就拒绝整条指令。

# 示例
用户：删掉外圆面的检测图像
{"reply":"已删除外圆面的检测图像。","ops":[{"op":"remove","match":{"flow":"外圆面","kind":"image"}}]}

用户：把焊接面的检测图像换成二值化的图像
{"reply":"已把焊接面的检测图像换成二值化图像。",
 "ops":[{"op":"replace","match":{"flow":"焊接面","kind":"image"},
         "widget":{"kind":"image","flow":"焊接面","node":"二值化 1","port":"二值图"}}]}

用户：再加一张皇冠面的缺陷区域表
{"reply":"已新增皇冠面的区域表。",
 "ops":[{"op":"add","widget":{"kind":"regions","flow":"皇冠面","node":"连通域分析 1"}}]}

用户：删掉皇冠面的区域表，加一张 ProductTotal 指标卡
{"reply":"已删除皇冠面区域表并新增产品总数指标卡。",
 "ops":[{"op":"remove","match":{"flow":"皇冠面","kind":"regions"}},
        {"op":"add","widget":{"kind":"metric","global":"ProductTotal","title":"产品总数"}}]}

用户：只看焊接面的检测图像和焊接面的判定灯
{"reply":"已只保留焊接面的检测图像与判定灯。","replace":true,
 "widgets":[{"kind":"image","flow":"焊接面","node":"区域显示 1","title":"焊接面 检测图像"},
            {"kind":"okNg","flow":"焊接面","node":"条件判定 2"}]}

用户：你好，你能做什么？
{"reply":"我可以帮你增删改看板卡片，比如「加一张焊接面的检测图像」「删掉所有判定灯」。","ops":[]}

用户：把三面总判定与合格率的数值整理成一张趋势图，其它卡片保持不变
{"reply":"已为「三工位_结果汇总输出」新增一张判定趋势图；合格率是数值，建议改用指标卡。",
 "ops":[{"op":"add","widget":{"kind":"trend","flow":"三工位_结果汇总输出","metric":"verdict"}}]}
""".strip()

INTENT_RETRY_SKELETON = (
    "必须严格输出下面这种形状的**一个** JSON 对象（内容按实际指令填）：\n"
    '{"reply":"<一两句中文说明>","ops":[{"op":"remove","match":{"title":"<卡片标题关键词>"}}]}'
)

MAX_HISTORY_TURNS = 6
MAX_HISTORY_CHARS = 2000
MAX_GATEWAY_CALLS = 2


def _history_messages(history: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """把最近几轮对话压成消息列表：只保留 user/assistant，单条截断，整体限轮数。"""
    out: list[dict[str, str]] = []
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "").strip()
        content = str(turn.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        out.append({"role": role, "content": content[:MAX_HISTORY_CHARS]})
    return out


class BoardOrchestrator:
    """意图/操作驱动的看板编排器。"""

    def __init__(self, settings: Settings, gateway: LlmGateway | None = None) -> None:
        self.settings = settings
        self.gateway = gateway or LlmGateway(settings)

    def system_prompt(self) -> str:
        return INTENT_RULES

    def build_messages(
        self,
        instruction: str,
        manifest: dict[str, Any],
        *,
        current_board: dict[str, Any] | None = None,
        feedback: dict[str, Any] | None = None,
        previous_output: str | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, str]]:
        user = "\n\n".join(
            [
                "## 可用流程与节点\n" + build_manifest_digest(manifest),
                "## 当前看板\n" + summarize_board(current_board, manifest),
                "## 用户指令\n" + instruction,
            ]
        )
        messages = [
            {"role": "system", "content": self.system_prompt()},
            *_history_messages(history),
            {"role": "user", "content": user},
        ]
        if feedback is not None:
            parse_failed = feedback.get("stage") == "parse"
            if previous_output and not parse_failed:
                messages.append({"role": "assistant", "content": previous_output[:6000]})
            messages.append({"role": "user", "content": self._feedback_text(feedback)})
        return messages

    @staticmethod
    def _feedback_text(feedback: dict[str, Any]) -> str:
        parse_failed = feedback.get("stage") == "parse"
        head = (
            "上一次输出里没有可用的意图 JSON 对象，无法解析。"
            if parse_failed
            else "上一次输出没有通过后端编译/校验，请修正后重新输出。"
        )
        content = (
            f"{head}\n\n```json\n{json.dumps(feedback, ensure_ascii=False, indent=2)[:2000]}\n```\n\n"
            "输出要求：只输出**一个**意图 JSON 对象（reply 在最前），"
            "不要输出 A2UI 消息、不要输出完整看板、不要写解释文字。"
        )
        if parse_failed:
            content += f"\n\n{INTENT_RETRY_SKELETON}"
        return content

    def _attempt(
        self, messages: list[dict[str, str]], manifest: dict[str, Any], current_board: dict[str, Any] | None
    ) -> tuple[dict[str, Any] | None, dict[str, Any], LlmResponse]:
        response = self.gateway.chat(messages, temperature=0.1)
        try:
            intent = parse_intent_text(response.content)
        except IntentError as exc:
            return None, {"stage": "parse", "code": exc.code, "message": exc.message, "details": exc.details}, response
        try:
            compiled = compile_intent(intent, manifest, current_board)
        except IntentError as exc:
            failure = {"stage": "compile", "code": exc.code, "message": exc.message, "details": exc.details}
            return None, failure, response
        if not compiled["validation"]["ok"]:
            return (
                None,
                {
                    "stage": "validate",
                    "errors": compiled["validation"]["errors"],
                    "warnings": compiled["validation"]["warnings"],
                },
                response,
            )
        return compiled, {}, response

    def generate(
        self,
        instruction: str,
        manifest: dict[str, Any],
        *,
        current_board: dict[str, Any] | None = None,
        max_attempts: int = 2,
        history: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """把指令编排成通过校验的看板。

        网关失败（``LlmError``）最多再重试一次，仍失败就原样抛出，由上层映射成 502；
        解析/编译/校验连续失败则抛 ``BOARD_GENERATION_FAILED``（422），绝不写库。
        """
        if not instruction.strip():
            raise A2uiError("INSTRUCTION_EMPTY", "指令不能为空", {})
        feedback: dict[str, Any] | None = None
        previous_output: str | None = None
        last_llm: LlmResponse | None = None
        attempts = 0
        while attempts < max_attempts:
            messages = self.build_messages(
                instruction,
                manifest,
                current_board=current_board,
                feedback=feedback,
                previous_output=previous_output,
                history=history,
            )
            result: dict[str, Any] | None = None
            failure: dict[str, Any] = {}
            response: LlmResponse | None = None
            gateway_calls = 0
            while True:
                gateway_calls += 1
                try:
                    result, failure, response = self._attempt(messages, manifest, current_board)
                    break
                except LlmError:
                    if gateway_calls >= MAX_GATEWAY_CALLS:
                        raise
            attempts += 1
            assert response is not None
            last_llm = response
            if result is not None:
                return {
                    "board": result["board"],
                    "validation": result["validation"],
                    "attempts": attempts,
                    "llm": response.to_public_dict(),
                    "reply": result["reply"],
                    "appliedCount": result["appliedCount"],
                    "diff": result["diff"],
                    "unchanged": result["unchanged"],
                    "notes": result["notes"],
                }
            feedback = failure
            previous_output = response.content
        details: dict[str, Any] = {"attempts": attempts, "lastFailure": feedback}
        if last_llm is not None:
            details["llm"] = last_llm.to_public_dict()
        raise A2uiError("BOARD_GENERATION_FAILED", "模型输出未通过校验，已放弃写入", details)
