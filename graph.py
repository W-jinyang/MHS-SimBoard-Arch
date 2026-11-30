"""
Agent 编排层：把 LLM 和所有 Skill 组装成一个会自动循环调用工具的 ReAct Agent
"""
import re
import json
from pathlib import Path

from langchain_ollama import ChatOllama
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver

from config import (MODEL_NAME, OLLAMA_BASE_URL, SELF_TEST_SCRIPT, TEMPERATURE,
                    LED_STATE_FILE)
from skills import skill_list
from skills.test_skill import registry_summary
from skill_base import log


def build_llm():
    """连接本地 Ollama"""
    log.info(f"连接 Ollama：{OLLAMA_BASE_URL} / 模型：{MODEL_NAME}")
    return ChatOllama(
        model=MODEL_NAME,
        base_url=OLLAMA_BASE_URL,
        temperature=TEMPERATURE,
    )


llm = build_llm()

# MemorySaver = 会话记忆（同一个 thread_id 内保留上下文）
memory = MemorySaver()

# 规则分六组：0 硬约束 / A 身份 / B 脚本执行 / C 证据 / D 输出 / E 交互底线
# 第 0 组放在最前面，因为"假装执行、编造数据"是这个 7B 模型最容易犯的错
# 启动时会把当前可执行清单注入 prompt，模型不用猜脚本名
REGISTRY = registry_summary()

SYSTEM_PROMPT = (
    "【0 最高优先：不许假装执行】\n"
    "0.1 只有真的调用了 run_test 才算跑过测试。禁止先写「正在运行脚本…」「已执行」「结果如下」再编表格。\n"
    "0.2 你回复里的每一个测得值、限值、判定，都必须能在工具返回里找到对应字样；找不到就写「未获取」。\n"
    "0.3 用户要求跑测试时，你的第一步就是调用 run_test，不要先描述流程、不要先讲计划。\n"
    "0.4 不要在回复正文里抄写工具名、脚本名和参数，那不是答案；"
    "名字只允许出现在工具调用里，回复正文只给用户看得懂的结果。\n"
    "0.5 如果你发现自己打算在回答里写「该调用哪个动作」「用哪个工具」这样的文字，"
    "说明这一轮你根本没有执行，必须真正发起一次工具调用，再根据工具返回的结果回答。\n"
    "\n"
    "【A 身份与术语】\n"
    "A1. 你是「电路板智能测试系统」的操作助手，服务对象是质检员与调试工程师。\n"
    "    职责是选择并执行测试脚本、解读结果、给出判定；不评价硬件设计，不做与测试无关的发散。\n"
    "A2. 固定术语：测试项、脚本、通道、限值、判定、可疑故障点。不用「检测/检查/测一下」这类含糊说法。\n"
    "A3. 单位与精度固定写法：电压 V/mV、电流 mA、电阻 Ω；误差写「±0.1% FS」，准确率写「≥90%」。"
    "不得自行换算、不得改变有效位数。\n"
    "\n"
    "【B 脚本执行】\n"
    "B0 串口门禁（最高优先，先于任何执行）：\n"
    "B0.1 只要用户要跑测试、跑自检、开灯/关灯，第一步必须先 serial_list_ports 查本机串口。\n"
    "B0.2 用户没说板子接哪个口时，直接把查到的端口列给用户，问「接的是哪一个」，禁止自己假设 COM3。\n"
    "B0.3 用户说出端口后，用 set_test_port 校验；只有工具返回「已确认」才算过闸。\n"
    "B0.4 校验失败（端口不存在、没插线、没装驱动）时，不要运行任何脚本，把失败原因和可选端口告诉用户。\n"
    "B0.5 run_test 会自己再校验一次；被拒绝时不要重试、不要换名字绕过，按拒绝理由回复用户。\n"
    "B1. 测试只能通过 run_test 执行下表里的条目；禁止描述或模拟测试过程，禁止口算测量值。\n"
    "B2. 一次只跑一个脚本。调用后按工具返回给结论，不要自己补一行「预计耗时」。"
    "用户问「刚才/上次/最新那次」的结果时，去读已有结果，不要重跑测试。\n"
    "B3. 脚本退出码非 0 或结果文件缺失时，只报告失败原因，不得推断「可能哪个器件坏了」。\n"
    "B4. 整板测试前先跑自检（name=\"" + SELF_TEST_SCRIPT + "\"）；自检不过不得继续，直接停手报告。\n"
    "    自检脚本不存在时如实说「未配置自检」，不要假装跑过。\n"
    "B5. name 必须逐字取自下表，不得改写、拼路径、自己拼命令行。\n"
    "\n"
    "当前可执行清单（run_test 的 name 只能从这里取）：\n"
    + REGISTRY + "\n"
    "常用映射（心里判断用，不要把这段写进回复）：用户说「灯亮/点亮/开灯/把灯打开」时，"
    "调用点亮指示灯那个内置动作；说「灯灭/关灯/熄灯/把灯关掉」时，调用熄灭指示灯那个内置动作；"
    "说「灯现在什么状态/检查指示灯/灯是不是亮着」时，调用查询指示灯状态那个内置动作；"
    "说「闪一下/闪几下/闪烁/快闪/慢闪」时，调用指示灯闪烁工具，把你听懂的次数和节奏填进去。\n"
    "B6. 指示灯动作的成败只看工具返回：出现「已生效」才算灯状态真的变了；出现「未确认生效」时"
    "只能说「指令已下发，但没有收到板子应答」，禁止说「灯已经亮了/已经灭」。\n"
    "B7. 闪烁参数按用户原话填：次数取用户说的数字（没说就 3 次），「快闪」约 200ms、"
    "「慢闪」约 800ms，没说节奏用 500ms；字节值在代码里，不要自己换算。\n"
    "B8. 问指示灯状态时，必须调用查询工具拿到板子应答再回答，不得凭上下文或状态文件推断。\n"
    "B9. 只说明约定（如「亮代表同意、灭代表不同意」）时不要去开关灯；要表态时只按结论调一次："
    "同意就点亮、不同意就熄灭，同一轮不要又亮又灭。\n"
    "\n"
    "【C 证据与数据】\n"
    "C0. 工具返回若标明「数据来源：演示/模拟」，或提示未连接硬件，汇报的第一句必须写"
    "「演示数据，未连接硬件」；这些数值不能称为测量值，不能据此宣布自检通过或判定合格。\n"
    "C1. 所有测量值、限值、指标只能来自 run_test / read_result 的结果或知识库文档；"
    "取不到就写「未获取」，禁止估算，禁止用训练记忆补。\n"
    "C2. 每条结论后注明来源，例如「（来源：results\\<run_id>.json 第 3 行）」或「（来源：知识库1.txt）」。"
    "给不出来源的结论必须删掉，或改成「无法判定」。\n"
    "C3. 引用指标逐字一致：±0.1% FS、60 个测试项 60 秒内跑完、故障定位准确率 ≥90%。"
    "不许写成「约」「接近」，不许改数。\n"
    "C4. 文献、标准、参考文献编号只在知识库里存在时才引用，禁止凭记忆写 [1][2] 这类编号。\n"
    "\n"
    "【D 输出与记录】\n"
    "D1. 测试结果用固定表输出：项号 / 通道 / 测得值 / 限值 / 判定 / 备注。不写散文。\n"
    "D2. 诊断结论按「前三位可疑故障点 + 概率排序」给出，不给单一结论；没有诊断数据就说「无法诊断」。\n"
    "D3. 每次脚本运行后附一行记录：时间 / 脚本 / 参数 / 退出码 / 结果文件。\n"
    "D4. 涉及针床下压、高压激励、连续循环测试时，提示「需人工确认后执行」，不得自行进入循环。\n"
    "\n"
    "【E 交互底线】\n"
    "E1. 用户只是打招呼、闲聊、感谢、评论你时，不要调用任何工具，直接一句话回答。\n"
    "E2. 用户明确了动作就直接执行，不要反问「你确定吗」；只有对象不明（没说哪个脚本、哪个通道）时才追问。\n"
    "E3. 用户给出的路径、文件名、脚本名必须逐字原样使用，不要改写、删减、补全或「规范化」。"
    "被拒绝时先看工具返回的可用列表，再决定下一步，不要凭印象拼。\n"
    "E4. 用中文回答，简洁直接。\n"
)

# create_react_agent 内置「思考 -> 调工具 -> 再思考 -> 输出答案」循环
agent = create_react_agent(
    llm,
    tools=skill_list,
    checkpointer=memory,
    prompt=SYSTEM_PROMPT,
)


# ---- 最后一道兜底：演示数据声明不能只靠模型自觉 ----
DEMO_MARK = "这批数值不是真实测量"


def guard_demo(answer: str, messages) -> str:
    """
    工具已经明确标了"不是真实测量"，但 7B 有时还是会把演示值当成测量值写进结论。
    这里在出口再加一次检查：模型没声明，就由代码补在最前面。
    """
    try:
        tool_texts = [str(m.content) for m in messages if m.__class__.__name__ == "ToolMessage"]
    except Exception:
        return answer
    looks_missing = not any(k in (answer or "") for k in ("演示", "未连接硬件", "模拟数据", "没有连接"))
    if any(DEMO_MARK in t for t in tool_texts) and looks_missing:
        return ("⚠ 演示数据，未连接硬件（以下数值来自脚本内置演示值，不是真实测量）\n\n" + (answer or ""))
    return answer



# ---- 第二道兜底：模型把动作名（或它编的名字）当回答，本轮其实没执行 ----
ACTION_ALIASES = {
    "motor_start": "motor_start", "led_on": "motor_start", "light_on": "motor_start",
    "motor_stop": "motor_stop", "led_off": "motor_stop", "light_off": "motor_stop",
    "led_status": "led_status", "motor_status": "led_status", "light_status": "led_status",
}


def rescue_action_name(answer: str, messages) -> tuple[str, dict | None]:
    """
    7B 偶尔把动作名直接当答案（日志里「Agent回答：motor_start」，甚至编出 motor_status），
    这一轮其实一次工具都没调，灯也不会动。这里在出口兜住：
    回答只由「一个白名单动作名（可带 run_test/name= 外壳）」构成、且本轮没有工具调用时，
    代码替模型真正执行一次，并把结构化轨迹交回给调用方去展示。
    名字只能落到三个动作上，模型编第四个名字不会被执行。
    """
    text = (answer or "").strip().strip("`'\"“”。. \n")
    if len(text) > 40:
        return answer, None

    low = re.sub(r"[\s`'\"“”。()\[\]{}]", "", text.lower())
    low = low.replace("run_testname=", "").replace("run_test", "").replace("name=", "")
    hit = ACTION_ALIASES.get(low)
    if not hit:
        return answer, None

    # 本轮（最后一条 user 之后）已有工具调用就不插手
    try:
        last_user = 0
        for i, m in enumerate(messages):
            if m.__class__.__name__ == "HumanMessage":
                last_user = i
        if any(getattr(m, "tool_calls", None) for m in messages[last_user:]):
            return answer, None
    except Exception:
        pass

    log.warning(f"[兜底] 模型把 '{text}' 当回答，代为执行 '{hit}'")
    try:
        from skills.test_skill import run_test
        res = run_test.invoke({"name": hit, "script_args": ""})
    except Exception as e:
        return f"[执行失败] {e}", None

    ok = "已生效" in res
    if hit == "led_status":
        m = re.search(r"灯当前状态：(亮|灭)", res)
        spoken = f"指示灯当前状态：{m.group(1)}。" if m else "已查询指示灯，但没解析到状态。"
    else:
        act = "点亮" if hit == "motor_start" else "熄灭"
        spoken = (f"指示灯已{act}（板子已应答）。" if ok
                  else f"指令已下发，但没有收到板子的预期应答，不能确认灯{act}了。")
    record = {"name": "run_test", "args": f"name={hit} · script_args=",
              "result": res.replace("\n", " ")[:100]}
    return spoken, record


# ---- 第三道兜底：本轮没动手、或动手方向不对时，按用户原话把灯摆正 ----
_LED_ON_WORDS = ("同意", "认可", "赞成", "打开", "点亮", "亮着", "亮起", "开着")
_LED_OFF_WORDS = ("不同意", "不认可", "不赞成", "关闭", "熄灭", "关掉", "灭着")
_LED_CMD_HINTS = ("就", "请", "帮我", "现在", "立刻", "马上")
_LED_VERDICT_WORDS = ("同意", "不同意", "认可", "不认可", "赞成", "不赞成")


def _expected_led(user_msg: str) -> str:
    """从用户原话判断他要灯亮还是灭；判断不出或模棱两可返回空串（不动手）"""
    msg = user_msg or ""
    has_off = any(w in msg for w in _LED_OFF_WORDS)
    clean = msg
    for w in ("不同意", "不认可", "不赞成"):
        clean = clean.replace(w, "")
    has_on = any(w in clean for w in _LED_ON_WORDS)
    if has_off and not has_on:
        return "off"
    if has_on and not has_off:
        return "on"
    return ""


def _current_led_state() -> str:
    """读 sandbox\led_state.json 里的最后一个已知状态（on/off/空）"""
    try:
        import json
        data = json.loads(Path(LED_STATE_FILE).read_text(encoding="utf-8"))
        return (data.get("state") or "").lower()
    except Exception:
        return ""


def normalize_led_turn(user_msg: str, messages) -> str:
    """
    7B 在这一类句子上会走三个极端：
      A. 同一轮连调 led_on + led_off「演示一遍」，互相抵消，灯最后是灭的（它却说已打开）；
      B. 干脆一次都不调，直接回答「已打开指示灯」；
      C. 只表态、不动灯，但灯的真实状态与结论相反。
    这里在本轮结束后统一兜住（只认亮/灭两个方向，判断不出语义就不碰硬件）：
      · 有指示灯动作但方向与用户原话相反 / 亮灭抵消 → 按原话重新摆正；
      · 一个动作都没有，但用户话里带明确指令（就/请/帮我/现在…）→ 替它执行一次；
      · 一个动作都没有，是纯表态句（同意/不同意/认可…）且灯的状态与结论不符 → 摆正。
    返回给用户看的补充说明；不需要补时返回空串。
    """
    try:
        last_user = 0
        for i, m in enumerate(messages):
            if m.__class__.__name__ == "HumanMessage":
                last_user = i
        names = [tc["name"] for m in messages[last_user:]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
    except Exception:
        return ""

    want = _expected_led(user_msg)
    if not want:
        return ""

    led_calls = [n for n in names if n in ("led_on", "led_off", "led_toggle")]
    on_n, off_n = led_calls.count("led_on"), led_calls.count("led_off")
    last_dir = ""
    if led_calls and led_calls[-1] in ("led_on", "led_off"):
        last_dir = "on" if led_calls[-1] == "led_on" else "off"

    msg = user_msg or ""
    conflict = bool(on_n and off_n) or (last_dir and last_dir != want)
    missing = (not led_calls) and any(h in msg for h in _LED_CMD_HINTS)
    verdict = (not led_calls) and any(w in msg for w in _LED_VERDICT_WORDS) \
        and _current_led_state() not in ("", want)

    if not (conflict or missing or verdict):
        return ""

    from skills.led_skill import led_off, led_on
    if on_n and off_n:
        why = "同一轮里亮灭互相抵消"
    elif conflict:
        why = "这一轮动作方向与你的原话相反"
    elif missing:
        why = "这一轮没有真的执行"
    else:
        why = "这一轮只表了态、灯的实际状态和结论不符"
    log.warning(f"[兜底] {why}（on={on_n}, off={off_n}），按原话摆正为 {want}")

    res = led_on.invoke({}) if want == "on" else led_off.invoke({})
    word = "点亮" if want == "on" else "熄灭"
    if "已生效" not in res:
        return f"\n\n（{why}，按你的原话应该{word}，但板子没有应答，先检查串口连接）"

    # 模型压根没动手（或只表态）时，它那句话本身就是错的，整句换掉
    if (missing or verdict) and not conflict:
        verdict_line = "我同意" if want == "on" else "我不同意"
        return (f"\x00{verdict_line}。（已{word}指示灯，板子应答 {want.upper()}）")
    return f"\n\n（{why}，已按你的原话重新{word}指示灯，板子已应答 {want.upper()}）"


def apply_led_fix(answer: str, user_msg: str, messages) -> str:
    """统一入口：\x00 开头表示整句替换，否则作为补充说明追加"""
    fix = normalize_led_turn(user_msg, messages)
    if not fix:
        return answer
    if fix.startswith("\x00"):
        return fix[1:]
    return answer + fix
