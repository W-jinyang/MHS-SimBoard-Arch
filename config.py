"""
全局配置：模型、Ollama地址、迭代上限、文件白名单目录
改这里不用改业务代码
"""
import os
import sys
from pathlib import Path

# 源码运行时 = 项目目录；打包成 exe 后 = exe 所在目录
# （否则 PyInstaller 会把 sandbox / log 建到临时解压目录，关掉就没了）
BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent

# ============ 模型服务 ============
MODEL_NAME = "qwen2.5:7b-instruct-q4_K_M"       # ollama pull 的模型名
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
TEMPERATURE = 0.0                                # 0 = 贪心解码，同一句话行为可复现

# ============ 循环控制 ============
MAX_ITERATIONS = 8                               # 最大工具调用轮次，防死循环

# ============ 文件Skill白名单（安全边界，务必保留）============
# 读 / 写 分开：能读的地方，不一定能写。防止模型一次幻觉覆盖你的文件。
_SANDBOX   = BASE_DIR / "sandbox"
_KNOWLEDGE = Path(r"C:\Users\17745\Desktop\Agent\agent.py\知识库")

# 可读目录：sandbox + 知识库；AGENT_FILE_DIR 环境变量可覆盖，多个用分号分隔
_env_read = [p.strip() for p in os.getenv("AGENT_FILE_DIR", "").split(";") if p.strip()]
READ_DIRS = _env_read or [str(_SANDBOX), str(_KNOWLEDGE)]

# 可写目录：只有 sandbox。知识库是只读的，模型改不了你的资料
WRITE_DIRS = [str(_SANDBOX)]

# ============ 测试脚本（Agent 的主线能力）============
# 只有这些目录里的 *.py 才会被 run_test 认；目录名可被 AGENT_SCRIPT_DIR 覆盖（分号分隔）
_env_script = [p.strip() for p in os.getenv("AGENT_SCRIPT_DIR", "").split(";") if p.strip()]
SCRIPT_DIRS = _env_script or [str(BASE_DIR / "测试脚本")]

# 每次执行的结果 json：results\<时间戳>_<脚本名>.json，Agent 用 read_result 读
RESULT_DIR = BASE_DIR / "results"

# 单个脚本的最长执行时间（秒）；超时按退出码 124 处理
SCRIPT_TIMEOUT = int(os.getenv("AGENT_SCRIPT_TIMEOUT", "300"))

# 整板测试前的自检脚本名（B4 规则用；不存在时 Agent 会如实报告"未配置自检"）
SELF_TEST_SCRIPT = os.getenv("AGENT_SELF_TEST", "自检")

# 已确认串口的落盘状态：测试脚本执行前必须先在界面里确认一个真实存在的口
TEST_PORT_STATE = BASE_DIR / "sandbox" / "test_port.json"

# ============ 日志 ============
# 每次运行在 log/ 目录下新建一个文件，文件名 = 本次运行的启动时间
# 例：log\2026-11-28_16-25-03.log
LOG_DIR = BASE_DIR / "log"
LOG_TO_FILE = True                               # 是否落盘；False 则只打印到控制台
LOG_LEVEL = "INFO"                               # DEBUG / INFO / WARNING / ERROR

# ============ 串口 / 下位机通信 ============
# SERIAL_PORT 留空 = 不真发，只把帧写进 SERIAL_TX_LOG（方便没接硬件时调试）
SERIAL_PORT = os.getenv("AGENT_SERIAL_PORT", "")
SERIAL_BAUD = int(os.getenv("AGENT_SERIAL_BAUD", "115200"))
SERIAL_TIMEOUT = 1.0                             # 等应答的秒数
SERIAL_TX_LOG = BASE_DIR / "sandbox" / "serial_tx.log"

# 指示灯动作 → 单字节码 + 期望应答（协议的全部内容）
# LLM 只能调 motor_start / motor_stop 两个内置动作，字节值写死在这里，模型碰不到
# expect = 下位机应答正文（去掉 CRLF 后比较首段）；读不到应答就判定"未生效"
MOTOR_CMD = {
    "RUN":  {"byte": 0x01, "desc": "点亮指示灯（板载 LED 亮）", "expect": "ON"},
    "STOP": {"byte": 0x02, "desc": "熄灭指示灯（板载 LED 灭）", "expect": "OFF"},
    "STATUS": {"byte": 0x00, "desc": "查询指示灯当前状态", "expect": "STATE:"},
    "TOGGLE": {"byte": 0x03, "desc": "翻转指示灯状态", "expect": "TOGGLE:"},
}
# 0x01~0xFF 中其余值下位机回 "ERR:0xNN"

# 指示灯当前状态落盘（每成功下发一次就更新，供排查/追溯）
LED_STATE_FILE = BASE_DIR / "sandbox" / "led_state.json"