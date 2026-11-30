"""一次性验证：服务 -> 模型 -> 对话 -> 工具调用"""
import time
import json

print("=" * 60)
print("① 检查 Ollama 服务与已装模型")
import httpx
try:
    tags = httpx.get("http://127.0.0.1:11434/api/tags", timeout=5).json()
    names = [m["name"] for m in tags.get("models", [])]
    print("  服务: OK")
    print("  模型:", names)
except Exception as e:
    print("  服务: 失败 ->", e)
    raise SystemExit(1)

from config import MODEL_NAME
print(f"  配置里的模型名: {MODEL_NAME}")
print(f"  是否在列表里: {MODEL_NAME in names or any(MODEL_NAME in n for n in names)}")

print("=" * 60)
print("② 纯对话测试（看模型能不能正常生成）")
from langchain_ollama import ChatOllama
llm = ChatOllama(model=MODEL_NAME, base_url="http://127.0.0.1:11434", temperature=0.1)
t0 = time.time()
r = llm.invoke("用一句话介绍你自己，不要超过20个字")
print(f"  耗时: {time.time()-t0:.1f}s")
print(f"  回答: {r.content!r}")

print("=" * 60)
print("③ 工具调用测试（看模型会不会主动调 Skill）")
from graph import agent
t0 = time.time()
res = agent.invoke(
    {"messages": [("user", "现在几点？另外 128 乘 4.5 等于多少？")]},
    config={"configurable": {"thread_id": "verify"}, "recursion_limit": 32},
)
print(f"  耗时: {time.time()-t0:.1f}s")
for m in res["messages"]:
    kind = m.__class__.__name__
    if kind == "AIMessage" and getattr(m, "tool_calls", None):
        for tc in m.tool_calls:
            print(f"  [调用] {tc['name']}  参数={tc['args']}")
    elif kind == "ToolMessage":
        print(f"  [返回] {str(m.content)[:100]}")
print(f"  最终回答: {res['messages'][-1].content}")
print("=" * 60)
print("验证结束")
