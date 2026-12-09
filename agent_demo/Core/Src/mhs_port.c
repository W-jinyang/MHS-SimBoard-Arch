/**
  ******************************************************************************
  * @file    mhs_port.c
  * @brief   MHS-Lite 传输层实现：HAL 库串口 + 收帧状态机
  *
  *  全部使用 HAL 库，不直接碰寄存器：
  *    HAL_UART_Init()          -> 配波特率、数据位、停止位（内部会回调 HAL_UART_MspInit 开时钟配引脚）
  *    HAL_UART_Transmit()      -> 阻塞发送一串字节
  *    HAL_UART_Receive(...,0)  -> 轮询收一个字节，超时 0 表示「没数据立刻返回」
  *    HAL_GetTick()            -> 毫秒计时，用于半帧超时
  *
  *  收帧状态机（三态，任何一帧都必须走完 0 -> 1 -> 2 再回到 0）：
  *
  *     RX_WAIT_HEAD --收到0x7E--> RX_HEADER --收满5字节头--> RX_PAYLOAD
  *          ^                        |                          |
  *          |                     LEN超限                   收满整帧
  *          +------------------------+--------------------------+
  *                              （或 100ms 半帧超时）
  *
  *  为什么必须有超时：如果主机发到一半断了（拔线、程序崩），
  *  状态机会永远卡在 RX_PAYLOAD，后面所有正常的帧都会被当成「上一帧的剩余部分」吃掉。
  *  超时重同步是「坏帧之后还能恢复」的唯一保证。
  ******************************************************************************
  */

#include "main.h"
#include "mhs_port.h"
#include "mhs_app.h"
#include <string.h>

/* ---- 收帧状态机的三个状态 ---- */
#define RX_WAIT_HEAD   0U    /* 等 0x7E；非 0x7E 的字节交给 legacy */
#define RX_HEADER      1U    /* 已拿到 HEAD，正在凑 CMD+SEQ+LEN(2) */
#define RX_PAYLOAD     2U    /* 头齐了，正按 LEN 收 payload + CRC */

/* ---- 串口句柄：HAL 的所有串口 API 都要它 ---- */
UART_HandleTypeDef huart1;

/* ---- 收：静态区，别压栈（栈只有 1KB） ---- */
static uint8_t  g_rx[MHS_MAX_FRAME];
static uint16_t g_rx_len;       /* 已收进 g_rx 的字节数 */
static uint16_t g_rx_expect;    /* 本帧总共该收多少字节 */
static uint8_t  g_rx_state;     /* 当前在状态机哪一格 */
static uint32_t g_rx_t0;        /* 本帧第一个字节到达的 tick，用于半帧超时 */

/* ---- 发：静态区，大小与最大帧一致，从根上杜绝越界 ---- */
static uint8_t  g_tx[MHS_MAX_FRAME];

/* 内部函数 */
static void MX_USART1_UART_Init(void);

/* ==========================================================================
 *  CRC16-CCITT-FALSE
 * ========================================================================== */
uint16_t mhs_port_crc16(const uint8_t *p, uint16_t n)
{
  uint16_t crc = 0xFFFFU;
  uint8_t  i;

  while (n-- != 0U)
  {
    crc ^= (uint16_t)((uint16_t)(*p++) << 8);
    for (i = 0U; i < 8U; i++)
    {
      if ((crc & 0x8000U) != 0U)
      {
        crc = (uint16_t)((uint16_t)(crc << 1) ^ 0x1021U);
      }
      else
      {
        crc = (uint16_t)(crc << 1);
      }
    }
  }
  return crc;
}

/* ==========================================================================
 *  MSP：HAL_UART_Init() 内部会回调这个函数，负责「开时钟 + 配引脚」
 *  这是 CubeMX 生成的工程里通常放在 stm32f1xx_hal_msp.c 的内容，
 *  本工程原来是空白的，所以在这里补上。
 *
 *  注意：以后如果用 CubeMX 重新生成代码，它会在 hal_msp.c 里也生成一份
 *  HAL_UART_MspInit，那时必须把这里的删掉，否则重复定义链接报错。
 * ========================================================================== */
void HAL_UART_MspInit(UART_HandleTypeDef *uartHandle)
{
  GPIO_InitTypeDef GPIO_InitStruct = {0};

  if (uartHandle->Instance == USART1)
  {
    /* 开 USART1 和 GPIOA 的时钟（HAL 宏，不直接写 RCC 寄存器） */
    __HAL_RCC_USART1_CLK_ENABLE();
    __HAL_RCC_GPIOA_CLK_ENABLE();

    /* PA9 = USART1_TX，复用推挽输出 */
    GPIO_InitStruct.Pin   = GPIO_PIN_9;
    GPIO_InitStruct.Mode  = GPIO_MODE_AF_PP;
    GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_HIGH;
    HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

    /* PA10 = USART1_RX，浮空输入 */
    GPIO_InitStruct.Pin  = GPIO_PIN_10;
    GPIO_InitStruct.Mode = GPIO_MODE_INPUT;
    GPIO_InitStruct.Pull = GPIO_NOPULL;
    HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);
  }
}

/* ==========================================================================
 *  USART1 初始化：115200 8N1
 *  句柄里只填参数，具体硬件配置由 HAL_UART_Init 内部完成，
 *  它会自己去算分频（72MHz / 115200），不用我们手写 BRR 了。
 * ========================================================================== */
static void MX_USART1_UART_Init(void)
{
  huart1.Instance          = USART1;
  huart1.Init.BaudRate     = 115200U;
  huart1.Init.WordLength   = UART_WORDLENGTH_8B;
  huart1.Init.StopBits     = UART_STOPBITS_1;
  huart1.Init.Parity       = UART_PARITY_NONE;
  huart1.Init.Mode         = UART_MODE_TX_RX;
  huart1.Init.HwFlowCtl    = UART_HWCONTROL_NONE;
  huart1.Init.OverSampling = UART_OVERSAMPLING_16;

  if (HAL_UART_Init(&huart1) != HAL_OK)
  {
    Error_Handler();
  }
}

void mhs_port_init(void)
{
  MX_USART1_UART_Init();     /* 里面会回调 HAL_UART_MspInit 开时钟配引脚 */

  g_rx_state  = RX_WAIT_HEAD;
  g_rx_len    = 0U;
  g_rx_expect = 0U;
  g_rx_t0     = 0U;
}

void mhs_port_write_raw(const uint8_t *p, uint16_t n)
{
  /* 阻塞发送，100ms 超时。一帧最多约 24ms，够用。
   * 这里必须强转掉 const：HAL 的签名是 uint8_t*（它不会改内容） */
  (void)HAL_UART_Transmit(&huart1, (uint8_t *)p, n, 100U);
}

uint8_t mhs_port_send(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint16_t n = 0U;
  uint16_t crc;

  /* 越界挡在门口：调用方传错长度也只会「发不出去」，不会踩坏别的变量 */
  if (len > MHS_MAX_PAYLOAD)
  {
    return 0U;
  }

  g_tx[n++] = MHS_HEAD;
  g_tx[n++] = cmd;
  g_tx[n++] = seq;
  g_tx[n++] = (uint8_t)(len & 0xFFU);
  g_tx[n++] = (uint8_t)((len >> 8) & 0xFFU);
  if ((len > 0U) && (pl != 0))
  {
    memcpy(&g_tx[n], pl, len);
    n = (uint16_t)(n + len);
  }
  crc = mhs_port_crc16(&g_tx[1], (uint16_t)(4U + len));   /* 覆盖 CMD..PAYLOAD，不含 HEAD */
  g_tx[n++] = (uint8_t)(crc & 0xFFU);
  g_tx[n++] = (uint8_t)((crc >> 8) & 0xFFU);

  mhs_port_write_raw(g_tx, n);
  return 1U;
}

/* ==========================================================================
 *  收帧状态机
 * ========================================================================== */
static void rx_byte(uint8_t b, uint32_t now)
{
  uint16_t len;

  /* ---- 状态 0：等 HEAD ---- */
  if (g_rx_state == RX_WAIT_HEAD)
  {
    if (b == MHS_HEAD)
    {
      g_rx[0]     = b;
      g_rx_len    = 1U;
      g_rx_state  = RX_HEADER;
      g_rx_t0     = now;
      g_rx_expect = 5U;                  /* HEAD + CMD + SEQ + LEN(2) */
    }
    else
    {
      mhs_app_on_stray_byte(b);          /* 不是 0x7E，交给旧协议 */
    }
    return;
  }

  /* 防御：缓冲满了还没凑齐一帧，说明状态乱了，丢弃重来 */
  if (g_rx_len >= (uint16_t)sizeof(g_rx))
  {
    g_rx_state = RX_WAIT_HEAD;
    g_rx_len   = 0U;
    mhs_app_on_frame_error(0U, MHS_ERR_SRC_LEN);
    return;
  }
  g_rx[g_rx_len++] = b;

  /* ---- 状态 1：凑满 5 字节头，解析 LEN ---- */
  if (g_rx_state == RX_HEADER)
  {
    if (g_rx_len < 5U)
    {
      return;
    }
    len = (uint16_t)g_rx[3] | (uint16_t)((uint16_t)g_rx[4] << 8);
    if (len > MHS_MAX_PAYLOAD)
    {
      g_rx_state = RX_WAIT_HEAD;
      g_rx_len   = 0U;
      mhs_app_on_frame_error(0U, MHS_ERR_SRC_LEN);
      return;
    }
    g_rx_expect = (uint16_t)(5U + len + 2U);
    g_rx_state  = RX_PAYLOAD;
  }

  /* ---- 状态 2：收满整帧 -> 校验 -> 上交 ---- */
  if (g_rx_len >= g_rx_expect)
  {
    uint8_t  cmd    = g_rx[1];
    uint8_t  seq    = g_rx[2];
    uint16_t pl_len = (uint16_t)g_rx[3] | (uint16_t)((uint16_t)g_rx[4] << 8);
    uint16_t crc_rx = (uint16_t)g_rx[5U + pl_len] | (uint16_t)((uint16_t)g_rx[6U + pl_len] << 8);
    uint16_t crc_ok = mhs_port_crc16(&g_rx[1], (uint16_t)(4U + pl_len));

    g_rx_state = RX_WAIT_HEAD;
    g_rx_len   = 0U;

    if (crc_ok != crc_rx)
    {
      mhs_app_on_frame_error(seq, MHS_ERR_SRC_CRC);
      return;
    }
    mhs_app_on_frame(cmd, seq, &g_rx[5], pl_len);
  }
}

void mhs_port_poll(void)
{
  uint32_t now = HAL_GetTick();
  uint8_t  b   = 0U;
  uint8_t  k   = 0U;

  /* 轮询收字节：HAL_UART_Receive 的超时参数给 0，
   * 意思是「没有数据就立刻返回 HAL_TIMEOUT」，不会卡住主循环。
   * 一次最多吃 16 字节，剩下的下一圈再收。 */
  while ((k < 16U) && (HAL_UART_Receive(&huart1, &b, 1U, 0U) == HAL_OK))
  {
    rx_byte(b, now);
    k++;
  }

  /* 半帧超时：丢弃已收的半截，重新找 0x7E。这是「坏帧之后能恢复」的关键 */
  if ((g_rx_state != RX_WAIT_HEAD) &&
      ((uint32_t)(now - g_rx_t0) > MHS_RX_TIMEOUT_MS))
  {
    g_rx_state = RX_WAIT_HEAD;
    g_rx_len   = 0U;
    mhs_app_on_frame_error(0U, MHS_ERR_SRC_TIMEOUT);
  }
}
