# -*- coding: utf-8 -*-
"""最小矩阵：工具数量 / prompt 长度 对循环的影响"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import graph
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langchain_ollama import ChatOllama
from config import MODEL_NAME, OLLAMA_BASE_URL
import uuid


def t(label, prompt, tools, temp=0.0):
    llm = ChatOllama(model=MODEL_NAME, base_url=OLLAMA_BASE_URL, temperature=temp)
    a = create_react_agent(llm, tools=tools, checkpointer=MemorySaver(), prompt=prompt)
    try:
        r = a.invoke({"messages": [("user", "打开指示灯")]},
                     config={"configurable": {"thread_id": str(uuid.uuid4())[:6]},
                             "recursion_limit": 16})
        calls = [tc["name"] for m in r["messages"]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
        ans = (r["messages"][-1].content or "").replace("\n", " ")[:45]
    except Exception as e:
        calls, ans = [], type(e).__name__
    print(f"{label:24} 调用={len(calls)} {calls[:3]} 回答={ans}")


SIMPLE = "你是助手，按用户要求调用工具，完成后直接回答。"
ONLY_ON = [x for x in graph.skill_list if x.name == "led_on"]

t("仅 led_on + 极简", SIMPLE, ONLY_ON)
t("仅 led_on + 全prompt", graph.SYSTEM_PROMPT, ONLY_ON)
t("全工具 + 极简", SIMPLE, graph.skill_list)
t("全工具 + 全prompt", graph.SYSTEM_PROMPT, graph.skill_list)
