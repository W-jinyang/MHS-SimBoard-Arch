"""
Skill 2：多参数型 —— Pydantic 强校验的四种运算计算器
"""
from pydantic import Field
from langchain.tools import tool

from skill_base import SkillInputBase, log


class CalcInput(SkillInputBase):
    """计算器入参，Field 的 description 会传给 LLM，帮助它正确传参"""
    a: float = Field(description="第一个运算数字")
    b: float = Field(description="第二个运算数字")
    op: str = Field(description="运算符，只能是 + - * / 其中之一")


@tool(args_schema=CalcInput)
def calculate(a: float, b: float, op: str) -> str:
    """
    四则运算计算器。用户需要做加减乘除、算数值时调用。
    Args:
        a: 第一个数字
        b: 第二个数字
        op: 运算符，只能是 + - * / 其中之一
    """
    log.info(f"[Skill] calculate 被调用 -> {a} {op} {b}")
    try:
        if op == "+":
            res = a + b
        elif op == "-":
            res = a - b
        elif op == "*":
            res = a * b
        elif op == "/":
            if b == 0:
                return "[工具错误] 除数不能为0"
            res = a / b
        else:
            return "[工具错误] 不支持该运算符，仅支持 + - * /"
        return f"[计算结果] {a} {op} {b} = {res}"
    except Exception as e:
        return f"[工具异常] {str(e)}"
