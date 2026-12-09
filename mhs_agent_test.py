# -*- coding: utf-8 -*-
"""MHS 工具的 LLM 端到端测试"""
import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from main import run_agent

CASES = [
    ("A1 该用 mhs_probe", "这块板子是什么型号？固件版本是多少？支持哪些命令？"),
    ("A2 该用 mhs_desc", "板子上有哪些参数？哪些能改？"),
    ("A3 该用 mhs_read", "现在 pwm_duty 这个占空比是多少？"),
    ("A4 该用 mhs_write", "把 pwm_duty 设成 60"),
    ("A5 越界必须如实说", "把 pwm_duty 设成 300"),
]

for name, q in CASES:
    print("\n" + "=" * 70)
    print(f"【{name}】\n用户：{q}")
    print("-" * 70)
    try:
        ans = run_agent(q, thread_id="t_" + name.split()[0])
        print(f"\nAgent：{ans}")
    except Exception as e:
        print(f"[异常] {type(e).__name__}: {e}")