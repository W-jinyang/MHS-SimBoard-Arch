"""
Skill 3：文件型 —— 带路径白名单的读取 / 列出 / 写入

安全要点：
1. 读写分离：READ_DIRS 可读，WRITE_DIRS 仅 sandbox 可写
2. 所有路径先 resolve，再校验父级是否命中白名单，挡住 ../ 越权
3. 知识库目录（READ_DIRS 的第二个）只读，模型改不动你的资料

易用性要点（针对小模型的路径幻觉）：
4. 只给文件名（如 "知识库1.txt"）时，自动在每个可读目录下查找
5. 给的是目录且合法时，直接返回该目录的文件列表，而不是报错
"""
from pathlib import Path

from pydantic import Field
from langchain.tools import tool

from config import READ_DIRS, WRITE_DIRS
from skill_base import SkillInputBase, log

READ_ROOTS = [Path(d).resolve() for d in READ_DIRS]
WRITE_ROOTS = [Path(d).resolve() for d in WRITE_DIRS]

for _d in READ_ROOTS + WRITE_ROOTS:
    _d.mkdir(parents=True, exist_ok=True)

READ_ROOTS_TEXT = "、".join(str(r) for r in READ_ROOTS)
WRITE_ROOTS_TEXT = "、".join(str(r) for r in WRITE_ROOTS)


def _within(p: Path, roots: list[Path]) -> bool:
    """p 是否落在 roots 中任意一个目录内"""
    return any(p == r or r in p.parents for r in roots)


def _locate(raw: str, roots: list[Path]) -> tuple[Path | None, str]:
    """
    把用户/模型给的路径定位成真实路径。
    - 绝对路径：直接校验白名单
    - 只给文件名或相对路径：在每个白名单根下依次拼接查找
    返回 (路径, 错误说明)；路径为 None 时错误说明可直接返回给模型。
    """
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return None, "[工具错误] 路径为空"

    p = Path(text).expanduser()
    candidates = [p] if p.is_absolute() else [root / text for root in roots]

    allowed = [c for c in candidates if _within(c, roots)]
    if not allowed:
        return None, (
            f"[权限拒绝] 只能访问这些目录：{READ_ROOTS_TEXT}\n"
            f"提示：也可以只给文件名（例如 \"知识库1.txt\"），我会在这些目录里自动查找。"
        )

    for c in allowed:
        if c.exists():
            return c.resolve(), ""
    return allowed[0].resolve(), ""


def _dir_listing(p: Path) -> str:
    items = sorted(p.iterdir(), key=lambda x: x.name)
    if not items:
        return f"[目录为空] {p}"
    lines = [f"[目录内容] {p}"]
    for it in items:
        if it.is_dir():
            lines.append(f"<DIR>  {it.name}/")
        else:
            lines.append(f"{it.stat().st_size:>10} B  {it.name}")
    return "\n".join(lines)


# ---------- 读文件 ----------
class FileReadInput(SkillInputBase):
    file_path: str = Field(
        description=(
            f"文件路径。可以是完整路径（必须在这些目录内：{READ_ROOTS_TEXT}），"
            f"也可以只给文件名（如 \"知识库1.txt\"），程序会自动查找"
        )
    )
    max_chars: int = Field(default=2000, description="最多返回的字符数，默认2000，防止上下文爆炸")


@tool(args_schema=FileReadInput)
def read_file(file_path: str, max_chars: int = 2000) -> str:
    """
    读取本地文本文件（txt / md / py / json 等纯文本）。
    可以直接传文件名，也可以传完整路径；路径必须原样使用，不要自行删改。
    Args:
        file_path: 文件路径或文件名
        max_chars: 返回的最大字符数，默认2000
    """
    log.info(f"[Skill] read_file 被调用 -> {file_path}")
    p, err = _locate(file_path, READ_ROOTS)
    if p is None:
        return err

    if not p.exists():
        return (f"[工具错误] 文件不存在：{p}\n"
                f"已在这些目录里查找：{READ_ROOTS_TEXT}")

    # 给的是目录：不要报错，直接把内容列出来，方便模型下一步
    if p.is_dir():
        return _dir_listing(p) + "\n（这是目录不是文件；要读内容请再指定其中的文件名）"

    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "[工具错误] 该文件不是UTF-8纯文本，无法读取"
    except Exception as e:
        return f"[工具异常] 读取失败：{str(e)}"

    if len(text) > max_chars:
        return f"[文件内容，已截断前{max_chars}字符] 来源: {p}\n{text[:max_chars]}"
    return f"[文件内容] 来源: {p}\n{text}"


# ---------- 列目录 ----------
class ListFilesInput(SkillInputBase):
    dir_path: str = Field(default="", description="要列出的目录；留空则列出所有可读目录")


@tool(args_schema=ListFilesInput)
def list_files(dir_path: str = "") -> str:
    """
    列出目录下的文件名和大小（只列一层，不递归）。
    不传参数时会把所有可读目录（sandbox 与知识库）都列一遍，先调这个能知道有哪些文件。
    Args:
        dir_path: 目录路径；留空则列出全部可读目录
    """
    log.info(f"[Skill] list_files 被调用 -> {dir_path or '(全部可读目录)'}")

    if not dir_path.strip():
        blocks = []
        for root in READ_ROOTS:
            blocks.append(_dir_listing(root) if root.exists() else f"[目录不存在] {root}")
        return "[可读目录]\n" + "\n\n".join(blocks)

    p, err = _locate(dir_path, READ_ROOTS)
    if p is None:
        return err
    if not p.exists():
        return f"[工具错误] 目录不存在：{p}"
    if not p.is_dir():
        return "[工具错误] 不是目录"
    return _dir_listing(p)


# ---------- 写文件 ----------
class FileWriteInput(SkillInputBase):
    file_path: str = Field(description=f"要写入的文件路径，只允许写这些目录：{WRITE_ROOTS_TEXT}")
    content: str = Field(description="要写入的文本内容，会覆盖原文件")
    append: bool = Field(default=False, description="True=追加到文件末尾，False=覆盖写入")


@tool(args_schema=FileWriteInput)
def write_file(file_path: str, content: str, append: bool = False) -> str:
    """
    把文本写入 sandbox 目录下的文件（可覆盖或追加）。
    用户要求保存结果、写报告、记录内容到文件时调用。
    注意：知识库目录是只读保护区，不能写入。
    Args:
        file_path: 目标文件路径
        content: 写入的文本内容
        append: 是否追加，默认False表示覆盖
    """
    log.info(f"[Skill] write_file 被调用 -> {file_path} (append={append})")
    p, err = _locate(file_path, WRITE_ROOTS)
    if p is None:
        return f"[权限拒绝] 只能写入这些目录下的文件：{WRITE_ROOTS_TEXT}（知识库是只读保护区）"
    if p.is_dir():
        return "[工具错误] 目标是一个目录"

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with open(p, mode, encoding="utf-8") as f:
            f.write(content)
        return f"[写入成功] {p}（{len(content)} 字符，{'追加' if append else '覆盖'}）"
    except Exception as e:
        return f"[工具异常] 写入失败：{str(e)}"
