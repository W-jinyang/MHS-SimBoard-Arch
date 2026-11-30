"""
Skill 基础设施：入参Schema基类 + 统一日志
所有 Skill 的 Pydantic 入参模型都继承 SkillInputBase

日志策略：每次运行（每个 Python 进程）在 log/ 下生成一个独立文件，
文件名 = 进程启动时间，例如 log\2026-11-28_16-25-03.log
"""
import logging
import os
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from config import LOG_DIR, LOG_LEVEL, LOG_TO_FILE


class SkillInputBase(BaseModel):
    """所有 Skill 入参模型的基类"""
    pass


# 本进程的启动时刻（模块导入时就固定，全进程唯一）
RUN_STARTED_AT = datetime.now()


def _build_log_path() -> Path:
    """按启动时间生成本次运行的日志文件路径，同秒重名则自动加 _2、_3"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    base = RUN_STARTED_AT.strftime("%Y-%m-%d_%H-%M-%S")
    path = LOG_DIR / f"{base}.log"
    n = 2
    while path.exists():
        path = LOG_DIR / f"{base}_{n}.log"
        n += 1
    return path


CURRENT_LOG_FILE: Path | None = _build_log_path() if LOG_TO_FILE else None


def get_logger(name: str = "agent") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger                    # 已初始化，直接复用，避免重复挂 handler

    logger.setLevel(getattr(logging, str(LOG_LEVEL).upper(), logging.INFO))
    logger.propagate = False             # 不向上传播，防止被 root logger 重复输出

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    if LOG_TO_FILE and CURRENT_LOG_FILE is not None:
        # delay=True：直到第一条日志才真正创建文件，空跑不会留下一堆空日志
        fh = logging.FileHandler(CURRENT_LOG_FILE, encoding="utf-8", delay=True)
        fh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.info(
            "==== RUN START %s | pid=%d | log=%s ====",
            RUN_STARTED_AT.strftime("%Y-%m-%d %H:%M:%S"),
            os.getpid(),
            CURRENT_LOG_FILE.name,
        )

    return logger


log = get_logger()
