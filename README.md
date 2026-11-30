# 本地 Ollama Agent 框架

## 目录结构
```
agent.py/
├── config.py            # 全局配置：模型名、Ollama地址、迭代上限、文件白名单
├── skill_base.py        # Skill入参基类 + 日志
├── graph.py             # Agent编排：LLM + 所有Skill + 会话记忆
├── main.py              # 入口：交互式命令行
├── skills/
│   ├── __init__.py      # Skill统一注册处（新增Skill改这里）
│   ├── time_skill.py    # 示例：无参数Skill
│   ├── calc_skill.py    # 示例：Pydantic多参数Skill
│   └── file_skill.py    # 示例：带路径白名单的文件读写Skill
├── log/                 # 每次运行一个日志文件，文件名=启动时间
└── sandbox/             # 文件Skill唯一允许访问的目录
```

## 使用步骤
1. 装依赖
```powershell
py -m pip install -r requirements.txt
```
2. 拉模型（只做一次）
```powershell
ollama pull qwen2.5:7b-instruct-q4_K_M
```
3. 确认 Ollama 服务在跑
```powershell
ollama list
```
4. 运行
```powershell
py main.py
```

## 新增一个 Skill 的三步
1. 在 `skills/` 下新建文件，用 `@tool` 装饰函数，docstring 写清楚「什么时候用、参数是什么」
2. 在 `skills/__init__.py` 里 import 并加入 `skill_list`
3. 重启 main.py（或热重载）

## 安全提醒
- `file_skill` 的路径白名单是最后一道防线，不要删
- 不要写 shell 执行类 Skill，容易被注入
- `MAX_ITERATIONS` 控制死循环，别调太大
