"""
Skill 1：无参数型 —— 获取当前时间
"""
import time
from langchain.tools import tool

from skill_base import log


@tool
def get_current_time() -> str:
    """
    获取本机当前系统时间。
    适用场景：用户询问现在几点、今天几号、当前时间。
    返回格式：YYYY-MM-DD HH:MM:SS
    """
    log.info("[Skill] get_current_time 被调用")
    return time.strftime("%Y-%m-%d %H:%M:%S")
