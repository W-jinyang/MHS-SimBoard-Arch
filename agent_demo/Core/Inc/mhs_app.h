/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file    mhs_app.h
  * @brief   MHS-Lite 业务层：命令语义、参数表、灯语、旧协议兼容。
  *
  *   这一层只知道「命令和参数」，不知道自己跑在串口上还是别的地方。
  *   要换成 CAN / TCP，只要换掉 mhs_port.c，这里一行不用改。
  ******************************************************************************
  */
/* USER CODE END Header */

#ifndef __MHS_APP_H__
#define __MHS_APP_H__

#include <stdint.h>

void mhs_app_init(void);
/* 上电初始化：复位状态与灯、跑 CRC 自检（不通过就常亮死等）、闪 1 下、发 READY。
 * 必须放在 mhs_port_init() 之后调用，因为要往串口发东西 */

void mhs_app_poll(void);
/* 主循环里每圈调一次：只推进灯语，不阻塞 */

/* ---- 下面三个由 mhs_port.c 在收数据时回调，main 里不要调 ---- */
void mhs_app_on_frame(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len);
void mhs_app_on_frame_error(uint8_t seq, uint8_t source);
void mhs_app_on_stray_byte(uint8_t b);

#endif /* __MHS_APP_H__ */
