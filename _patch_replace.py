# -*- coding: utf-8 -*-
"""补丁16：表态/未执行场景直接改写回答（用 \\x00R 标记），调用方统一走 apply_led_fix"""
from pathlib import Path

root = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py")

# 1) graph：在 normalize 的 missing/verdict 分支返回替换句，并新增 apply_led_fix
g = root / "graph.py"
s = g.read_text(encoding="utf-8")

old_tail = '''    if "已生效" not in res:
        return f"\\n\\n（{why}，按你的原话应该{word}，但板子没有应答，先检查串口连接）"
    return f"\\n\\n（{why}，已按你的原话重新{word}指示灯，板子已应答 {want.upper()}）"
'''
new_tail = '''    if "已生效" not in res:
        return f"\\n\\n（{why}，按你的原话应该{word}，但板子没有应答，先检查串口连接）"

    # 模型压根没动手（或只表态）时，它那句话本身就是错的，整句换掉
    if (missing or verdict) and not conflict:
        verdict_line = "我同意" if want == "on" else "我不同意"
        return (f"\\x00{verdict_line}。（已{word}指示灯，板子应答 {want.upper()}）")
    return f"\\n\\n（{why}，已按你的原话重新{word}指示灯，板子已应答 {want.upper()}）"


def apply_led_fix(answer: str, user_msg: str, messages) -> str:
    """统一入口：\\x00 开头表示整句替换，否则作为补充说明追加"""
    fix = normalize_led_turn(user_msg, messages)
    if not fix:
        return answer
    if fix.startswith("\\x00"):
        return fix[1:]
    return answer + fix
'''
assert old_tail in s
s = s.replace(old_tail, new_tail, 1)
g.write_text(s, encoding="utf-8")

# 2) main.py
m = root / "main.py"
sm = m.read_text(encoding="utf-8")
sm = sm.replace('answer += normalize_led_turn(user_query, result["messages"])',
                'answer = apply_led_fix(answer, user_query, result["messages"])', 1)
sm = sm.replace("from graph import", "from graph import", 1)
m.write_text(sm, encoding="utf-8")

# 3) web/app_server.py
a = root / "web" / "app_server.py"
sa = a.read_text(encoding="utf-8")
sa = sa.replace('answer += normalize_led_turn(message, result["messages"])',
                'answer = apply_led_fix(answer, message, result["messages"])', 1)
a.write_text(sa, encoding="utf-8")
print("done")
