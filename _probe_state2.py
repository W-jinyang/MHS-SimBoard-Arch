# -*- coding: utf-8 -*-
import json, traceback
from pathlib import Path
import config

p = config.LED_STATE_FILE
try:
    raw = Path(p).read_text(encoding="utf-8")
    print("RAW=", repr(raw))
    print("state=", json.loads(raw).get("state"))
except Exception:
    traceback.print_exc()

import inspect, graph
print(inspect.getsource(graph._current_led_state))
