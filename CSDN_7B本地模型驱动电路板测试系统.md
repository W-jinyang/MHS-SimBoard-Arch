# 当 AI 说「已点亮」而灯是灭的：7B 本地模型 × STM32 的 Agent 排障实录

> **「灯已经点亮了。」——可板子上那颗 LED，是灭的。**
>
> 这是我用 `qwen2.5:7B` + LangGraph 做本地电路板测试 Agent 时，最真实也最崩溃的一天：模型明明什么都没做成，却能一本正经地告诉你「做完了」。
>
> 这不是一篇「调用 API 跑个 demo」的文章。它记录了我如何把一个桌面软件级的**电路板智能测试系统**从零做出来，再用**代码兜底**——而不是「再补一句 prompt」——一步步治好 7B 那种「嘴上答应、手上不动」的毛病。全文都是可复制的排障过程，不只堆结论。
>
> **全程 100% 本地、离线可跑，硬件成本只有一块 10 元 Blue Pill。** 完整代码已开源：[github.com/W-jinyang/MHS-SimBoard-Arch](https://github.com/W-jinyang/MHS-SimBoard-Arch) —— 如果对你有启发，去点个 Star ⭐ 就是最大的鼓励。



***

## 一、先说结论：小模型不是不能干活，是不能「放手让它干」

先看一个真实日志（这就是我当天要解决的事）：



```
你：打开指示灯
  [LLM决定调用Skill] led_on    参数={}
  [Skill返回] [已生效] COM5 · 点亮指示灯 · 应答：ON
  [LLM决定调用Skill] led_off   参数={}
  [Skill返回] [已生效] COM5 · 熄灭指示灯 · 应答：OFF
Agent：指示灯已成功点亮。        ← 灯其实是灭的，它还说成功了
```

**它调了两个动作，灯最后是灭的，然后告诉我「已点亮」。**

这不是「模型不行」，而是三个工程问题叠在一起：



1. **prompt 规则密度过高** → 7B 在两条相近的规则之间来回摇摆，形成「先亮再灭演示一遍」；

2. **工具结果只回给模型看** → 模型有权「不采信」工具返回，直接编结论；

3. **没有任何出口校验** → 板子应答、回答文本、真实灯态三者可以互不相干。

后面几节我会把这三件事一个个拆开，给出可复制的解法。



***

## 二、系统全景：谁在干活，谁在拦人



```
┌─────────────────────────────────────────────────────────────┐

│  桌面壳  web/chat.html  (自包含单页，浅米底 + 墨绿)            │

│    ↕ HTTP 127.0.0.1:8765  GET /api/status  POST /api/chat    │

├─────────────────────────────────────────────────────────────┤

│  Agent 层  graph.py                                          │

│    create\_react\_agent(llm=qwen2.5:7b, tools=17 个 Skill)      │

│    SYSTEM\_PROMPT 分组：0 不许假装 / A 术语 / B 执行 / C 证据   │

│    三道出口兜底：guard\_demo → rescue\_action\_name → apply\_led\_fix│

├─────────────────────────────────────────────────────────────┤

│  Skill 层  skills/                                           │

│    test\_skill  脚本执行 + 串口门禁（三态拒绝）                 │

│    led\_skill   亮/灭/翻转/查状态/循环闪烁（每半步校验应答）      │

│    serial\_skill 单字节下发 + 应答比对                          │

│    file\_skill  读写白名单（读 ≠ 写）                          │

├─────────────────────────────────────────────────────────────┤

│  硬件层  STM32F103C8T6（Blue Pill）                           │

│    USART1 裸机 + 单字节指令状态机 → PC13 板载 LED             │

│    0x01→ON  0x02→OFF  0x03→TOGGLE  0x00→STATE                │

└─────────────────────────────────────────────────────────────┘
```

设计上有一条我很坚持的线：**「模型负责想做做什么，代码负责能不能做、做没做成」。** 后面所有坑，本质都是这条线被越过。



***

## 三、坑 1：工具不是越多越好，17 个工具就是 17 份注意力

我给 Agent 注册了 17 个工具：



```
skill\_list = \[

&#x20;   get\_current\_time, calculate, read\_file, list\_files, write\_file,

&#x20;   serial\_list\_ports, set\_test\_port, get\_test\_port,

&#x20;   list\_scripts, read\_script, run\_test, read\_result,

&#x20;   led\_on, led\_off, led\_toggle, led\_status, led\_blink,

]
```

看起来挺完整，但加了一个 `led_verdict(agree: bool)`（同意就亮、不同意就灭）之后，7B 直接**把&#x20;**`led_on`**&#x20;循环调用到递归上限**，最后回一句：



```
Sorry, need more steps to process this request.
```

把同一套 prompt 只留指示灯工具 → 正常；全量工具 + 极简 prompt → 正常；**全量工具 + 全量 prompt → 崩**。

### 定位方法：二分剔除，不要凭感觉改 prompt

我写了一个小脚本，把 prompt 按行切块，逐块剔除再跑同一句话，20 秒出结果：



```
完整                     调用=7 回答=Sorry, need more steps...

去 B11                  调用=1 回答=指示灯已打开。

去 B10                  调用=1 回答=指示灯已打开。

去 B9                   调用=1 回答=指示灯已成功点亮。

去 B8                   调用=0 回答=ledon        ← 反而退回「只答动作名」
```

**去掉任意一条就好，去掉 B8 反而更坏。** 结论很清楚：不是哪条规则「写错了」，是**密度超了**。

### 修法：三条规则压成一条，并且让代码接管判断



```
\# 原来三条（B9/B10/B11）→ 合并成一条

"B9. 只说明约定（如「亮代表同意、灭代表不同意」）时不要去开关灯；"

"要表态时只按结论调一次：同意就点亮、不同意就熄灭，同一轮不要又亮又灭。\n"
```

改完单轮测试：



```
HumanMessage   | 打开指示灯 | \[]

AIMessage      |  | \['led\_on({})']

ToolMessage    | \[已生效] COM5 · 点亮指示灯 · 板子应答：ON | \[]

AIMessage      | 指示灯已打开。 | \[]

总消息: 4
```

一次调用，干净收尾。

> 经验值：7B 级模型的 system prompt，
>
> **行为规则不要超过 10~12 条**
>
> ，每条只讲一件事。宁可把判断搬进代码，也不要在 prompt 里堆「如果… 那么…」。



***

## 四、坑 2：串口门禁 —— 把「能不能动硬件」从模型手里拿走

我一开始让模型自己决定「用哪个 COM 口」。结果它张口就来 `COM3`，板子明明插在 `COM5`。

现在改成三态硬闸，模型碰不到「放行」这个开关：



```
def \_port\_gate() -> str:

&#x20;   """返回空串=放行，返回文字=拒绝理由"""

&#x20;   port = confirmed\_port()                      # 只有 set\_test\_port 校验通过才写得进去

&#x20;   if not port:

&#x20;       return "\[拒绝] 还没有确认串口……没有串口就不要假装跑过。"

&#x20;   try:

&#x20;       ports = \_list\_ports\_raw()

&#x20;   except RuntimeError as e:

&#x20;       return f"\[拒绝] {e}"

&#x20;   if not any(d == port for d, \_ in ports):     # 口被拔了/驱动掉了

&#x20;       return f"\[拒绝] 先前确认的 {port} 现在不在本机端口列表里……请重新确认串口。"

&#x20;   return ""
```

三道拒绝分别是：**没确认过、确认过但口没了、枚举串口本身出错**。`run_test` 和所有指示灯动作进来第一件事就是过这道闸。

`set_test_port` 也只有一个出路 ——**本机真的枚举到了这个口**才写 `sandbox/test_port.json`：



```
hit = \[d for d, \_desc in ports if d.upper() == p]

if not hit:

&#x20;   avail = "、".join(f"{d}（{desc}）" for d, desc in ports)

&#x20;   return f"\[校验失败] 本机没有 {p}。当前可用：{avail}\n请让用户从这些口里选一个。"
```

效果：Agent 不会再「假设 COM3」，而是把端口列表甩给用户，让**人**做这个决定。硬件操作的第一责任人必须是人。



***

## 五、坑 3：字节值不能进 prompt—— 动作和协议要分离

指示灯协议就四个字节。我完全可以让模型自己拼 `0x01`，但那就等于把「会不会把板子刷成高频翻转」交给了概率。

所以协议写死在 `config.py`：



```
MOTOR\_CMD = {

&#x20;   "RUN":    {"byte": 0x01, "desc": "点亮指示灯（板载 LED 亮）", "expect": "ON"},

&#x20;   "STOP":   {"byte": 0x02, "desc": "熄灭指示灯（板载 LED 灭）", "expect": "OFF"},

&#x20;   "STATUS": {"byte": 0x00, "desc": "查询指示灯当前状态",     "expect": "STATE:"},

&#x20;   "TOGGLE": {"byte": 0x03, "desc": "翻转指示灯状态",         "expect": "TOGGLE:"},

}
```

模型能填的只有三样：**次数、周期、结束时留在哪个状态**，而且都有边界：



```
MAX\_TIMES = 50

MIN\_PERIOD\_MS, MAX\_PERIOD\_MS = 100, 2000

MAX\_TOTAL\_MS = 30\_000
```

越界一律拒绝，不猜用户意图 ——「闪 200 次、周期 10ms」这种请求直接顶回去，因为它会把板子刷成 20kHz。



***

## 六、点亮只是热身：循环闪烁才是「每半步都要证据」

单次亮灭，读完一个应答就完事。闪烁要难得多：**50 次 × 2 个半周期 = 100 个应答**，任何一个丢了，灯就会和话对不上。



```
for i in range(1, times + 1):

&#x20;   r\_on = \_cmd(ser, "RUN")

&#x20;   if not \_hit(r\_on, "ON"):

&#x20;       fail\_at = f"第 {i} 次点亮无应答（{r\_on!r}）"

&#x20;       break

&#x20;   on\_acks += 1

&#x20;   time.sleep(half)

&#x20;   r\_off = \_cmd(ser, "STOP")

&#x20;   if not \_hit(r\_off, "OFF"):

&#x20;       fail\_at = f"第 {i} 次熄灭无应答（{r\_off!r}）"

&#x20;       break

&#x20;   off\_acks += 1

&#x20;   time.sleep(half)
```

关键在 `finally` 里的收尾 ——**失败也要把灯摆到一个已知状态**：



```
finally:

&#x20;   target = before if final == "restore" and before else ("ON" if final == "on" else "OFF")

&#x20;   if fail\_at:

&#x20;       target = before or "OFF"          # 断了就退回闪之前的状态，绝不留在半亮不亮

&#x20;   try:

&#x20;       \_cmd(ser, "RUN" if target == "ON" else "STOP")

&#x20;   except Exception:

&#x20;       pass

&#x20;   ser.close()
```

返回给用户的是**证据**，不是形容词：



```
\[闪烁完成] COM5 · 50/50 次 · 周期 200ms · 实耗 10136ms

应答证据：点亮 ON 50 次 / 熄灭 OFF 50 次

结束状态：灭（已还原到闪烁前）
```

实测两组：`led_blink(5, 300)` 实耗 1514ms（理论 1500ms），`(2, 400, final=on)` 实耗 807ms（理论 800ms）。误差都在串口往返开销范围内。



***

## 七、最狠的一刀：模型可以「不听话」，但出口不能「不校验」

前面都是「让它别出错」，但 7B 一定会出错。所以我加了**三道代码级兜底**，全部在模型回答之后、返回用户之前执行。

### 第一道：演示数据不许冒充测量值



```
DEMO\_MARK = "这批数值不是真实测量"

def guard\_demo(answer, messages):

&#x20;   tool\_texts = \[str(m.content) for m in messages if m.\_\_class\_\_.\_\_name\_\_ == "ToolMessage"]

&#x20;   looks\_missing = not any(k in (answer or "") for k in ("演示", "未连接硬件", "模拟数据", "没有连接"))

&#x20;   if any(DEMO\_MARK in t for t in tool\_texts) and looks\_missing:

&#x20;       return ("⚠ 演示数据，未连接硬件（以下数值来自脚本内置演示值，不是真实测量）\n\n" + (answer or ""))

&#x20;   return answer
```

### 第二道：模型把「动作名」当答案时，代码替它执行

真实事故：`Agent回答：motor_start`，甚至编出一个根本不存在的 `motor_status`。



```
ACTION\_ALIASES = {

&#x20;   "motor\_start": "motor\_start", "led\_on": "motor\_start", "light\_on": "motor\_start",

&#x20;   "motor\_stop":  "motor\_stop",  "led\_off": "motor\_stop",  "light\_off": "motor\_stop",

&#x20;   "led\_status":  "led\_status",  "motor\_status": "led\_status", "light\_status": "led\_status",

}
```

判定条件很苛刻 ——**回答只由一个白名单名字构成、且本轮一次工具都没调**，才触发；模型编第四个名字不会被执行。

### 第三道：灯的实际状态必须等于它嘴里的结论

这是我花时间最多的一处。7B 在两个极端之间横跳：



| 极端 | 表现                            | 后果            |
| -- | ----------------------------- | ------------- |
| A  | 同一轮 `led_on` + `led_off` 演示一遍 | 灯灭了，回答却说「已点亮」 |
| B  | 一次都不调，直接说「已点亮」                | 灯没动，话是假的      |
| C  | 只表态不动灯，灯态和结论相反                | 「我不同意」，灯却亮着   |

统一兜底函数（节选）：



```
def \_expected\_led(user\_msg: str) -> str:

&#x20;   """从用户原话判断他要灯亮还是灭；判断不出就返回空串（不动手）"""

&#x20;   msg = user\_msg or ""

&#x20;   has\_off = any(w in msg for w in \_LED\_OFF\_WORDS)      # 不同意/关闭/熄灭…

&#x20;   clean = msg

&#x20;   for w in ("不同意", "不认可", "不赞成"):              # ← 这一行踩过坑，见下

&#x20;       clean = clean.replace(w, "")

&#x20;   has\_on = any(w in clean for w in \_LED\_ON\_WORDS)      # 同意/打开/点亮…

&#x20;   if has\_off and not has\_on:

&#x20;       return "off"

&#x20;   if has\_on and not has\_off:

&#x20;       return "on"

&#x20;   return ""
```

> **踩坑记录**
>
> ：
>
> `"不同意"`
>
>  里包含子串 
>
> `"同意"`
>
> ，一开始两个分支都命中，函数永远返回「模棱两可」，兜底一次都没触发。必须先剥掉否定词再判方向 ——
>
> **中文关键词匹配，永远先处理否定式**
>
> 。

兜底触发后做三件事：**执行、落盘、改写回答**：



```
if (missing or verdict) and not conflict:

&#x20;   verdict\_line = "我同意" if want == "on" else "我不同意"

&#x20;   return f"\x00{verdict\_line}。（已{word}指示灯，板子应答 {want.upper()}）"
```

用 `\x00` 前缀区分「整句替换」和「追加说明」，调用方一行搞定：



```
def apply\_led\_fix(answer, user\_msg, messages) -> str:

&#x20;   fix = normalize\_led\_turn(user\_msg, messages)

&#x20;   if not fix:

&#x20;       return answer

&#x20;   if fix.startswith("\x00"):

&#x20;       return fix\[1:]

&#x20;   return answer + fix
```

**实测（同一线程连说三句）：**



| 你说       | 模型自己调的工具 | 灯态  | 最终回答                   |
| -------- | -------- | --- | ---------------------- |
| 打开指示灯    | `led_on` | ON  | 指示灯已成功点亮               |
| 我不同意你的说法 | 无 → 兜底   | OFF | 我不同意。（已熄灭指示灯，板子应答 OFF） |
| 我认可你的说法  | 无 → 兜底   | ON  | 我同意。（已点亮指示灯，板子应答 ON）   |

这里有个很爽的副产品：**你可以用一盏灯跟模型「对话」**—— 它说是，灯亮；它说不是，灯灭。而且这个「说是 / 说不是」不是模型自觉，是代码核过的。



***

## 八、硬件侧：Blue Pill 的收尾工作

固件只有 240 行，但每个坑都够写一篇：



```
/\* 灯的四个状态迁移，唯一出口：状态变了，引脚才跟着变 \*/

static void Led\_Apply(LedState\_t st)

{

&#x20; g\_led\_state = st;

&#x20; /\* Blue Pill 板载 LED 接 PC13，低电平点亮 \*/

&#x20; HAL\_GPIO\_WritePin(GPIOC, GPIO\_PIN\_13,

&#x20;                   st == LED\_STATE\_ON ? GPIO\_PIN\_RESET : GPIO\_PIN\_SET);

}

static void Uart1\_Init(void)

{

&#x20; RCC->APB2ENR |= RCC\_APB2ENR\_USART1EN;

&#x20; USART1->CR1 = 0U;

&#x20; USART1->BRR = 0x0271U;                       /\* 72MHz / 115200 = 625 \*/

&#x20; USART1->CR1 = USART\_CR1\_UE | USART\_CR1\_TE | USART\_CR1\_RE;

}
```

**三个必记的坑：**



1. **板载 micro-USB 不能当串口用**。PA11/PA12 是 USB D-/D+，不是 USART。要么写 USB CDC（还得配 48MHz 时钟），要么外挂 CH340。我用 CH340。

2. **接线是交叉的**：PA9 (USART1\_TX, 30 脚) ↔ CH340 的 RX，PA10 (RX, 31 脚) ↔ CH340 的 TX，再共地。

3. **Keil 闪断的两个致命细节**：

* 器件被识别成通用 `ARMCM3` 时，`No Algorithm found for: 08000000H` → 放弃器件库，直接用**显式分散加载** `0x08000000/0x10000` + `0x20000000/0x5000`，并把 FLM 写**绝对路径**；

* 4 针排针上没有 NRST，`under Reset + HW RESET` 一定 `No target connected`，用普通 Connect + Full Chip Erase。

* 还有一个小陷阱：在 Options → Flash Download 页点「确定」，会**清空算法条目**—— 这个坑我踩了两次。

另外：**不要顺手把 PA13 当成 LED**，那是 SWDIO。接管它 = 把自己的下载线掐了。改用 PC13 板载灯，SWD 全程可用。



***

## 九、把它变成「软件」，而不是「一个 python 脚本」

很多人做到这里就停在终端里。我多做了一步：**双击就能用**。



* `web/chat.html` 自包含单页（无 CDN、内联 CSS/JS），浅米底 `#f4f2ee` + 墨绿 `#2f5d50`；

* `web/app_server.py` 用标准库 `ThreadingHTTPServer` 提供 `/api/status` 与 `/api/chat`，端口 `127.0.0.1:8765`，**只监听本机**；

* PyInstaller `--onedir --windowed` 打包，`BASE_DIR` 取 `sys.executable` 目录 —— 否则 `sandbox/`、`results/`、`log/` 全会落到临时解压目录，关掉就没了。



```
BASE\_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(\_\_file\_\_).parent
```

一个细节：打包后必须把 `测试脚本/` 和 `sandbox/test_port.json` **复制进 dist 目录**，否则门禁直接拒绝、脚本一个都跑不了。这属于「源码能跑、exe 不能跑」的经典断层。



***

## 十、踩坑总表（可以直接抄走）



| # | 现象                             | 真因             | 解法                   |
| - | ------------------------------ | -------------- | -------------------- |
| 1 | 7B 无限循环调 `led_on`              | prompt 规则密度过高  | 规则合并、单条只讲一件事         |
| 2 | 回答只写 `ledon` 不调用               | 误删了「状态必须真查询」那条 | 保留关键规则，用代码兜底         |
| 3 | 「不同意」被判成「同意」                   | 子串包含           | 先剥否定词再判方向            |
| 4 | 端口猜成 COM3                      | 模型有权做硬件决策      | 三态门禁 + 让人来选          |
| 5 | 灯灭了却说已点亮                       | 出口没有任何校验       | `apply_led_fix` 整句替换 |
| 6 | `No Algorithm found 08000000H` | 器件识别成 ARMCM3   | 显式分散加载 + FLM 绝对路径    |
| 7 | `No target connected`          | 4 针排针无 NRST    | 去掉 under Reset       |
| 8 | exe 跑起来门禁一直拒绝                  | 状态文件没进 dist    | 打包后同步 `sandbox/`     |



***

## 十一、跑起来（约 5 分钟）



```
\# 1. 起模型

ollama serve

ollama pull qwen2.5:7b-instruct-q4\_K\_M

\# 2. 依赖

py -m pip install langchain langchain-community langchain-ollama langgraph pyserial

\# 3. 跑

py main.py                    # 终端版

py web\app\_server.py          # 桌面版（浏览器自动打开 127.0.0.1:8765）
```

接上板子后，第一句话建议是：



```
你：我板子接在 COM5，确认一下串口

Agent：已确认 COM5（USB 串行设备）。现在可以执行测试脚本了。
```

然后 `打开指示灯` / `闪三下，快一点` / `我同意你的说法`（灯会亮）。



***

## 十二、写在最后

这项目最初只是毕设的一张架构图，但真正让我长本事的不是「跑通」，而是这几次 \*\*「模型说了，硬件没做」\*\* 的对峙。

我的三条结论，也想留给同样在做本地 Agent 的同学：



1. **小模型的价值不在「答得好」，而在「可控地干成一件小事」。** 7B 在 8GB 显存上跑 4bit 量化，只要边界收得够紧，它足够可靠。

2. **prompt 是软的，代码是硬的。** 凡是「错了会动硬件、错了会骗用户」的地方，一律搬到代码里做校验，别指望再补一句 prompt。

3. **每一次「它说做到了但其实没做」，都值得写成一条兜底规则。** 这些规则攒起来，就是你的 Agent 和别人 Agent 的差距。

下一步我打算把测试脚本执行层接上真实的继电器矩阵和针床，把「60 项 / 60 秒 / ±0.1% FS」这三个指标跑出真实数据；再把指示灯扩成「摩斯码 / 自定义节奏序列」，让灯能表达比「是 / 否」更多的东西。

如果你也在折腾「本地小模型 + 真实硬件」，欢迎在评论区聊聊你踩过的坑 —— 尤其是那种**它明明答应了却没动**的瞬间。



***

### 标签

`LangChain` `LangGraph` `Ollama` `STM32` `嵌入式` `AI Agent` `Python` `PyInstaller`

---

**完整源码与配套文档**：[github.com/W-jinyang/MHS-SimBoard-Arch](https://github.com/W-jinyang/MHS-SimBoard-Arch)

仓库里还有《使用说明书》《代码详解》《串口协议》等 7 份文档，以及可直接运行的全部代码。如果这个排障过程对你有启发，欢迎点个 Star ⭐，或在评论区聊聊你踩过的坑。