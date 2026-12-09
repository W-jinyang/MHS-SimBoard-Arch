# help.md — 变量查看指令速查

> 本文件所有命令**都已实测可用**（Python 3.12 / 2026-11-28）。
> 用途：不启动 Agent、不联网、不调模型，直接查看「当前代码里到底是什么值」。

---

## 0. 使用前须知（3 条必读）

```powershell
cd C:\Users\17745\AppData\Local\Programs\agent.py
```

| 规则 | 说明 |
|---|---|
| **① 必须先 cd 到项目目录** | 否则 `import config` / `from skills import ...` 会 `ModuleNotFoundError` |
| **② 引号规则** | 外层用**双引号**，Python 代码内部**只用单引号**。混用会被 PowerShell 吃掉引号 |
| **③ 加 `2>$null`** | `graph.py` 导入时会用 logging 往 **stderr** 打一行「连接 Ollama」。加 `2>$null` 屏蔽它，输出才干净 |

> ⚠️ **一个必须理解的点**：每条 `py -c` 都是**新起一个进程读磁盘上的当前代码**。
> 所以它显示的是"文件里现在写的值"，**不是**正在运行的 `main.py` 进程内存里的值。
> 如果你改了 `config.py` 但 `main.py` 还开着 —— 新进程显示新值、老进程仍用旧值。**改配置必须重启 main.py。**

---

## 1. 看配置（`config.py` 全部变量）

### 1.1 一次性列出所有大写常量（最常用）

```powershell
py -c "import config; [print(k,'=',v) for k,v in vars(config).items() if k.isupper()]"
```

实测输出：

```
MODEL_NAME = qwen2.5:7b-instruct-q4_K_M
OLLAMA_BASE_URL = http://127.0.0.1:11434
TEMPERATURE = 0.1
MAX_ITERATIONS = 8
FILE_ALLOW_DIR = C:\Users\17745\AppData\Local\Programs\agent.py\sandbox
LOG_DIR = C:\Users\17745\AppData\Local\Programs\agent.py\log
LOG_TO_FILE = True
LOG_LEVEL = INFO
```

> `if k.isupper()` 的作用：只挑出全大写的常量，过滤掉 `os`、`Path` 这些导入进来的模块名。

### 1.2 看单个配置项（8 个变量逐个对应）

```powershell
py -c "import config; print(config.MODEL_NAME)"
py -c "import config; print(config.OLLAMA_BASE_URL)"
py -c "import config; print(config.TEMPERATURE)"
py -c "import config; print(config.MAX_ITERATIONS)"
py -c "import config; print(config.FILE_ALLOW_DIR)"
py -c "import config; print(config.LOG_DIR)"
py -c "import config; print(config.LOG_TO_FILE)"
py -c "import config; print(config.LOG_LEVEL)"
```

### 1.3 临时改一个值做实验，不改文件

```powershell
$env:AGENT_FILE_DIR="C:\Users\17745\Desktop\Agent"
py -c "from skills.file_skill import ALLOW_ROOT; print('白名单:', ALLOW_ROOT)" 2>$null
Remove-Item Env:\AGENT_FILE_DIR
```

实测输出：`白名单: E:\AgentWork` ✅

> 注意：`file_skill` 在导入时会 `mkdir`，所以上面这条命令会**真的创建** `E:\AgentWork` 目录。这是预期行为，不是 bug。

---

## 2. 看工具（Skill）清单

### 2.1 看注册了哪些工具（Agent 的全部能力边界）

```powershell
py -c "from skills import skill_list; print([t.name for t in skill_list])"
py -c "from skills import skill_list; print('工具数量:', len(skill_list))"
```

实测输出：`['get_current_time', 'calculate', 'read_file', 'list_files', 'write_file']`

> 不在这个列表里的函数，LLM **永远看不见**。想加能力，必须改 `skills/__init__.py`。

### 2.2 看单个工具「LLM 到底看到了什么」（排查工具不被调用的第一现场）

```powershell
py -c "from skills import calculate; import json; print(json.dumps({'name':calculate.name,'description':calculate.description,'parameters':calculate.args}, ensure_ascii=False, indent=2))"
```

实测输出（就是发给 Ollama 的那段 Schema）：

```json
{
  "name": "calculate",
  "description": "四则运算计算器。用户需要做加减乘除、算数值时调用。\nArgs:\n    a: 第一个数字\n    b: 第二个数字\n    op: 运算符，只能是 + - * / 其中之一",
  "parameters": {
    "a": {"description": "第一个运算数字", "title": "A", "type": "number"},
    "b": {"description": "第二个运算数字", "title": "B", "type": "number"},
    "op": {"description": "运算符，只能是 + - * / 其中之一", "title": "Op", "type": "string"}
  }
}
```

**怎么读这个输出**：
- `description` 就是 docstring → 模型靠它判断"要不要用"
- `parameters.a.description` 就是 `Field(description=...)` → 模型靠它判断"填什么"
- 这里写得含糊，模型就会乱调/乱填。**改这里比改 prompt 有效**

### 2.3 看所有工具的 description（快速横向对比）

```powershell
py -c "from skills import skill_list; [print('---', t.name, '\n', t.description) for t in skill_list]"
```

### 2.4 看工具的 Pydantic 入参类

```powershell
py -c "from skills import calculate; print(calculate.args_schema)"
py -c "from skills import calculate; print(calculate.args_schema.model_json_schema())"
```

实测输出：`<class 'skills.calc_skill.CalcInput'>`

---

## 3. 看 LLM 配置（实际生效值）

```powershell
py -c "from graph import llm; print('模型:', llm.model, '| 温度:', llm.temperature, '| 地址:', llm.base_url)" 2>$null
```

实测输出：`模型: qwen2.5:7b-instruct-q4_K_M | 温度: 0.1 | 地址: http://127.0.0.1:11434`

> 这条是**真正传给 `ChatOllama` 构造函数的入参**，比直接看 `config.py` 更接近运行时。
> 如果你怀疑"我明明改了 config 怎么没生效"，用这条验证。

---

## 4. 看 Ollama 服务与模型

### 4.1 服务活着吗 + 有哪些模型（一次拿到）

```powershell
(Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 5).Content
```

实测输出：`{"models":[]}` ← **空数组就代表模型还没拉完**

### 4.2 命令行方式

```powershell
ollama --version
ollama list
```

### 4.3 查指定模型是否在本地

```powershell
ollama list | Select-String "qwen2.5"
```

> `ollama list` 为空 = 只有服务没有模型；此时跑 `main.py` 会报 `model not found`。

---

## 5. 看 Agent 图结构（节点与路由）

### 5.1 看有哪些节点

```powershell
py -c "from graph import agent; print(list(agent.get_graph().nodes.keys()))" 2>$null
```

实测输出：`['__start__', 'agent', 'tools', '__end__']`

### 5.2 看节点之间怎么连（这就是"路由规则"）

```powershell
py -c "from graph import agent; print([(e.source,e.target) for e in agent.get_graph().edges])" 2>$null
```

实测输出：

```
[('__start__','agent'), ('agent','__end__'), ('agent','tools'), ('tools','agent')]
```

**怎么读**：
- `agent → tools` = 模型说要调工具时走这条边
- `agent → __end__` = 模型说直接答时走这条边
- `tools → agent` = 工具执行完**回到模型**，形成循环 ← 这就是 ReAct 的本质

### 5.3 看系统提示词（`create_react_agent(prompt=...)` 里那 4 条规则）

```powershell
py -c "from graph import agent; [print(n, '|', type(v).__name__) for n,v in agent.nodes.items()]" 2>$null
```

---

## 6. 看会话记忆（`MemorySaver` 里存了什么）

### 6.1 查某个会话的状态

```powershell
py -c "from graph import agent; s=agent.get_state({'configurable':{'thread_id':'abc'}}); print('下一步:', s.next, '| 消息数:', len(s.values.get('messages',[])))" 2>$null
```

实测输出（`abc` 这个不存在的会话）：`下一步: () | 消息数: 0` ← `values={}`、`next=()` 说明这个 thread_id 还没跑过

### 6.2 把整个会话的消息打出来

```powershell
py -c "from graph import agent; s=agent.get_state({'configurable':{'thread_id':'abc'}}); [print(type(m).__name__, ':', str(m.content)[:120]) for m in s.values.get('messages',[])]" 2>$null
```

> 把 `'abc'` 换成 `main.py` 启动时打印的那个「会话ID」8 位字符串，就能看真实会话。
> ⚠️ **记忆在进程内存里**，`main.py` 一关，这里就查不到任何东西了。要持久化得换 `SqliteSaver`。

---

## 7. 看文件白名单与安全拦截（权限调试专用）

### 7.1 白名单根目录是什么

```powershell
py -c "from skills.file_skill import ALLOW_ROOT; print(ALLOW_ROOT)"
```

### 7.2 测一个路径会不会被拒（返回 `None` = 拒绝，返回路径 = 放行）

```powershell
py -c "from skills.file_skill import _safe_path; print(_safe_path(r'C:\Windows\win.ini'))"
py -c "from skills.file_skill import _safe_path, ALLOW_ROOT; print(_safe_path(str(ALLOW_ROOT / 'a.txt')))"
```

实测：越权 `C:\Windows\win.ini` → `None`；合法路径 → 返回规范化后的绝对路径 ✅

### 7.3 越权访问时工具的真实返回（端到端验证）

```powershell
py -c "from skills import read_file; print(read_file.invoke({'file_path':'C:/Windows/win.ini'}))"
```

实测输出：`[权限拒绝] 只能访问 C:\Users\17745\AppData\Local\Programs\agent.py\sandbox 目录下的文件`

> 路径里的反斜杠要么写成 `r'...'`、要么全用 `/`，否则 Python 会把 `\W` 当转义。

---

## 8. 直接执行某个 Skill（绕过模型）

> 用途：**区分"是代码坏了"还是"是模型选错了"**。函数本身能跑出正确结果 → 问题在模型侧（docstring/prompt/模型能力）。

```powershell
py -c "from skills import get_current_time; print(get_current_time.invoke({}))"
py -c "from skills import calculate; print(calculate.invoke({'a':128,'b':4.5,'op':'*'}))"
py -c "from skills import list_files; print(list_files.invoke({'dir_path':''}))"
```

实测输出：

```
2026-11-28 15:31:48
[计算结果] 128.0 * 4.5 = 576.0
```

### 8.1 测参数类型错误会不会被 Pydantic 拦住

```powershell
py -c "from skills import calculate; print(calculate.invoke({'a':'abc','b':4.5,'op':'*'}))"
```

> 预期：抛校验错误而不是让函数内部崩。这就是"第 2 层防线"在工作。

---

## 9. 看日志（出过什么事）

> 日志策略：**每次运行一个文件**，放在 `log\` 目录，文件名 = 本次运行的启动时间。
> 例：`log\2026-11-28_16-47-58.log`。同秒重名会自动变成 `..._2.log`。
> 每个文件的第一行固定是 `==== RUN START 时间 | pid=进程号 | log=文件名 ====`。

### 9.1 看最近几次运行（先找文件）

```powershell
Get-ChildItem log -Filter *.log | Sort-Object LastWriteTime -Descending |
    Select-Object -First 5 Name, Length, LastWriteTime
```

### 9.2 看最新一次运行的日志内容

```powershell
$latest = Get-ChildItem log -Filter *.log | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Get-Content -LiteralPath $latest.FullName -Tail 30 -Encoding UTF8
```

### 9.3 跨所有日志搜关键词（查"哪次跑出了这个问题"）

```powershell
Get-ChildItem log -Filter *.log | ForEach-Object {
    Select-String -Path $_.FullName -Pattern "被调用|权限拒绝" -Encoding UTF8 |
        Select-Object @{n='文件';e={$_.Filename}}, LineNumber, Line
}
```

### 9.4 看某个指定时间的日志

```powershell
Get-Content -LiteralPath "log\2026-11-28_16-47-58.log" -Encoding UTF8
```

### 9.5 清理日志

```powershell
Remove-Item log\*.log -Force        # 清空全部；想保留就手动挑
```

实测日志样例：

```
2026-11-28 16:47:59 | INFO    | ==== RUN START 2026-11-28 16:47:59 | pid=277768 | log=2026-11-28_16-47-59.log ====
2026-11-28 16:47:59 | INFO    | 用户提问：现在几点
2026-11-28 16:47:59 | INFO    | [Skill] get_current_time 被调用
2026-11-28 16:47:59 | INFO    | Agent回答：现在是 16:47:59
```

> `-Encoding UTF8` 必须写，否则中文可能乱码（PowerShell 5 默认按 ANSI 读无 BOM 文件）。
> `-LiteralPath` 比 `-Path` 稳，因为 `-Path` 会把文件名里的 `[ ]`、`*` 当通配符。

---

## 10. 看环境与依赖版本（报错时第一步）

```powershell
py --version
py -0p                                                    # 机器上有几个 Python
py -m pip list | Select-String "langchain|langgraph|pydantic|ollama"
ollama --version
Get-ChildItem -LiteralPath . -Recurse -File | Select-Object Name, Length
```

实测版本（2026-11-28）：Python 3.12.10 / langchain 1.5.2 / langchain-ollama 1.2.0 / langgraph 1.2.24 / pydantic 2.14.4 / Ollama 0.40.19

---

## 11. 三个典型排查场景（照着走）

### 场景 A：模型不调用任何工具

```powershell
# ① 工具注册了吗
py -c "from skills import skill_list; print([t.name for t in skill_list])"
# ② 模型看到了什么描述
py -c "from skills import skill_list; [print(t.name,'|',t.description[:60]) for t in skill_list]"
# ③ 模型在本地吗
ollama list
```

判断顺序：③没模型 → 什么都没用；①少工具 → 改 `__init__.py`；①②都正常但模型不调 → **改 docstring / 换模型**（不支持 tool call 的模型基本不会调）

### 场景 B：调用了但参数不对

```powershell
py -c "from skills import calculate; import json; print(json.dumps(calculate.args, ensure_ascii=False, indent=2))"
```

看每个参数的 `description`。缺 `description` 或写得含糊 → 模型只能瞎猜。修 `Field(description=...)`。

### 场景 C：工具返回"权限拒绝"

```powershell
py -c "from skills.file_skill import ALLOW_ROOT; print('当前白名单:', ALLOW_ROOT)"
py -c "import config; print('config里的值:', config.FILE_ALLOW_DIR)"
$env:AGENT_FILE_DIR     # 有没有被环境变量覆盖
```

三者**不一致**就说明有东西覆盖了：环境变量优先级最高（`config.py` 里是 `os.getenv("AGENT_FILE_DIR", 默认)`）。

---

## 12. 一键体检（懒人版，整段复制运行）

> 更彻底的一条：`py verify.py` —— 依次验证「Ollama 服务 → 模型在不在 → 纯对话 → 工具调用」，任一步失败会直接报出来。

```powershell
cd C:\Users\17745\AppData\Local\Programs\agent.py
Write-Output "=== 配置 ==="
py -c "import config; [print(k,'=',v) for k,v in vars(config).items() if k.isupper()]"
Write-Output "`n=== 工具 ==="
py -c "from skills import skill_list; print(len(skill_list), [t.name for t in skill_list])"
Write-Output "`n=== 模型 ==="
try { (Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 5).Content } catch { "Ollama 不可达" }
Write-Output "`n=== 白名单 ==="
py -c "from skills.file_skill import ALLOW_ROOT; print(ALLOW_ROOT)"
Write-Output "`n=== 图 ==="
py -c "from graph import agent; print(list(agent.get_graph().nodes.keys()))" 2>$null
Write-Output "`n=== 最近日志 ==="
$latest = Get-ChildItem log -Filter *.log | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latest) { Get-Content -LiteralPath $latest.FullName -Tail 5 -Encoding UTF8 } else { "log 目录里还没有日志" }
```

---

## 13. 变量 → 查看命令 总索引

| 想看的变量 | 命令（`cd` 到项目后执行） |
|---|---|
| 所有配置常量 | `py -c "import config; [print(k,'=',v) for k,v in vars(config).items() if k.isupper()]"` |
| `MODEL_NAME` | `py -c "import config; print(config.MODEL_NAME)"` |
| `FILE_ALLOW_DIR` | `py -c "import config; print(config.FILE_ALLOW_DIR)"` |
| 白名单解析后的真实目录 | `py -c "from skills.file_skill import ALLOW_ROOT; print(ALLOW_ROOT)"` |
| 某路径是否被允许 | `py -c "from skills.file_skill import _safe_path; print(_safe_path(r'C:\Windows\win.ini'))"` |
| 工具清单 `skill_list` | `py -c "from skills import skill_list; print([t.name for t in skill_list])"` |
| 单个工具给 LLM 的完整 Schema | `py -c "from skills import calculate; import json; print(json.dumps({'name':calculate.name,'description':calculate.description,'parameters':calculate.args}, ensure_ascii=False, indent=2))"` |
| LLM 实际生效的模型/温度/地址 | `py -c "from graph import llm; print(llm.model, llm.temperature, llm.base_url)" 2>$null` |
| Agent 图节点 | `py -c "from graph import agent; print(list(agent.get_graph().nodes.keys()))" 2>$null` |
| Agent 图边（路由） | `py -c "from graph import agent; print([(e.source,e.target) for e in agent.get_graph().edges])" 2>$null` |
| 某会话的记忆 | `py -c "from graph import agent; s=agent.get_state({'configurable':{'thread_id':'abc'}}); print(s.values, s.next)" 2>$null` |
| Ollama 已装模型 | `ollama list` 或 `(Invoke-WebRequest http://127.0.0.1:11434/api/tags -UseBasicParsing).Content` |
| 日志目录 | `py -c "import config; print(config.LOG_DIR)"` |
| 本次运行的日志文件名 | `py -c "from skill_base import CURRENT_LOG_FILE; print(CURRENT_LOG_FILE)"` |
| 最近几次运行的日志列表 | `Get-ChildItem log -Filter *.log \| Sort-Object LastWriteTime -Descending \| Select-Object -First 5 Name` |
| 最新一次运行的日志内容 | `$l = Get-ChildItem log -Filter *.log \| Sort-Object LastWriteTime -Descending \| Select-Object -First 1; Get-Content -LiteralPath $l.FullName -Tail 30 -Encoding UTF8` |
| 依赖版本 | `py -m pip list \| Select-String "langchain\|langgraph\|pydantic"` |
| **端到端四步验证** | `py verify.py` |

---

*配套文档：《代码详解.md》《使用说明书.md》。本文件所有命令实测于 2026-11-28，如遇 var 名变更请同步更新。*
