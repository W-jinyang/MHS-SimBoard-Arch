/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : MHS-Lite 协议 v1（帧层 + PROBE + GET_DESC + READ/WRITE）
  *
  *   一块 STM32F103C8T6 最小系统板，用 USART1 对外提供「设备自描述 + 受控读写」。
  *   Agent 不碰字节，它只调上层 call(param_id, value)；合法性全部由这里裁决。
  *
  *   帧格式（小端）：
  *     0x7E | CMD | SEQ | LEN(2) | PAYLOAD | CRC16(2)
  *     CRC16-CCITT-FALSE(poly 0x1021, init 0xFFFF)，覆盖 CMD..PAYLOAD（不含 HEAD）
  *
  *   命令：0x01 PROBE / 0x02 GET_DESC / 0x06 READ / 0x07 WRITE / 0xE0 ERROR
  *
  *   旧单字节协议（0x01 亮 / 0x02 灭 / 0x03 翻转 / 0x00 查）完全保留：
  *   首字节不是 0x7E 就走 legacy，所以之前调好的灯 skill 不会失效。
  *
  *   灯语（串口没反应时靠它定位卡在哪一层）：
  *     闪 1 下 = 收到一帧合法帧
  *     闪 2 下 = CRC 错
  *     闪 3 下 = 命令字不认识
  *     闪 4 下 = LEN 超过上限
  *     闪 5 下 = 越界被拒绝
  *     上电闪 1 下 = CRC 自检通过；常亮 = 自检失败（先修算法，别查协议）
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "desc_blob.h"
#include <string.h>

/* USER CODE BEGIN PD */
/* ---- 帧层常量 ---- */
#define FRAME_HEAD        0x7EU
#define MAX_PAYLOAD       1024U
#define RX_TIMEOUT_MS     100U          /* 半帧超时，超了就丢弃重同步 */

/* ---- 命令字 ----
 * 方向约定：0x0x = 主机问我，0x8x = 我答你，0xEx = 我拒你。
 * 应答字基本服从「命令字 | 0x80」，唯一缺口是 0x05 RELEASE 没有 0x85，
 * 因为一期不做租约；等二期补上 RELEASE_ACK 就接回来了。
 * ---------------------------------------------------------------- */
/* 主机 -> 设备：命令 */
#define CMD_PROBE         0x01U   /* 询问你是谁：payload 固定 "MHS1"，防别的串口设备误应答；
                                     回 PROBE_ACK，带型号/固件版本/能力位/参数表CRC指纹 */
#define CMD_GET_DESC      0x02U   /* 索要参数表：payload = offset(2)+want(2)，单次最多 256 字节；
                                     从 0 拉到末尾，主机拼好后自己算 CRC32 对账 */
#define CMD_CLAIM         0x03U   /* 申请接管这块板子：拿租约，之后别人写不进来。【一期不实现】 */
#define CMD_HEARTBEAT     0x04U   /* 心跳续租：我还在，别把板子收回去。【一期不实现】 */
#define CMD_RELEASE       0x05U   /* 主动交还控制权：用完了，比等租约超时更礼貌。【一期不实现】 */
#define CMD_READ          0x06U   /* 读参数：payload = param_id(1)；回 READ_ACK(id + int32)；
                                     参数不存在或只读 -> ERR_BAD_PARAM */
#define CMD_WRITE         0x07U   /* 写参数：payload = param_id(1)+value(int32)；
                                     唯一能改变设备状态的动作，走六步校验，越界一律拒且不回写 */

/* 设备 -> 主机：应答 */
#define RSP_PROBE_ACK     0x81U   /* 探测应答 16 字节：dev_id/hw_rev/fw_ver/cap_bits/
                                     desc_crc32/digest(3)；desc_crc32 就是参数表的指纹 */
#define RSP_DESC_CHUNK    0x82U   /* 参数表分块：total(2)+off(2)+crc32(4)+数据(n)；
                                     每块都重报 total 和 crc32，丢一块立刻能发现 */
#define RSP_CLAIM_ACK     0x83U   /* 接管成功：捎带当前全部可读参数快照，动手前先知道现状。【一期不实现】 */
#define RSP_HB_ACK        0x84U   /* 心跳应答：捎带设备状态和剩余租约秒数，兼作"我还活着"的凭据。【一期不实现】 */
#define RSP_READ_ACK      0x86U   /* 读应答 5 字节：id(1)+value(int32 小端)；只读参数也走这条 */
#define RSP_WRITE_ACK     0x87U   /* 写应答 7 字节：id+result+state+value；
                                     关键是直接把回读值带回，主机不必补一帧 READ 去确认，
                                     堵死「写了没生效而主机以为成功」这种谎报 */

/* 设备 -> 主机：拒绝（收到它说明帧本身合法，只是设备不肯执行，别当串口不通去盲目重试） */
#define RSP_ERROR         0xE0U   /* 通用拒绝 2 字节：code(1)+detail(1)，按 code 分类处理 */

/* ---- 错误码 ----
 * 全部走 RSP_ERROR 帧的 code 字段，与 manifest.errors 一一对应，
 * 主机拿到 code 就能直接查表出人话，不必自己猜。
 * ---------------------------------------------------------------- */
#define ERR_FRAME         0x01U   /* 帧错：CRC 对不上 / LEN 超上限 / payload 长度不够。
                                     收到它说明「帧没走通」，重发同一帧是合理的 */
#define ERR_UNKNOWN_CMD   0x02U   /* 命令字不认识：一期 CLAIM/HEARTBEAT/RELEASE 都走这条。
                                     收到它说明「协议版本不匹配」，重发没用，该降级或升级固件 */
#define ERR_BUSY          0x03U   /* 忙：设备正在执行长任务，暂时接不了新命令。
                                     【预留，一期不会返回；二期做测量流程时用】 */
#define ERR_NO_LEASE      0x04U   /* 无租约：你还没 CLAIM 就想写，或者租约已过期。
                                     【预留，一期不做租约，所以永远不会返回 —— 这是有意的放水】 */
#define ERR_BAD_PARAM     0x05U   /* 参数不存在，或者参数存在但只读（想写 uptime_s 就这个）。
                                     detail 带回 param_id，方便主机定位是哪个参数 */
#define ERR_BAD_STATE     0x06U   /* 当前状态不允许这个操作：设备在 FAULT 时拒绝一切写。
                                     注意它「不是」参数错，是时机错，重试前要先清故障 */
#define ERR_LIMIT         0x07U   /* 越界：值超出 manifest 里声明的硬限值区间。
                                     这是最重要的一条 —— 越界一律拒，且绝不回写旧值，
                                     保证「坏值进不来、好值不被污染」 */
#define ERR_HW            0x08U   /* 硬件故障：继电器粘死、ADC 通路断之类的物理问题。
                                     【预留，一期没有硬件异常检测通路】 */

/* ---- 能力位图 ----
 * 一个 32 位整数，每个 bit 代表「我会不会这个命令」。
 * PROBE 时随 PROBE_ACK 一起上报，主机据此决定后面敢发什么。
 * ---------------------------------------------------------------- */
#define CAP_PROBE         0x01U   /* bit0：支持 PROBE（设备自报身份） */
#define CAP_GET_DESC      0x02U   /* bit1：支持 GET_DESC（可在线拉参数表） */
#define CAP_CLAIM         0x04U   /* bit2：支持 CLAIM（可租约式接管）【一期没有】 */
#define CAP_READ          0x08U   /* bit3：支持 READ（可读参数） */
#define CAP_WRITE         0x10U   /* bit4：支持 WRITE（可写参数，即有执行权威） */
#define CAP_TELEM         0x20U   /* bit5：支持周期遥测主动上报【一期没有】 */
#define CAP_RELEASE       0x40U   /* bit6：支持 RELEASE（可主动交还控制权）【一期没有】 */
/* 一期只声明真正实现的能力：0x1B = PROBE|GET_DESC|READ|WRITE。
 * 虚报能力比不报更糟 —— 主机会照着你说的去调，然后拿到一片 ERR_UNKNOWN_CMD */
#define CAP_BITS          (CAP_PROBE | CAP_GET_DESC | CAP_READ | CAP_WRITE)

/* ---- 设备状态 ----
 * 值是 0/2/4 而不是 0/1/2，跳号是为了给中间态留位（1=初始化中，3=待机等）。
 * 写入成功后由 handle_write 第 5 步按 led_state 重新收敛。
 * ---------------------------------------------------------------- */
#define S_IDLE            0U      /* 空闲：上电初始态，灯灭 */
#define S_RUNNING         2U      /* 运行中：led_state=1，灯亮 */
#define S_FAULT           4U      /* 故障：CRC 自检失败等致命错误，拒绝一切写，只能复位 */

/* ---- 灯 ----
 * 用 PC13 板载灯，不接管 PA13 —— PA13 是 SWDIO，占了就把自己的下载线掐了。
 * PC13 是低电平点亮（最小系统板硬件就这么接的）。
 * 60ms 亮 + 60ms 灭 = 一个周期 120ms，人眼能数清，也不会把主循环拖慢。
 * ---------------------------------------------------------------- */
#define LED_PORT          GPIOC
#define LED_PIN           GPIO_PIN_13
#define BLINK_ON_MS       60U     /* 单次亮持续时长 */
#define BLINK_OFF_MS      60U     /* 单次灭持续时长；闪 5 下总耗时约 600ms */
/* USER CODE END PD */

/* USER CODE BEGIN PV */
/* ---------------------------- 接收侧 ---------------------------- */
static uint8_t  g_rx[8U + MAX_PAYLOAD];  /* 收帧缓冲：1 HEAD + 4 头 + payload + 2 CRC，另留 1 字节余量 */
static uint16_t g_rx_len;                /* 当前已收进 g_rx 的字节数 */
static uint16_t g_rx_expect;             /* 本帧总共该收多少字节，收够就交给 frame_handle */
static uint8_t  g_rx_state;              /* 收帧状态机现在在哪一格（见下面三个常量） */
static uint32_t g_rx_t0;                 /* 本帧第一个字节到达的 tick，用来判半帧超时 */

/* 收帧状态机的三个状态：任何一帧都必须走完 0 -> 1 -> 2 再回到 0 */
#define RX_WAIT_HEAD  0U                 /* 等 0x7E。收到非 0x7E 就交给 legacy，兼容旧单字节协议 */
#define RX_HEADER     1U                 /* 半帧超时：凑不满 5 字节头就丢弃重来 */
#define RX_PAYLOAD    2U                 /* 收满 header，正按 LEN 收 payload + CRC */

/* ---------------------------- 发送侧 ---------------------------- */
/* 发送缓冲放静态区，别压栈：栈只有 1KB，DESC_CHUNK 一帧就 264B。
 * 一帧最大长度 = 5(头) + payload + 2(CRC)。
 * 【待修】GET_DESC 的 payload = 8 + 最多 256 = 264，需要 271B，而这里只有 264B，
 *         一次拉满 256 字节描述时会越界 7 字节（详见 review 第 ① 条）。
 *         修法二选一：缓冲开到 272，或把 want 钳到 248。 */
static uint8_t  g_tx[8U + 256U];

/* ---------------------------- 设备状态 ---------------------------- */
/* 这些全局变量就是「设备当前的真实状态」。
 * 注意：它们是唯一真源，manifest 只描述它们的类型和范围，不存值。 */
static uint8_t  g_dev_state = S_IDLE;    /* 设备状态机当前值：IDLE / RUNNING / FAULT */
static int32_t  g_led_state = 0;         /* param 1：灯亮灭（0/1），WRITE 的落点 */
static int32_t  g_blink_times = 0;       /* param 2：闪烁次数（0~20），写入即触发闪 */
static int32_t  g_pwm_duty = 0;          /* param 6：占空比（0~85），专用来当「越界拒绝」的靶子 */
static volatile uint32_t g_err_crc = 0;  /* param 4：累计 CRC 错帧数，只读。
                                            volatile 是给「将来在中断里累加」预留的 */
static uint32_t g_err_frame = 0;         /* 累计帧层错误数（LEN 超限、半帧超时等），不上报，调试用 */

/* ---------------------------- 灯语 ---------------------------- */
/* 非阻塞闪烁上下文：主循环每圈调 blink_tick 推一次，
 * 不用 HAL_Delay —— 一 delay 就收不了串口，主机那边会以为设备死了 */
typedef struct
{
  uint8_t  phase;      /* 0=空闲 1=亮着等灭 2=灭着等亮 */
  uint8_t  remain;     /* 还剩几组「亮+灭」没闪完 */
  uint32_t next;       /* 下一次翻转的 tick 时刻 */
} BlinkCtx_t;

static BlinkCtx_t g_blink;

/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
/* CubeMX 自带的两个，不用动 */
void SystemClock_Config(void);
static void MX_GPIO_Init(void);

/* USER CODE BEGIN PFP */
/* ------------------------- 底层：算法与串口 ------------------------- */
static uint16_t crc16(const uint8_t *p, uint16_t n);
/* 算 CRC16-CCITT-FALSE：poly 0x1021 / init 0xFFFF / 不反射 / 无 xorout。
 * 自检向量 crc16("123456789",9) == 0x29B1，上电跑一次，错就常亮死等 */

static void     usart_send_bytes(const uint8_t *p, uint16_t n);
/* 裸机轮询发送：等 TXE 写一个字节，最后等 TC 确保移位寄存器也空了。
 * 一帧最多约 24ms，所以要求主机严格一问一答，别在设备说话时插嘴 */

static void     send_frame(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len);
/* 组帧总出口：拼 HEAD/CMD/SEQ/LEN/payload，补 CRC16，一口气发出去。
 * 全工程只有这一个地方能往串口吐帧 —— 想加日志也走这里 */

static void     send_error(uint8_t seq, uint8_t code, uint8_t detail);
/* 拒绝的专用出口：payload 固定 2 字节 code+detail。
 * 原则：可以拒，但不能静默 —— 每一帧都要有回应，主机才不会傻等超时 */

/* ------------------------- 灯：唯一状态出口 ------------------------- */
static void     led_raw(uint8_t on);
/* 真正写引脚的地方（PC13 低电平点亮）。别处不允许直接操作 GPIO */

static void     blink_start(uint8_t n, uint32_t now);
/* 启动 n 次闪烁。会立刻点亮第一下，剩下的交给 blink_tick 推 */

static void     blink_tick(uint32_t now);
/* 非阻塞推进闪烁：到点就翻转，闪完把灯还原成 g_led_state 代表的真实状态。
 * 主循环每圈调一次，不能阻塞 */

/* ------------------------- 帧层：收 -> 验 -> 分发 ------------------------- */
static void     rx_byte(uint8_t b, uint32_t now);
/* 单字节喂进状态机。凑满一整帧就调 frame_handle。
 * 顺便承载 legacy 分支：首字节不是 0x7E 就走旧单字节协议 */

static void     frame_handle(void);
/* 整帧到齐后的第一道关：算 CRC16 比对。错了就计数 + 闪 2 下 + 回 ERR_FRAME；
 * 对了才 dispatch。这里是「坏帧进不了业务层」的唯一闸门 */

static void     dispatch(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len);
/* 按命令字路由。default 分支统一回 ERR_UNKNOWN_CMD，
 * 所以一期没实现的 CLAIM/HEARTBEAT/RELEASE 到这里会被明确拒绝，而不是没反应 */

/* ------------------------- 业务：四个命令的 handler ------------------------- */
static void     handle_probe(uint8_t seq);
/* 回 16 字节身份：dev_id/hw_rev/fw_ver/cap_bits/desc_crc32/digest(3)。
 * 不读参数、不改状态，纯只读，所以最安全，用来做链路连通性第一步 */

static void     handle_get_desc(uint8_t seq, const uint8_t *pl, uint16_t len);
/* 按 offset 切 256 字节一段吐描述表，每段都重报 total 和 crc32，
 * 让主机在任何一段就能发现「这份说明书不是我要的那份」 */

static void     handle_read(uint8_t seq, const uint8_t *pl, uint16_t len);
/* 读一个参数，回 id + int32。只读参数（uptime/err_crc/fw_ver）也走这条 */

static void     handle_write(uint8_t seq, const uint8_t *pl, uint16_t len);
/* 六步校验的写入口，整个固件里唯一能改状态的地方：
 * 1 参数存在且可写 -> 2 状态允许 -> 3 硬限值 -> 4 执行 -> 5 状态收敛 -> 6 ACK 带回读值 */

/* ------------------------- 参数表：id 与 manifest 对应 ------------------------- */
static uint8_t  param_writable(uint8_t id);
/* 这张 id 到底能不能写：1/2/6 可写，3/4/5 只读，其余不存在。
 * 它和 param_in_range 一起构成白名单 —— 没登记过的 id 一律进不来 */

static uint8_t  param_in_range(uint8_t id, int32_t v);
/* 硬限值检查，区间来自 manifest 生成的 HARD_*_MIN/MAX 常量。
 * 注意「硬限值在固件里」而不是主机里 —— 主机可以骗人，固件不会 */

static int32_t  param_get(uint8_t id, uint8_t *found);
/* 统一读值入口，found=0 表示这个 id 不存在。
 * 所有参数都从这个口出，保证「读到的」和「写进去的」是同一个变量 */

static uint8_t  param_set(uint8_t id, int32_t v, int32_t *out);
/* 统一写值入口，返回 0 表示成功，out 带回「真正生效后的值」给 WRITE_ACK。
 * 回读值必须从全局变量里拿，不能直接回填入参 —— 否则写了没生效也看不出来 */

/* ------------------------- 兼容层 ------------------------- */
static void     legacy_byte(uint8_t b);
/* 旧单字节协议：0x01 亮 / 0x02 灭 / 0x03 翻转 / 0x00 查，回文本 "ON\r\n" 之类。
 * 之前调好的 Python 灯 skill 还在用它，所以整段保留，一行都别删 */
/* USER CODE END PFP */

/* USER CODE BEGIN 0 */

/* ==========================================================================
 *  CRC16-CCITT-FALSE
 *  自检向量：crc16("123456789", 9) == 0x29B1
 * ========================================================================== */
static uint16_t crc16(const uint8_t *p, uint16_t n)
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
 *  USART1：裸机轮询，72MHz / 115200 => BRR = 0x0271
 *  发送是阻塞的（一帧最多约 24ms）。所以要求主机严格一问一答：
 *  收到完整应答后再发下一帧，否则应答期间进来的字节会被 DR 覆盖。
 * ========================================================================== */
static void Uart1_Init(void)
{
  RCC->APB2ENR |= RCC_APB2ENR_USART1EN;
  USART1->CR1 = 0U;
  USART1->BRR = 0x0271U;
  USART1->CR1 = USART_CR1_UE | USART_CR1_TE | USART_CR1_RE;
}

static void usart_send_bytes(const uint8_t *p, uint16_t n)
{
  uint16_t i;

  for (i = 0U; i < n; i++)
  {
    while ((USART1->SR & USART_SR_TXE) == 0U) { }
    USART1->DR = (uint32_t)p[i];
  }
  while ((USART1->SR & USART_SR_TC) == 0U) { }
}

static void send_frame(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint16_t n = 0U;
  uint16_t crc;

  g_tx[n++] = FRAME_HEAD;
  g_tx[n++] = cmd;
  g_tx[n++] = seq;
  g_tx[n++] = (uint8_t)(len & 0xFFU);
  g_tx[n++] = (uint8_t)((len >> 8) & 0xFFU);
  if ((len > 0U) && (pl != 0))
  {
    memcpy(&g_tx[n], pl, len);
    n = (uint16_t)(n + len);
  }
  crc = crc16(&g_tx[1], (uint16_t)(4U + len));   /* CMD..PAYLOAD，不含 HEAD */
  g_tx[n++] = (uint8_t)(crc & 0xFFU);
  g_tx[n++] = (uint8_t)((crc >> 8) & 0xFFU);
  usart_send_bytes(g_tx, n);
}

static void send_error(uint8_t seq, uint8_t code, uint8_t detail)
{
  uint8_t o[2];

  o[0] = code;
  o[1] = detail;
  send_frame(RSP_ERROR, seq, o, 2U);
}

/* ==========================================================================
 *  灯：状态变化的唯一出口 + 非阻塞灯语
 *  PC13 低电平点亮
 * ========================================================================== */
static void led_raw(uint8_t on)
{
  HAL_GPIO_WritePin(LED_PORT, LED_PIN, (on != 0U) ? GPIO_PIN_RESET : GPIO_PIN_SET);
}

static void blink_start(uint8_t n, uint32_t now)
{
  if (n == 0U)
  {
    return;
  }
  g_blink.remain = n;
  g_blink.phase  = 1U;
  g_blink.next   = now + BLINK_ON_MS;
  led_raw(1U);
}

static void blink_tick(uint32_t now)
{
  if (g_blink.phase == 0U)
  {
    return;
  }
  if ((int32_t)(now - g_blink.next) < 0)
  {
    return;
  }
  if (g_blink.phase == 1U)
  {
    led_raw((uint8_t)g_led_state);          /* 灭，回到参数代表的真实状态 */
    g_blink.phase = 2U;
    g_blink.next  = now + BLINK_OFF_MS;
  }
  else
  {
    if (g_blink.remain > 0U)
    {
      g_blink.remain--;
    }
    if (g_blink.remain == 0U)
    {
      g_blink.phase = 0U;
      led_raw((uint8_t)g_led_state);
    }
    else
    {
      led_raw(1U);
      g_blink.phase = 1U;
      g_blink.next  = now + BLINK_ON_MS;
    }
  }
}

/* ==========================================================================
 *  参数表：id 与 manifest.params 一一对应
 * ========================================================================== */
static uint8_t param_writable(uint8_t id)
{
  switch (id)
  {
    case 1U:   /* led_state    rw */
    case 2U:   /* blink_times  rw */
    case 6U:   /* pwm_duty     rw */
      return 1U;
    default:   /* 3/4/5 只读，其余不存在 */
      return 0U;
  }
}

static uint8_t param_in_range(uint8_t id, int32_t v)
{
  switch (id)
  {
    case 1U:
      return (uint8_t)((v >= HARD_LED_STATE_MIN) && (v <= HARD_LED_STATE_MAX));
    case 2U:
      return (uint8_t)((v >= HARD_BLINK_TIMES_MIN) && (v <= HARD_BLINK_TIMES_MAX));
    case 6U:
      return (uint8_t)((v >= HARD_PWM_DUTY_MIN) && (v <= HARD_PWM_DUTY_MAX));
    default:
      return 0U;
  }
}

static int32_t param_get(uint8_t id, uint8_t *found)
{
  *found = 1U;
  switch (id)
  {
    case 1U: return g_led_state;
    case 2U: return g_blink_times;
    case 3U: return (int32_t)(HAL_GetTick() / 1000U);
    case 4U: return (int32_t)g_err_crc;
    case 5U: return (int32_t)FW_VER;
    case 6U: return g_pwm_duty;
    default:
      *found = 0U;
      return 0;
  }
}

static uint8_t param_set(uint8_t id, int32_t v, int32_t *out)
{
  switch (id)
  {
    case 1U:
      g_led_state   = v;
      g_blink.phase = 0U;                   /* 手动开关灯会打断正在进行的闪烁 */
      led_raw((uint8_t)v);
      *out = g_led_state;
      return 0U;
    case 2U:
      g_blink_times = v;
      blink_start((uint8_t)v, HAL_GetTick());
      *out = g_blink_times;
      return 0U;
    case 6U:
      g_pwm_duty = v;
      *out = g_pwm_duty;
      return 0U;
    default:
      return ERR_BAD_PARAM;
  }
}

/* ==========================================================================
 *  帧处理
 * ========================================================================== */
static void rx_byte(uint8_t b, uint32_t now)
{
  uint16_t len;

  if (g_rx_state == RX_WAIT_HEAD)
  {
    if (b == FRAME_HEAD)
    {
      g_rx[0]     = b;
      g_rx_len    = 1U;
      g_rx_state  = RX_HEADER;
      g_rx_t0     = now;
      g_rx_expect = 5U;                     /* HEAD + CMD + SEQ + LEN(2) */
    }
    else
    {
      legacy_byte(b);
    }
    return;
  }

  if (g_rx_len >= (uint16_t)sizeof(g_rx))
  {
    g_rx_state = RX_WAIT_HEAD;
    g_rx_len   = 0U;
    g_err_frame++;
    return;
  }
  g_rx[g_rx_len++] = b;

  if (g_rx_state == RX_HEADER)
  {
    if (g_rx_len < 5U)
    {
      return;
    }
    len = (uint16_t)g_rx[3] | (uint16_t)((uint16_t)g_rx[4] << 8);
    if (len > MAX_PAYLOAD)
    {
      g_err_frame++;
      blink_start(4U, now);
      g_rx_state = RX_WAIT_HEAD;
      g_rx_len   = 0U;
      return;
    }
    g_rx_expect = (uint16_t)(5U + len + 2U);
    g_rx_state  = RX_PAYLOAD;
  }

  if (g_rx_len >= g_rx_expect)
  {
    frame_handle();
    g_rx_state = RX_WAIT_HEAD;
    g_rx_len   = 0U;
  }
}

static void frame_handle(void)
{
  uint8_t  cmd    = g_rx[1];
  uint8_t  seq    = g_rx[2];
  uint16_t len    = (uint16_t)g_rx[3] | (uint16_t)((uint16_t)g_rx[4] << 8);
  uint16_t crc_rx = (uint16_t)g_rx[5U + len] | (uint16_t)((uint16_t)g_rx[6U + len] << 8);
  uint16_t crc_ok = crc16(&g_rx[1], (uint16_t)(4U + len));

  if (crc_ok != crc_rx)
  {
    g_err_crc++;
    blink_start(2U, HAL_GetTick());
    send_error(seq, ERR_FRAME, 0U);         /* 拒，但一定要有应答，不能静默 */
    return;
  }

  blink_start(1U, HAL_GetTick());
  dispatch(cmd, seq, &g_rx[5], len);
}

static void dispatch(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len)
{
  switch (cmd)
  {
    case CMD_PROBE:
      handle_probe(seq);
      break;
    case CMD_GET_DESC:
      handle_get_desc(seq, pl, len);
      break;
    case CMD_READ:
      handle_read(seq, pl, len);
      break;
    case CMD_WRITE:
      handle_write(seq, pl, len);
      break;
    default:
      blink_start(3U, HAL_GetTick());
      send_error(seq, ERR_UNKNOWN_CMD, cmd);
      break;
  }
}

static void handle_probe(uint8_t seq)
{
  uint8_t o[16];

  o[0]  = (uint8_t)(DEV_ID & 0xFFU);
  o[1]  = (uint8_t)((DEV_ID >> 8) & 0xFFU);
  o[2]  = (uint8_t)HW_REV;
  o[3]  = (uint8_t)(FW_VER & 0xFFU);
  o[4]  = (uint8_t)((FW_VER >> 8) & 0xFFU);
  o[5]  = (uint8_t)(CAP_BITS & 0xFFU);
  o[6]  = (uint8_t)((CAP_BITS >> 8) & 0xFFU);
  o[7]  = (uint8_t)((CAP_BITS >> 16) & 0xFFU);
  o[8]  = (uint8_t)((CAP_BITS >> 24) & 0xFFU);
  o[9]  = (uint8_t)(DESC_CRC32 & 0xFFU);
  o[10] = (uint8_t)((DESC_CRC32 >> 8) & 0xFFU);
  o[11] = (uint8_t)((DESC_CRC32 >> 16) & 0xFFU);
  o[12] = (uint8_t)((DESC_CRC32 >> 24) & 0xFFU);
  o[13] = (uint8_t)DIGEST0;
  o[14] = (uint8_t)DIGEST1;
  o[15] = (uint8_t)DIGEST2;

  send_frame(RSP_PROBE_ACK, seq, o, 16U);
}

static void handle_get_desc(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  static uint8_t o[8U + 256U];
  uint16_t off;
  uint16_t want;
  uint16_t n;

  if (len < 4U)
  {
    send_error(seq, ERR_FRAME, 0U);
    return;
  }
  off  = (uint16_t)pl[0] | (uint16_t)((uint16_t)pl[1] << 8);
  want = (uint16_t)pl[2] | (uint16_t)((uint16_t)pl[3] << 8);
  if (want > 256U)
  {
    want = 256U;
  }
  if (off >= (uint16_t)DESC_TOTAL_LEN)
  {
    send_error(seq, ERR_BAD_PARAM, 1U);     /* detail=1 表示 offset 越界 */
    return;
  }
  n = (uint16_t)((uint16_t)DESC_TOTAL_LEN - off);
  if (n > want)
  {
    n = want;
  }

  o[0] = (uint8_t)(DESC_TOTAL_LEN & 0xFFU);
  o[1] = (uint8_t)((DESC_TOTAL_LEN >> 8) & 0xFFU);
  o[2] = (uint8_t)(off & 0xFFU);
  o[3] = (uint8_t)((off >> 8) & 0xFFU);
  o[4] = (uint8_t)(DESC_CRC32 & 0xFFU);
  o[5] = (uint8_t)((DESC_CRC32 >> 8) & 0xFFU);
  o[6] = (uint8_t)((DESC_CRC32 >> 16) & 0xFFU);
  o[7] = (uint8_t)((DESC_CRC32 >> 24) & 0xFFU);
  memcpy(&o[8], &g_desc_blob[off], n);

  send_frame(RSP_DESC_CHUNK, seq, o, (uint16_t)(8U + n));
}

static void handle_read(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint8_t  o[5];
  uint8_t  found;
  int32_t  v;
  uint32_t u;

  if (len < 1U)
  {
    send_error(seq, ERR_FRAME, 0U);
    return;
  }
  v = param_get(pl[0], &found);
  if (found == 0U)
  {
    send_error(seq, ERR_BAD_PARAM, pl[0]);
    return;
  }
  u = (uint32_t)v;
  o[0] = pl[0];
  o[1] = (uint8_t)(u & 0xFFU);
  o[2] = (uint8_t)((u >> 8) & 0xFFU);
  o[3] = (uint8_t)((u >> 16) & 0xFFU);
  o[4] = (uint8_t)((u >> 24) & 0xFFU);
  send_frame(RSP_READ_ACK, seq, o, 5U);
}

static void handle_write(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint8_t  o[7];
  uint8_t  id;
  uint8_t  res;
  int32_t  v;
  int32_t  out;
  uint32_t u;

  if (len < 5U)
  {
    send_error(seq, ERR_FRAME, 0U);
    return;
  }
  id = pl[0];
  v  = (int32_t)((uint32_t)pl[1] | ((uint32_t)pl[2] << 8) |
                 ((uint32_t)pl[3] << 16) | ((uint32_t)pl[4] << 24));

  /* 第 1 步：参数必须存在且可写 */
  if (param_writable(id) == 0U)
  {
    send_error(seq, ERR_BAD_PARAM, id);
    return;
  }
  /* 第 2 步：当前状态是否允许迁移 */
  if (g_dev_state == S_FAULT)
  {
    send_error(seq, ERR_BAD_STATE, g_dev_state);
    return;
  }
  /* 第 3 步：硬限值。唯一入口，越界一律拒绝且不回写任何值 */
  if (param_in_range(id, v) == 0U)
  {
    blink_start(5U, HAL_GetTick());
    send_error(seq, ERR_LIMIT, id);
    return;
  }
  /* 第 4 步：执行 */
  res = param_set(id, v, &out);
  if (res != 0U)
  {
    send_error(seq, res, id);
    return;
  }
  /* 第 5 步：状态收敛 */
  g_dev_state = (g_led_state != 0) ? (uint8_t)S_RUNNING : (uint8_t)S_IDLE;

  /* 第 6 步：WRITE_ACK 直接带回 结果 / 状态 / 回读值，主机不必再补一帧 READ */
  u = (uint32_t)out;
  o[0] = id;
  o[1] = 0U;                                /* RESULT_OK */
  o[2] = g_dev_state;
  o[3] = (uint8_t)(u & 0xFFU);
  o[4] = (uint8_t)((u >> 8) & 0xFFU);
  o[5] = (uint8_t)((u >> 16) & 0xFFU);
  o[6] = (uint8_t)((u >> 24) & 0xFFU);
  send_frame(RSP_WRITE_ACK, seq, o, 7U);
}

/* ==========================================================================
 *  legacy 单字节协议：上一版灯 skill 还在用，保留，别把已有功能做坏
 *    0x01 -> "ON\r\n"     0x02 -> "OFF\r\n"
 *    0x03 -> "TOGGLE:xx"  0x00 -> "STATE:xx"
 * ========================================================================== */
static void legacy_byte(uint8_t b)
{
  switch (b)
  {
    case 0x01U:
      g_led_state   = 1;
      g_blink.phase = 0U;
      led_raw(1U);
      usart_send_bytes((const uint8_t *)"ON\r\n", 4U);
      break;
    case 0x02U:
      g_led_state   = 0;
      g_blink.phase = 0U;
      led_raw(0U);
      usart_send_bytes((const uint8_t *)"OFF\r\n", 5U);
      break;
    case 0x03U:
      g_led_state   = (g_led_state != 0) ? 0 : 1;
      g_blink.phase = 0U;
      led_raw((uint8_t)g_led_state);
      if (g_led_state != 0)
      {
        usart_send_bytes((const uint8_t *)"TOGGLE:ON\r\n", 11U);
      }
      else
      {
        usart_send_bytes((const uint8_t *)"TOGGLE:OFF\r\n", 12U);
      }
      break;
    case 0x00U:
      if (g_led_state != 0)
      {
        usart_send_bytes((const uint8_t *)"STATE:ON\r\n", 10U);
      }
      else
      {
        usart_send_bytes((const uint8_t *)"STATE:OFF\r\n", 11U);
      }
      break;
    default:
      usart_send_bytes((const uint8_t *)"ERR\r\n", 5U);
      break;
  }
}

/* USER CODE END 0 */

int main(void)
{
  uint16_t self_crc;

  HAL_Init();
  SystemClock_Config();
  MX_GPIO_Init();

  /* USER CODE BEGIN 2 */
  Uart1_Init();
  g_led_state = 0;
  led_raw(0U);

  /* ---- L0 上电自检：灯闪 1 下 = CRC 算法正确；常亮 = 坏了，先修算法再查协议 ---- */
  self_crc = crc16((const uint8_t *)"123456789", 9U);
  if (self_crc != 0x29B1U)
  {
    g_dev_state = S_FAULT;
    led_raw(1U);
    while (1) { }
  }
  blink_start(1U, HAL_GetTick());

  usart_send_bytes((const uint8_t *)"READY\r\n", 7U);
  /* USER CODE END 2 */

  while (1)
  {
    /* USER CODE BEGIN 3 */
    uint32_t now = HAL_GetTick();
    uint8_t  k;

    /* 收：一次最多 16 字节，别把主循环卡住 */
    k = 0U;
    while (((USART1->SR & USART_SR_RXNE) != 0U) && (k < 16U))
    {
      uint8_t b = (uint8_t)(USART1->DR & 0xFFU);
      rx_byte(b, now);
      k++;
    }

    /* 半帧超时：丢弃并重新搜索 0x7E。这是「坏帧之后还能恢复」的关键 */
    if ((g_rx_state != RX_WAIT_HEAD) &&
        ((uint32_t)(now - g_rx_t0) > RX_TIMEOUT_MS))
    {
      g_err_frame++;
      g_rx_state = RX_WAIT_HEAD;
      g_rx_len   = 0U;
    }

    blink_tick(now);
    /* USER CODE END 3 */
  }
}

void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};

  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.HSEPredivValue = RCC_HSE_PREDIV_DIV1;
  RCC_OscInitStruct.HSIState = RCC_HSI_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLMUL = RCC_PLL_MUL9;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }

  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV2;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_2) != HAL_OK)
  {
    Error_Handler();
  }
}

static void MX_GPIO_Init(void)
{
  GPIO_InitTypeDef GPIO_InitStruct = {0};

  __HAL_RCC_GPIOC_CLK_ENABLE();
  __HAL_RCC_GPIOD_CLK_ENABLE();
  __HAL_RCC_GPIOA_CLK_ENABLE();

  /* PC13：板载 LED，低电平点亮，先给高（灭） */
  HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, GPIO_PIN_SET);

  GPIO_InitStruct.Pin = GPIO_PIN_13;
  GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_PP;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOC, &GPIO_InitStruct);

  /* PA9 = USART1_TX 复用推挽 */
  GPIO_InitStruct.Pin = GPIO_PIN_9;
  GPIO_InitStruct.Mode = GPIO_MODE_AF_PP;
  GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_HIGH;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /* PA10 = USART1_RX 浮空输入 */
  GPIO_InitStruct.Pin = GPIO_PIN_10;
  GPIO_InitStruct.Mode = GPIO_MODE_INPUT;
  GPIO_InitStruct.Pull = GPIO_NOPULL;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);
}

void Error_Handler(void)
{
  __disable_irq();
  while (1)
  {
  }
}

#ifdef USE_FULL_ASSERT
void assert_failed(uint8_t *file, uint32_t line)
{
}
#endif