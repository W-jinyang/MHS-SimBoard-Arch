/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file    mhs_port.h
  * @brief   MHS-Lite 传输层：串口 + 帧状态机。只管「把字节变成一帧」，不懂业务。
  *
  *   分层关系：
  *      main.c      初始化后只调 mhs_port_poll() / mhs_app_poll()
  *      mhs_port.c  帧层：收字节 -> 组帧 -> CRC16 -> 交给 mhs_app_on_frame()
  *      mhs_app.c   业务层：PROBE / GET_DESC / READ / WRITE / 旧协议
  *
  *   这一层唯一对外承诺：给进来的字节流，还原成一帧一帧完整的、CRC 正确的报文。
  *   坏帧、半帧、粘包全部在这一层吃掉，业务层永远不会看到半个帧。
  ******************************************************************************
  */
/* USER CODE END Header */

#ifndef __MHS_PORT_H__
#define __MHS_PORT_H__

#include <stdint.h>

/* ---- 帧参数 ---- */
#define MHS_HEAD              0x7EU                              /* 帧起始字节，也是重同步的锚点 */
#define MHS_MAX_PAYLOAD       288U                               /* 单帧 payload 上限：
                                                                    GET_DESC 最大 8+256=264，
                                                                    留 24 字节余量 */
#define MHS_MAX_FRAME         (5U + MHS_MAX_PAYLOAD + 2U)         /* 整帧最大：HEAD+CMD+SEQ+LEN(2)+payload+CRC(2) */
#define MHS_RX_TIMEOUT_MS     100U                               /* 半帧超时：超过就丢弃重来 */

/* ---- 帧错误来源（交给业务层点灯 / 计数 / 决定要不要回帧） ---- */
#define MHS_ERR_SRC_CRC       1U    /* CRC 校验不过：帧完整但内容坏了 */
#define MHS_ERR_SRC_LEN       2U    /* LEN 字段超过上限：帧根本不合法 */
#define MHS_ERR_SRC_TIMEOUT   3U    /* 半帧超时：字节流断了 */

/* ---- 初始化与轮询 ---- */
void    mhs_port_init(void);            /* 开 USART1（裸机寄存器），复位状态机 */
void    mhs_port_poll(void);            /* 主循环里每圈调一次：收字节、组帧、超时重同步 */

/* ---- 发送 ---- */
uint8_t mhs_port_send(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len);
/* 组帧发送（自动补 HEAD 和 CRC16）。
 * 返回 0 = 参数非法被拒（len 超上限），1 = 已发送。
 * 全工程只有这一个入口能发「协议帧」，想加抓包日志也只改这里 */

void mhs_port_write_raw(const uint8_t *p, uint16_t n);
/* 裸发原始字节，不走帧格式。只给两类东西用：上电的 "READY"、旧协议的 "ON\r\n" */

/* ---- 工具 ---- */
uint16_t mhs_port_crc16(const uint8_t *p, uint16_t n);
/* CRC16-CCITT-FALSE：poly 0x1021 / init 0xFFFF / 不反射 / 无 xorout。
 * 自检向量 crc16("123456789",9) == 0x29B1，上电会跑一次 */

/* ---- 以下三个由 mhs_app.c 实现，port 层只负责在合适的时机回调 ----
 * 这么做的意义：port 层不知道「命令」「参数」「灯」这些概念，
 * 换一个协议（Modbus / 自定义二进制）只需要重写 port 层，业务层一行不动 */
void mhs_app_on_frame(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len);
/* 收到一帧完整且 CRC 正确的帧 */

void mhs_app_on_frame_error(uint8_t seq, uint8_t source);
/* 收到坏帧（source 见 MHS_ERR_SRC_*）。seq 可能是垃圾值，仅供参考 */

void mhs_app_on_stray_byte(uint8_t b);
/* 游离字节：当前不在收帧中间，收到的却不是 0x7E。
 * 这是留给旧单字节协议的活口，业务层据此兼容 0x01/0x02/0x00/0x03 */

#endif /* __MHS_PORT_H__ */
