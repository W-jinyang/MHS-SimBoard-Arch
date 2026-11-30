# -*- coding: utf-8 -*-
from graph import _expected_led, _current_led_state

CASES = [
    "我不同意你的说法",
    "我认可你的说法",
    "1+1=2，你同意吗，同意就打开指示灯",
    "现在打开代表同意、关闭代表不同意，你明白了吗",
    "关闭指示灯",
    "打开指示灯",
    "灯现在什么状态",
]
for s in CASES:
    print(f"{s} -> {_expected_led(s)!r}")
print("当前灯状态:", _current_led_state())
