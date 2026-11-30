# -*- coding: utf-8 -*-
"""按行剔除 prompt 规则，精确看哪条导致 led_on 循环"""
import sys, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import graph
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langchain_ollama import ChatOllama
from config import MODEL_NAME, OLLAMA_BASE_URL

SRC_LINES = graph.SYSTEM_PROMPT  # 已是拼接后的纯文本，按换行切开
raw_lines = SRC_LINES.split("\n")


def without(*tags):
    keep = [ln for ln in raw_lines if not any(t in ln for t in tags)]
    return "\n".join(keep)


def t(label, prompt):
    llm = ChatOllama(model=MODEL_NAME, base_url=OLLAMA_BASE_URL, temperature=0.0)
    a = create_react_agent(llm, tools=graph.skill_list, checkpointer=MemorySaver(), prompt=prompt)
    try:
        r = a.invoke({"messages": [("user", "打开指示灯")]},
                     config={"configurable": {"thread_id": str(uuid.uuid4())[:6]},
                             "recursion_limit": 16})
        calls = [tc["name"] for m in r["messages"]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
        ans = (r["messages"][-1].content or "").replace("\n", " ")[:40]
    except Exception as e:
        calls, ans = [], type(e).__name__
    print(f"{label:22} 调用={len(calls)} 回答={ans}")


print("prompt 行数:", len(raw_lines))
t("完整", graph.SYSTEM_PROMPT)
t("去 B11", without("B11."))
t("去 B10", without("B10."))
t("去 B9", without("B9."))
t("去 B8", without("B8."))
t("去 B8/B9/B10/B11", without("B8.", "B9.", "B10.", "B11."))
