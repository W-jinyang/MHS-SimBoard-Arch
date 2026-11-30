# -*- coding: utf-8 -*-
import json
from pathlib import Path

import config
print("LED_STATE_FILE =", config.LED_STATE_FILE)
print("exists =", Path(config.LED_STATE_FILE).exists())

from graph import _current_led_state
print("当前灯状态:", _current_led_state())
