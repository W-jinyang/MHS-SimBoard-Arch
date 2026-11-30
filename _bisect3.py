# -*- coding: utf-8 -*-
"""再定位：现在到底是 prompt 还是工具描述导致 led_on 循环"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import graph
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langchain_ollama import ChatOllama
from config import MODEL_NAME, OLLAMA_BASE_URL

B9 = '    "B9. 一句话里只是说明约定（例如「亮代表同意、灭代表不同意」）时，不要真的去开关灯，"\n    "只在用户要你表态时动作。\\n"\n'
B10 = ('    "B10. 一条指令只做一个动作：说打开就只调点亮，说关闭就只调熄灭；"\n'
       '    "同一轮里禁止又点亮又熄灭，那会互相抵消，灯最后是不对的。\\n"\n')
B11 = ('    "B11. 用亮灭表态（同意/不同意）时，只按结论调用一次：同意就点亮，不同意就熄灭；'
       '不要先亮再灭演示一遍。\\n"\n')
B78 = ('    "B8. 用户问指示灯当前状态时，必须调用查询工具拿到板子应答再回答；"\n'
       '    "不得凭上一轮对话、状态文件或记忆推断状态，也不得编造「来源」。\\n"\n')


def t(label, prompt, tools=None, temp=0.0):
    llm = ChatOllama(model=MODEL_NAME, base_url=OLLAMA_BASE_URL, temperature=temp)
    a = create_react_agent(llm, tools=tools or graph.skill_list,
                           checkpointer=MemorySaver(), prompt=prompt)
    try:
        r = a.invoke({"messages": [("user", "打开指示灯")]},
                     config={"configurable": {"thread_id": "z-" + label}, "recursion_limit": 16})
        calls = [tc["name"] for m in r["messages"]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
        ans = (r["messages"][-1].content or "").replace("\n", " ")[:45]
    except Exception as e:
        calls, ans = [], type(e).__name__
    print(f"{label:26} 调用={len(calls)} {calls[:3]} 回答={ans}")


BASE = graph.SYSTEM_PROMPT
t("现状(全 prompt)", BASE)
t("去 B9/B10/B11", BASE.replace(B9, "").replace(B10, "").replace(B11, ""))
t("去 B8-B11", BASE.replace(B8, "").replace(B9, "").replace(B10, "").replace(B11, ""))
t("极简 prompt", "你是助手，按用户要求调用工具，完成后直接回答。")
t("只 led_blink/status/on", BASE, [x for x in graph.skill_list if x.name in ("led_on", "led_blink", "led_status")])
