"""
入口：启动后进入交互式会话，每一轮都能看到 Agent 的完整决策链路
运行：python main.py
"""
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
            {"messages": [("user", user_query)]},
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
