"""测试链路自测：脚本发现 -> 执行 -> 结果读取 -> 内置电机动作（全部不发真硬件）"""
from config import MOTOR_CMD, SCRIPT_DIRS, RESULT_DIR
from skills import list_scripts, read_script, run_test, read_result, serial_list_ports

def show(title, text):
    print("=" * 60)
    print(title)
    print("  " + str(text).replace("\n", "\n  "))


show("① 协议表（内置电机动作的字节，写死在 config，Agent 碰不到）", "")
for name, spec in MOTOR_CMD.items():
    print(f"   {name:5s} = 0x{spec['byte']:02X}({spec['byte']:3d})  {spec['desc']}")
print(f"   脚本目录：{SCRIPT_DIRS}")
print(f"   结果目录：{RESULT_DIR}")

show("② list_scripts（应看到内置动作 + 测试脚本目录里的脚本）", list_scripts.invoke({}))
show("③ read_script(自检)", read_script.invoke({"name": "自检"}))
show("④ run_test(自检) —— 走子进程，退出码应为 0", run_test.invoke({"name": "自检"}))
show("⑤ read_result(latest) —— 应回显表格行", read_result.invoke({"run_id": "latest"}))
show("⑥ run_test(示例_五模式测量) —— 演示值里有 NG，退出码应为 1",
     run_test.invoke({"name": "示例_五模式测量", "script_args": "CH1 CH2"}))
show("⑦ run_test(motor_start) —— 内置动作，未配串口时写 DRY-RUN 日志",
     run_test.invoke({"name": "motor_start"}))
show("⑧ run_test(不存在的脚本) —— 应被拒绝，不执行任何命令",
     run_test.invoke({"name": "../../config"}))
show("⑨ 串口枚举", serial_list_ports.invoke({}))

print("=" * 60)
print("结果：①-⑧ 都按预期执行/拒绝即通过")
