# -*- coding: utf-8 -*-
"""在 main.c 的 USER CODE BEGIN 3 段里插入串口协议处理。"""
from pathlib import Path

F = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py\agent_demo\Core\Src\main.c")
s = F.read_text(encoding="utf-8")

anchor = "    /* USER CODE BEGIN 3 */\n"
assert s.count(anchor) == 1, "锚点数量不对"

lines = [
    '    /* USER CODE BEGIN 3 */',
    '    /* 0x01 转动 / 0x02 停止（与 Agent 的 config.MOTOR_CMD 一致），其它字节原样回显 */',
    '    if ((USART1->SR & USART_SR_RXNE) != 0U)',
    '    {',
    '      uint8_t c = (uint8_t)(USART1->DR & 0xFFU);',
    '      if (c == 0x01U)',
    '      {',
    '        HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, GPIO_PIN_RESET);',
    '        Uart1_Send("MOTOR ON" "\\r\\n");',
    '      }',
    '      else if (c == 0x02U)',
    '      {',
    '        HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, GPIO_PIN_SET);',
    '        Uart1_Send("MOTOR OFF" "\\r\\n");',
    '      }',
    '      else',
    '      {',
    '        Uart1_SendByte(c);',
    '      }',
    '    }',
    '',
]
block = "\n".join(lines)
s = s.replace(anchor, block, 1)
F.write_text(s, encoding="utf-8")
print("已插入协议处理段")
