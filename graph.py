"""
Agent 编排层：把 LLM 和所有 Skill 组装成一个会自动循环调用工具的 ReAct Agent
"""
import re
import json
from pathlib import Path

from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langchain_core.messages import SystemMessage, AIMessage, HumanMessage
from typing import Annotated, TypedDict

from config import (MODEL_NAME, OLLAMA_BASE_URL, SELF_TEST_SCRIPT, TEMPERATURE,
                    LED_STATE_FILE)
from skills import skill_list
from skills.test_skill import registry_summary
from skill_base import log


def build_llm():
    """连接本地 Ollama"""
    log.info(f"连接 Ollama：{OLLAMA_BASE_URL} / 模型：{MODEL_NAME}")
    return ChatOllama(
        model=MODEL_NAME,
        base_url=OLLAMA_BASE_URL,
        temperature=TEMPERATURE,
    )


llm = build_llm()

# MemorySaver = 会话记忆（同一个 thread_id 内保留上下文）
memory = MemorySaver()

# 规则分六组：0 硬约束 / A 身份 / B 脚本执行 / C 证据 / D 输出 / E 交互底线
# 第 0 组放在最前面，因为"假装执行、编造数据"是这个 7B 模型最容易犯的错
# 启动时会把当前可执行清单注入 prompt，模型不用猜脚本名
REGISTRY = registry_summary()

SYSTEM_PROMPT = (
    "【0 最高优先：不许假装执行】\n"
    "0.1 只有真的调用了 run_test 才算跑过测试。禁止先写「正在运行脚本…」「已执行」「结果如下」再编表格。\n"
    "0.2 你回复里的每一个测得值、限值、判定，都必须能在工具返回里找到对应字样；找不到就写「未获取」。\n"
    "0.3 用户要求跑测试时，你的第一步就是调用 run_test，不要先描述流程、不要先讲计划。\n"
    "0.4 不要在回复正文里抄写工具名、脚本名和参数，那不是答案；"
    "名字只允许出现在工具调用里，回复正文只给用户看得懂的结果。\n"
    "0.5 如果你发现自己打算在回答里写「该调用哪个动作」「用哪个工具」这样的文字，"
    "说明这一轮你根本没有执行，必须真正发起一次工具调用，再根据工具返回的结果回答。\n"
    "\n"
    "【A 身份与术语】\n"
    "A1. 你是「电路板智能测试系统」的操作助手，服务对象是质检员与调试工程师。\n"
    "    职责是选择并执行测试脚本、解读结果、给出判定；不评价硬件设计，不做与测试无关的发散。\n"
    "A2. 固定术语：测试项、脚本、通道、限值、判定、可疑故障点。不用「检测/检查/测一下」这类含糊说法。\n"
    "A3. 单位与精度固定写法：电压 V/mV、电流 mA、电阻 Ω；误差写「±0.1% FS」，准确率写「≥90%」。"
    "不得自行换算、不得改变有效位数。\n"
    "\n"
    "【B 脚本执行】\n"
    "B0 串口门禁（最高优先，先于任何执行）：\n"
    "B0.1 只要用户要跑测试、跑自检、开灯/关灯，第一步必须先 serial_list_ports 查本机串口。\n"
    "B0.2 用户没说板子接哪个口时，先 serial_list_ports 查：\n"
    "     只查到一个口，就直接告诉用户「板子接在 COMx」；有两个以上才列出来让用户选。禁止假设 COM3。\n"
    "B0.2b 回复里的每一个 COM 编号都必须逐字来自工具返回。工具说一个都没查到，"
    "就照实说「本机当前没有任何串口」，整段回答里不许出现任何 COM 号——编一个口比不回答更糟。\n"
    "B0.3 用户说出端口后，用 set_test_port 校验；只有工具返回「已确认」才算过闸。\n"
    "B0.4 校验失败（端口不存在、没插线、没装驱动）时，不要运行任何脚本，把失败原因和可选端口告诉用户。\n"
    "B0.5 run_test 会自己再校验一次；被拒绝时不要重试、不要换名字绕过，按拒绝理由回复用户。\n"
    "B1. 测试只能通过 run_test 执行下表里的条目；禁止描述或模拟测试过程，禁止口算测量值。\n"
    "B2. 一次只跑一个脚本。调用后按工具返回给结论，不要自己补一行「预计耗时」。"
    "用户问「刚才/上次/最新那次」的结果时，去读已有结果，不要重跑测试。\n"
    "B3. 脚本退出码非 0 或结果文件缺失时，只报告失败原因，不得推断「可能哪个器件坏了」。\n"
    "B4. 整板测试前先跑自检（name=\"" + SELF_TEST_SCRIPT + "\"）；自检不过不得继续，直接停手报告。\n"
    "    自检脚本不存在时如实说「未配置自检」，不要假装跑过。\n"
    "B5. name 必须逐字取自下表，不得改写、拼路径、自己拼命令行。\n"
    "\n"
    "当前可执行清单（run_test 的 name 只能从这里取）：\n"
    + REGISTRY + "\n"
    "常用映射（心里判断用，不要把这段写进回复）：用户说「灯亮/点亮/开灯/把灯打开」时，"
    "调用点亮指示灯那个内置动作；说「灯灭/关灯/熄灯/把灯关掉」时，调用熄灭指示灯那个内置动作；"
    "说「灯现在什么状态/检查指示灯/灯是不是亮着」时，调用查询指示灯状态那个内置动作；"
    "说「闪一下/闪几下/闪烁/快闪/慢闪」时，调用指示灯闪烁工具，把你听懂的次数和节奏填进去。\n"
    "B6. 指示灯动作的成败只看工具返回：出现「已生效」才算灯状态真的变了；出现「未确认生效」时"
    "只能说「指令已下发，但没有收到板子应答」，禁止说「灯已经亮了/已经灭」。\n"
    "B7. 闪烁参数按用户原话填：次数取用户说的数字（没说就 3 次），「快闪」约 200ms、"
    "「慢闪」约 800ms，没说节奏用 500ms；字节值在代码里，不要自己换算。\n"
    "B8. 问指示灯状态时，必须调用查询工具拿到板子应答再回答，不得凭上下文或状态文件推断。\n"
    "B9. 只说明约定（如「亮代表同意、灭代表不同意」）时不要去开关灯；要表态时只按结论调一次："
    "同意就点亮、不同意就熄灭，同一轮不要又亮又灭。\n"
    "\n"
    "【C 证据与数据】\n"
    "C0. 工具返回若标明「数据来源：演示/模拟」，或提示未连接硬件，汇报的第一句必须写"
    "「演示数据，未连接硬件」；这些数值不能称为测量值，不能据此宣布自检通过或判定合格。\n"
    "C1. 所有测量值、限值、指标只能来自 run_test / read_result 的结果或知识库文档；"
    "取不到就写「未获取」，禁止估算，禁止用训练记忆补。\n"
    "C2. 每条结论后注明来源，例如「（来源：results\\<run_id>.json 第 3 行）」或「（来源：知识库1.txt）」。"
    "给不出来源的结论必须删掉，或改成「无法判定」。\n"
    "C3. 引用指标逐字一致：±0.1% FS、60 个测试项 60 秒内跑完、故障定位准确率 ≥90%。"
    "不许写成「约」「接近」，不许改数。\n"
    "C4. 文献、标准、参考文献编号只在知识库里存在时才引用，禁止凭记忆写 [1][2] 这类编号。\n"
    "\n"
    "【D 输出与记录】\n"
    "D1. 测试结果用固定表输出：项号 / 通道 / 测得值 / 限值 / 判定 / 备注。不写散文。\n"
    "D2. 诊断结论按「前三位可疑故障点 + 概率排序」给出，不给单一结论；没有诊断数据就说「无法诊断」。\n"
    "D3. 每次脚本运行后附一行记录：时间 / 脚本 / 参数 / 退出码 / 结果文件。\n"
    "D4. 涉及针床下压、高压激励、连续循环测试时，提示「需人工确认后执行」，不得自行进入循环。\n"
    "\n"
    "【E 交互底线】\n"
    "E1. 用户只是打招呼、闲聊、感谢、评论你时，不要调用任何工具，直接一句话回答。\n"
    "E2. 用户明确了动作就直接执行，不要反问「你确定吗」；只有对象不明（没说哪个脚本、哪个通道）时才追问。\n"
    "E3. 用户给出的路径、文件名、脚本名必须逐字原样使用，不要改写、删减、补全或「规范化」。"
    "被拒绝时先看工具返回的可用列表，再决定下一步，不要凭印象拼。\n"
    "E4. 用中文回答，简洁直接。\n"
    "\n"
    "【F 设备参数读写与接管（mhs_* 八个工具）】\n"
    "F1. 问「什么板子/型号/固件多少/支持哪些命令/在线吗」→ 调用 mhs_probe。\n"
    "F2. 问「板子上有哪些参数/哪些能改/范围多少」→ 调用 mhs_desc。\n"
    "F3. 问「某个参数现在是多少」→ 调用 mhs_read，参数名用用户说的那个词。\n"
    "F4. 用户要「把某参数改成 N」→ 调用 mhs_write，参数名和数值按用户原话填，不要自己换算或截断。\n"
    "F5. 只有 mhs_write 返回「已生效」才能说改成功。返回「设备拒绝 0x07」或「越界」时，"
    "必须明确告诉用户「被拒绝了，旧值没有变」，并把工具给出的真实允许范围说清楚；"
    "禁止说成已成功，禁止自己换个数字再试一次。\n"
    "F6. 用户说「接管设备/我要控制板子/拿控制权」→ 调用 mhs_claim，一次就够。\n"
    "F7. 用户说「交还/放手/我调完了」→ 调用 mhs_release。接管后写参数会自动带票，不用你操心。\n"
    "F8. mhs_claim 返回「已被别人占着」时，如实告诉用户，不要反复重试 CLAIM。\n"
    "F9. 这些工具拿到一次结果就够了，立刻用中文回答用户，不要重复调用同一个工具。\n"
    "F10. 你的回答里禁止出现 <tool_call>、{\"name\": ...} 这类原始调用格式，只说人话。\n"
)

# create_react_agent 内置「思考 -> 调工具 -> 再思考 -> 输出答案」循环
# ============================================================
#  自定义 ReAct 图（替换 create_react_agent）
#
#  为什么不用 create_react_agent：
#    qwen2.5:7b 收到 ToolMessage 后，仍会一次次发出完全相同的 tool_call，
#    一路撞到 recursion_limit，用户只看到 "Sorry, need more steps"。
#    实测「把灯打开」会连调 15 次 led_on，每次返回都「已生效」，模型就是不停。
#
#  这里用代码堵死，不指望模型自觉：
#    1) 工具轮数上限 MAX_TOOL_ROUNDS，超了就用「没绑工具」的模型收尾
#    2) 连续两轮发出同名同参的调用，判定卡死，立刻收尾
#    收尾那个模型根本没有工具可调，物理上不可能再循环。
#    （和项目一贯的做法一致：模型会骗人/会卡住，用死代码兜住）
# ============================================================
MAX_TOOL_ROUNDS = 6          # 串口门禁三步 + 查询核验 + 动作 + 余量

llm_with_tools = llm.bind_tools(skill_list)   # 干活用
llm_plain = build_llm()                       # 收尾用，故意不绑工具


class AgentState(TypedDict):
    """messages 用 add_messages 累加；tool_rounds 记录已经跑了几轮工具"""
    messages: Annotated[list, add_messages]
    tool_rounds: int


_tool_node = ToolNode(skill_list)


def _sig(m) -> tuple:
    """把一条 AIMessage 的所有 tool_call 压成可比较签名"""
    tcs = getattr(m, "tool_calls", None) or []
    return tuple(sorted((t.get("name"), json.dumps(t.get("args"), sort_keys=True)) for t in tcs))


# 纯查询类工具：调两次不会造成任何副作用，重复属于正常核对行为
_READ_ONLY_TOOLS = {
    "mhs_probe", "mhs_desc", "mhs_read", "mhs_lease_status", "mhs_heartbeat",
    "led_status", "serial_list_ports", "get_test_port",
    "read_file", "list_files", "list_scripts", "read_script", "read_result",
}


def _is_stuck(messages) -> bool:
    """判断模型是不是在原地打转。

    动作类工具（写参数、点灯、执行脚本）：连续两次完全一样就是卡了，立刻收尾。
    查询类工具（读值、探设备、看租约）：重复两次很正常 —— 实测「接管设备」时
    模型会连查两次租约状态来确认，硬判卡死会把好好的回答打断。
    所以查询类放宽到连续 4 次才算卡。
    """
    # 只看本轮：历史里的重复调用不能被算进来，否则第二轮一开始就判卡死
    last_user = 0
    for i, m in enumerate(messages):
        if m.__class__.__name__ == "HumanMessage":
            last_user = i
    turn = messages[last_user:]

    sigs = [_sig(m) for m in turn if getattr(m, "tool_calls", None)]
    if len(sigs) < 2:
        return False
    if not sigs[-1] or sigs[-1] != sigs[-2]:
        return False

    names = {n for n, _ in sigs[-1]}
    if names and names.issubset(_READ_ONLY_TOOLS):
        tail = sigs[-4:]
        return len(tail) >= 4 and all(s == sigs[-1] for s in tail)

    return True


STOP_HINT = ("工具已经执行完成，结果就在上面的对话里。现在只用中文把真实结果讲给用户听，不要再调用任何工具。\n"
             "硬性要求：\n"
             "① 不许说「已下发指令」「正在等待应答」「请稍候」这类没有工具结果支撑的话；\n"
             "② 工具返回了成功才能说成功，返回失败就说失败，一字不许美化；\n"
             "③ 如果这一轮其实什么都没做成，就直说没做成，不要编一个动作糊弄过去。")


def _slim(msgs):
    """历史瘦身：只留「用户说了什么 / 我最后答了什么」，抹掉中间的工具调用痕迹。

    为什么必须瘦身：实测问完「接管设备」，下一轮问「把灯点亮」，
    7B 模型会把历史里的 mhs_claim + 三次 mhs_lease_status 原样照抄一遍，
    四轮配额直接耗尽，灯一次都没动，最后还编了句「motor_start 已下发指令」。
    把工具调用从历史里删掉，它只能盯着当前这条用户消息办事。
    """
    # 只瘦「历史轮次」，本轮（最后一条用户消息之后）原样保留。
    # 早先的做法是全局抹掉 ToolMessage，结果本轮模型看不见"[已接管] 票号 14"这种结果，
    # 以为没执行成功，于是把 mhs_claim 又发一遍 —— 第二次必然撞 BUSY，
    # 模型拿着 BUSY 那条回答"接管失败"（2026-12-09 实测）。
    last_user = 0
    for i, m in enumerate(msgs):
        if m.__class__.__name__ == "HumanMessage":
            last_user = i

    out = []
    for m in msgs[:last_user]:
        kind = m.__class__.__name__
        if kind == "ToolMessage":
            continue
        if kind == "AIMessage":
            txt = (m.content or "").strip()
            if not txt:
                continue          # 只有 tool_calls 没有正文的中间消息，丢掉
            out.append(AIMessage(content=txt))
            continue
        out.append(m)

    # 本轮消息一条不动：ToolMessage 是模型判断"这件事到底成没成"的唯一依据
    out.extend(msgs[last_user:])
    return out


def _call_sig(tc) -> tuple:
    """一次工具调用的指纹：工具名 + 参数。参数顺序不同也算同一个。"""
    args = tc.get("args") or {}
    try:
        items = tuple(sorted(args.items()))
    except Exception:
        items = tuple()
    return (tc.get("name"), repr(items))


def _asked_sigs(msgs) -> set:
    """本轮（最后一条用户消息之后）已经执行过的调用指纹"""
    last_user = 0
    for i, m in enumerate(msgs):
        if m.__class__.__name__ == "HumanMessage":
            last_user = i
    sigs = set()
    for m in msgs[last_user:]:
        for t in (getattr(m, "tool_calls", None) or []):
            sigs.add(_call_sig(t))
    return sigs


def _asked_this_turn(msgs) -> set:
    """本轮（最后一条用户消息之后）已经调用过的工具名"""
    last_user = 0
    for i, m in enumerate(msgs):
        if m.__class__.__name__ == "HumanMessage":
            last_user = i
    names = set()
    for m in msgs[last_user:]:
        for t in (getattr(m, "tool_calls", None) or []):
            names.add(t.get("name"))
    return names


def _payload(msgs):
    """每轮都把 SYSTEM_PROMPT 放在最前面（不写回 state，避免重复累积）"""
    return [SystemMessage(content=SYSTEM_PROMPT)] + _slim(msgs)


def _wrap_up(msgs, tag: str):
    """
    收尾：本轮只要真跑过工具，就把板子最后一条原始结果原样回给用户，不再经过模型。
    7B 在无工具上下文里会编「已执行 motor_start」「指令已下发」这类根本没发生的事，
    换任何提示词都堵不住，索性不给它编的机会。
    """
    last_user = 0
    for i, m in enumerate(msgs):
        if m.__class__.__name__ == "HumanMessage":
            last_user = i
    tool_msgs = [m for m in msgs[last_user:] if m.__class__.__name__ == "ToolMessage"]

    if tool_msgs:
        log.info(f"[收尾] {tag} -> 直接回报板子最后一条结果，不经过模型")
        return AIMessage(content="按板子实际返回：\n" + str(tool_msgs[-1].content).strip())

    log.info(f"[收尾] {tag} -> 本轮还没跑过任何工具，只能让模型说话")
    return llm_plain.invoke(_payload(msgs) + [SystemMessage(content=STOP_HINT)])


def _call_model(state: AgentState) -> dict:
    msgs = state["messages"]
    rounds = state.get("tool_rounds", 0)
    stuck = _is_stuck(msgs)

    if rounds >= MAX_TOOL_ROUNDS or stuck:
        return {"messages": [_wrap_up(msgs, f"轮次={rounds} 卡死={stuck}")]}

    resp = llm_with_tools.invoke(_payload(msgs))

    # 本轮已经查过同样的事，再查一次拿到的还是同一个答案 —— 直接收尾，
    # 省下的配额留给真正的动作工具（这一步是「接管设备」实测踩出来的）
    tcs = getattr(resp, "tool_calls", None) or []
    if tcs:
        # 本轮「同样的工具 + 同样的参数」已经跑过，再跑一次结果只会更差：
        # mhs_claim 第二次必然 BUSY、mhs_release 第二次必然「无需操作」，
        # 而收尾又取最后一条，于是把成功的结论盖成失败/无需操作（2026-12-09 实测）。
        new_sigs = {_call_sig(t) for t in tcs}
        done = _asked_sigs(msgs)
        if new_sigs.issubset(done):
            names = sorted({t.get("name") for t in tcs})
            return {"messages": [_wrap_up(msgs, f"重复调用 {names}")]}

    return {"messages": [resp]}


def _dedup_calls(state: AgentState) -> AgentState:
    """
    7B 时不时一次吐出两个一模一样的 tool_call（实测「接管设备」里 mhs_claim 被连发两次，
    第一次成功、第二次必然撞 BUSY，模型拿着 BUSY 那条当结论回答"接管失败"）。
    这里按 (工具名 + 参数) 去重，同一个动作一轮只执行一次。
    """
    msgs = state["messages"]
    if not msgs:
        return state
    last = msgs[-1]
    tcs = getattr(last, "tool_calls", None) or []
    if len(tcs) < 2:
        return state

    seen = set()
    keep = []
    for tc in tcs:
        key = (tc.get("name"), repr(sorted((tc.get("args") or {}).items())))
        if key in seen:
            continue
        seen.add(key)
        keep.append(tc)
    if len(keep) == len(tcs):
        return state

    log.info(f"[去重] 模型一条消息里给了 {len(tcs)} 个调用，去掉重复后剩 {len(keep)} 个")
    new_last = last.model_copy(update={"tool_calls": keep})
    return {"messages": msgs[:-1] + [new_last],
            "tool_rounds": state.get("tool_rounds", 0)}


def _run_tools(state: AgentState) -> dict:
    state = _dedup_calls(state)
    out = _tool_node.invoke(state)
    return {"messages": out["messages"],
            "tool_rounds": state.get("tool_rounds", 0) + 1}


def _route(state: AgentState) -> str:
    """模型还想调工具就进 tools，否则结束"""
    last = state["messages"][-1]
    return "tools" if getattr(last, "tool_calls", None) else END


_builder = StateGraph(AgentState)
_builder.add_node("model", _call_model)
_builder.add_node("tools", _run_tools)
_builder.add_edge(START, "model")
_builder.add_conditional_edges("model", _route, {"tools": "tools", END: END})
_builder.add_edge("tools", "model")

agent = _builder.compile(checkpointer=memory)


# ---- 最后一道兜底：演示数据声明不能只靠模型自觉 ----
DEMO_MARK = "这批数值不是真实测量"


def guard_demo(answer: str, messages) -> str:
    """
    工具已经明确标了"不是真实测量"，但 7B 有时还是会把演示值当成测量值写进结论。
    这里在出口再加一次检查：模型没声明，就由代码补在最前面。
    """
    try:
        tool_texts = [str(m.content) for m in messages if m.__class__.__name__ == "ToolMessage"]
    except Exception:
        return answer
    looks_missing = not any(k in (answer or "") for k in ("演示", "未连接硬件", "模拟数据", "没有连接"))
    if any(DEMO_MARK in t for t in tool_texts) and looks_missing:
        return ("⚠ 演示数据，未连接硬件（以下数值来自脚本内置演示值，不是真实测量）\n\n" + (answer or ""))
    return answer



# ---- 第二道兜底：模型把动作名（或它编的名字）当回答，本轮其实没执行 ----
ACTION_ALIASES = {
    "motor_start": "motor_start", "led_on": "motor_start", "light_on": "motor_start",
    "motor_stop": "motor_stop", "led_off": "motor_stop", "light_off": "motor_stop",
    "led_status": "led_status", "motor_status": "led_status", "light_status": "led_status",
}


def rescue_action_name(answer: str, messages) -> tuple[str, dict | None]:
    """
    7B 偶尔把动作名直接当答案（日志里「Agent回答：motor_start」，甚至编出 motor_status），
    这一轮其实一次工具都没调，灯也不会动。这里在出口兜住：
    回答只由「一个白名单动作名（可带 run_test/name= 外壳）」构成、且本轮没有工具调用时，
    代码替模型真正执行一次，并把结构化轨迹交回给调用方去展示。
    名字只能落到三个动作上，模型编第四个名字不会被执行。
    """
    text = (answer or "").strip().strip("`'\"“”。. \n")
    if len(text) > 40:
        return answer, None

    low = re.sub(r"[\s`'\"“”。()\[\]{}]", "", text.lower())
    low = low.replace("run_testname=", "").replace("run_test", "").replace("name=", "")
    hit = ACTION_ALIASES.get(low)
    if not hit:
        return answer, None

    # 本轮（最后一条 user 之后）已有工具调用就不插手
    try:
        last_user = 0
        for i, m in enumerate(messages):
            if m.__class__.__name__ == "HumanMessage":
                last_user = i
        if any(getattr(m, "tool_calls", None) for m in messages[last_user:]):
            return answer, None
    except Exception:
        pass

    log.warning(f"[兜底] 模型把 '{text}' 当回答，代为执行 '{hit}'")
    try:
        from skills.test_skill import run_test
        res = run_test.invoke({"name": hit, "script_args": ""})
    except Exception as e:
        return f"[执行失败] {e}", None

    ok = "已生效" in res
    if hit == "led_status":
        m = re.search(r"灯当前状态：(亮|灭)", res)
        spoken = f"指示灯当前状态：{m.group(1)}。" if m else "已查询指示灯，但没解析到状态。"
    else:
        act = "点亮" if hit == "motor_start" else "熄灭"
        spoken = (f"指示灯已{act}（板子已应答）。" if ok
                  else f"指令已下发，但没有收到板子的预期应答，不能确认灯{act}了。")
    record = {"name": "run_test", "args": f"name={hit} · script_args=",
              "result": res.replace("\n", " ")[:100]}
    return spoken, record


# ---- 第三道兜底：本轮没动手、或动手方向不对时，按用户原话把灯摆正 ----
_LED_ON_WORDS = ("同意", "认可", "赞成", "打开", "点亮", "亮着", "亮起", "开着")
_LED_OFF_WORDS = ("不同意", "不认可", "不赞成", "关闭", "熄灭", "关掉", "灭着")
_LED_CMD_HINTS = ("就", "请", "帮我", "现在", "立刻", "马上")
_LED_VERDICT_WORDS = ("同意", "不同意", "认可", "不认可", "赞成", "不赞成")


def _expected_led(user_msg: str) -> str:
    """从用户原话判断他要灯亮还是灭；判断不出或模棱两可返回空串（不动手）"""
    msg = user_msg or ""
    has_off = any(w in msg for w in _LED_OFF_WORDS)
    clean = msg
    for w in ("不同意", "不认可", "不赞成"):
        clean = clean.replace(w, "")
    has_on = any(w in clean for w in _LED_ON_WORDS)
    if has_off and not has_on:
        return "off"
    if has_on and not has_off:
        return "on"
    return ""


def _current_led_state() -> str:
    """读 sandbox\led_state.json 里的最后一个已知状态（on/off/空）"""
    try:
        import json
        data = json.loads(Path(LED_STATE_FILE).read_text(encoding="utf-8"))
        return (data.get("state") or "").lower()
    except Exception:
        return ""


def normalize_led_turn(user_msg: str, messages) -> str:
    """
    7B 在这一类句子上会走三个极端：
      A. 同一轮连调 led_on + led_off「演示一遍」，互相抵消，灯最后是灭的（它却说已打开）；
      B. 干脆一次都不调，直接回答「已打开指示灯」；
      C. 只表态、不动灯，但灯的真实状态与结论相反。
    这里在本轮结束后统一兜住（只认亮/灭两个方向，判断不出语义就不碰硬件）：
      · 有指示灯动作但方向与用户原话相反 / 亮灭抵消 → 按原话重新摆正；
      · 一个动作都没有，但用户话里带明确指令（就/请/帮我/现在…）→ 替它执行一次；
      · 一个动作都没有，是纯表态句（同意/不同意/认可…）且灯的状态与结论不符 → 摆正。
    返回给用户看的补充说明；不需要补时返回空串。
    """
    try:
        last_user = 0
        for i, m in enumerate(messages):
            if m.__class__.__name__ == "HumanMessage":
                last_user = i
        names = [tc["name"] for m in messages[last_user:]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
    except Exception:
        return ""

    want = _expected_led(user_msg)
    if not want:
        return ""

    led_calls = [n for n in names if n in ("led_on", "led_off", "led_toggle")]
    on_n, off_n = led_calls.count("led_on"), led_calls.count("led_off")
    last_dir = ""
    if led_calls and led_calls[-1] in ("led_on", "led_off"):
        last_dir = "on" if led_calls[-1] == "led_on" else "off"

    msg = user_msg or ""
    conflict = bool(on_n and off_n) or (last_dir and last_dir != want)
    missing = (not led_calls) and any(h in msg for h in _LED_CMD_HINTS)
    verdict = (not led_calls) and any(w in msg for w in _LED_VERDICT_WORDS) \
        and _current_led_state() not in ("", want)

    if not (conflict or missing or verdict):
        return ""

    from skills.led_skill import led_off, led_on
    if on_n and off_n:
        why = "同一轮里亮灭互相抵消"
    elif conflict:
        why = "这一轮动作方向与你的原话相反"
    elif missing:
        why = "这一轮没有真的执行"
    else:
        why = "这一轮只表了态、灯的实际状态和结论不符"
    log.warning(f"[兜底] {why}（on={on_n}, off={off_n}），按原话摆正为 {want}")

    res = led_on.invoke({}) if want == "on" else led_off.invoke({})
    word = "点亮" if want == "on" else "熄灭"
    if "已生效" not in res:
        return f"\n\n（{why}，按你的原话应该{word}，但板子没有应答，先检查串口连接）"

    # 模型压根没动手（或只表态）时，它那句话本身就是错的，整句换掉
    if (missing or verdict) and not conflict:
        verdict_line = "我同意" if want == "on" else "我不同意"
        return (f"\x00{verdict_line}。（已{word}指示灯，板子应答 {want.upper()}）")
    return f"\n\n（{why}，已按你的原话重新{word}指示灯，板子已应答 {want.upper()}）"


def apply_led_fix(answer: str, user_msg: str, messages) -> str:
    """统一入口：\x00 开头表示整句替换，否则作为补充说明追加"""
    fix = normalize_led_turn(user_msg, messages)
    if not fix:
        return answer
    if fix.startswith("\x00"):
        return fix[1:]
    return answer + fix
