"""
入口：启动后进入交互式会话，每一轮都能看到 Agent 的完整决策链路
运行：python main.py
"""
import re
import uuid

from config import MAX_ITERATIONS
from graph import agent, apply_led_fix, guard_demo, rescue_action_name
from skill_base import CURRENT_LOG_FILE, log


def print_trace(messages):
    """把 LLM 思考 / 工具调用 / 工具返回 逐条打印出来"""
    for m in messages:
        kind = m.__class__.__name__

        # AI 决定调用工具
        if kind == "AIMessage" and getattr(m, "tool_calls", None):
            for tc in m.tool_calls:
                print(f"  [LLM决定调用Skill] {tc['name']}  参数={tc['args']}")

        # 工具执行结果
        elif kind == "ToolMessage":
            content = str(m.content)
            content = content[:300] + ("..." if len(str(m.content)) > 300 else "")
            print(f"  [Skill返回] {content}")


def guard_ports(answer: str, messages) -> str:
    """
    端口号防编造。

    实测：qwen2.5:7b 在串口枚举结果为空时，会自己编出 COM1/COM2/COM3/COM4，
    还说成"可用的端口有…"，用户看到就会以为自己那块板子的 COM5 坏了。
    规则：回答里出现的 COMx 必须在本会话任何一次工具返回里出现过，
          没出现过就在前面挂一条告警，并记 warning 日志。
    """
    claimed = {m.upper().replace(" ", "") for m in re.findall(r"COM\s*\d+", answer, re.I)}
    if not claimed:
        return answer

    seen = set()
    for msg in messages:
        if type(msg).__name__ == "ToolMessage":
            seen |= {x.upper().replace(" ", "")
                     for x in re.findall(r"COM\s*\d+", str(msg.content), re.I)}

    fake = sorted(c for c in claimed if c not in seen)
    if not fake:
        return answer

    log.warning(f"[端口防编造] 回答里出现了工具从未返回过的端口：{fake}")
    return ("[注意] 这段话里的 " + "、".join(fake) +
            " 没有出现在任何一次串口查询结果里，是模型自己写的，不要当真。\n\n" + answer)


_FAKE_TC = re.compile(r"<tool_call>.*?</tool_call>", re.S)
_FAKE_JSON = re.compile(r'^\s*\{\s*"name"\s*:.*\}\s*$', re.S)


_FAKE_DONE = re.compile(r"已下发|指令已发|正在等待|已发送命令|已执行\s*motor_|已执行\s*led_")


def strip_fake_done(answer: str, messages) -> str:
    """本轮一次工具都没调，回答却说「已下发指令/正在等待应答」—— 这是编的。

    实测 7B 会拿上一轮的动作当这轮的结果，用户会以为灯已经动了，实际纹丝没动。
    """
    if not answer or not _FAKE_DONE.search(answer):
        return answer
    try:
        last_user = 0
        for i, m in enumerate(messages):
            if m.__class__.__name__ == "HumanMessage":
                last_user = i
        acted = any(getattr(m, "tool_calls", None) for m in messages[last_user:])
    except Exception:
        return answer
    if acted:
        return answer
    log.warning("[编造拦截] 本轮没有任何工具调用，回答里却出现了「已下发/等待应答」")
    return ("[这轮没做成] 我没有真正执行任何操作，灯的状态没有变化。"
            "请把要求再说一遍，我重新执行一次。")


def strip_fake_toolcall(answer: str) -> str:
    """qwen2.5:7b 在没有可用工具时，会把 tool_call 当普通文本吐给用户，
    屏幕上就出现 <tool_call>{"name": "mhs_claim", ...}</tool_call> 这种东西。

    这一层负责把它剥掉；剥完是空的，就明确告诉用户「这轮没做成」，
    而不是把调用语法甩到用户脸上。
    """
    if not answer:
        return answer
    if "<tool_call>" not in answer and '"name"' not in answer:
        return answer

    cleaned = _FAKE_TC.sub("", answer).strip()
    if cleaned and _FAKE_JSON.match(cleaned):
        cleaned = ""
    if cleaned:
        return cleaned

    log.warning("[脏输出] 模型只吐了工具调用语法，没有可用回答，已拦截")
    return ("[这轮没做成] 我想调用工具但没调对（可能是我要用的功能还没装好）。"
            "请把要求再说一遍，或者换个说法。")


def run_agent(user_query: str, thread_id: str = "default") -> str:
    """跑一轮 Agent，返回最终回答"""
    log.info(f"用户提问：{user_query}")

    # 打印本会话已累积的历史条数：上下文越长，模型越容易延续上一个任务的身份
    try:
        state = agent.get_state({"configurable": {"thread_id": thread_id}})
        history = len((state.values or {}).get("messages", []))
        log.info(f"[会话] thread={thread_id} 历史消息 {history} 条")
    except Exception as e:
        log.debug(f"读取会话状态失败（可忽略）：{e}")

    try:
        result = agent.invoke(
            # tool_rounds 必须每轮归零：它存在会话状态里会跨轮累加，
            # 不清零的话第二轮进来就是满额，一个字都不干直接强制作答
            {"messages": [("user", user_query)], "tool_rounds": 0},
            config={
                "configurable": {"thread_id": thread_id},
                # recursion_limit 兜底防死循环，粗略等于「步数上限」
                "recursion_limit": MAX_ITERATIONS * 4,
            },
        )
        print_trace(result["messages"])
        answer = guard_demo(result["messages"][-1].content, result["messages"])
        answer, rescued = rescue_action_name(answer, result["messages"])
        if rescued:
            print(f"  [代码兜底执行] {rescued['args']}")
            log.warning(f"[兜底] 已代为执行 {rescued['name']} {rescued['args']}")
        answer = apply_led_fix(answer, user_query, result["messages"])
        answer = guard_ports(answer, result["messages"])
        answer = strip_fake_done(answer, result["messages"])
        answer = strip_fake_toolcall(answer)
        log.info(f"Agent回答：{answer}")
        return answer

    except Exception as e:
        log.error(f"Agent执行异常：{e}")
        if "recursion" in str(e).lower() or "Recursion" in str(e):
            return f"[执行中止] 已达到最大迭代次数 {MAX_ITERATIONS} 轮，任务未完成，请把问题拆小一点再问。"
        return f"[执行异常] {e}\n提示：先确认 ollama serve 在跑，且模型已拉取（ollama list）"


if __name__ == "__main__":
    tid = str(uuid.uuid4())[:8]   # 每次启动一个新会话
    print("=" * 60)
    print("本地 Agent 已启动（输入 /new 清空上下文，exit 退出）")
    print(f"会话ID：{tid}")
    print(f"本次日志：{CURRENT_LOG_FILE}")
    print("=" * 60)

    while True:
        try:
            query = input("\n你：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出")
            break

        if not query:
            continue
        if query.lower() in ("exit", "quit", "q"):
            print("已退出")
            break
        if query.lower() in ("/new", "new"):
            tid = str(uuid.uuid4())[:8]
            print(f"[新会话] 已清空上下文，会话ID：{tid}")
            continue

        ans = run_agent(query, thread_id=tid)
        print(f"\nAgent：{ans}")
