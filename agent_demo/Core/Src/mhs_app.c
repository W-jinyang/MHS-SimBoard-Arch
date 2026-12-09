/**
  ******************************************************************************
  * @file    mhs_app.c
  * @brief   MHS-Lite 业务层：设备自描述 + 受控读写
  *
  *   设计原则（这几条是这个模块存在的全部理由）：
  *     1. 合法性只在固件里裁决 —— 主机（哪怕是大模型）只能说「我想把 6 号参数写成 99」，
  *        能不能写由 param_in_range 说了算，越界一律拒，且绝不回写旧值。
  *     2. 所有参数读写只走 param_get / param_set 两个口 ——
  *        保证「读到的」和「写进去的」永远是同一个变量，不存在第二份副本。
  *     3. 可以拒，但不能静默 —— 每一帧进来都必须有回应，主机才不会傻等超时。
  *     4. 参数表由 manifest.json 生成（见 desc_blob.h）——
  *        固件和主机读的是同一份定义，改参数只改一处。
  *
  *   租约（二期）：谁接管谁独占写权；没人接管时任何人都能写（AUTO 模式）。
  *     这样手动测试不会被锁死，而一旦 CLAIM 成功，别人再写就被 ERR_NO_LEASE 挡住。
  *
  *   灯语（串口没反应时靠它定位卡在哪一层）：
  *     闪 1 下 = 收到一帧合法帧      闪 2 下 = CRC 错 / 半帧超时
  *     闪 3 下 = 命令字不认识        闪 4 下 = LEN 超上限
  *     闪 5 下 = 写越界被拒绝        闪 6 下 = 接管成功
  *     闪 7 下 = 租约超时自动释放    闪 8 下 = 主动交还成功
  *     上电闪 1 下 = CRC 自检通过    常亮 = 自检失败（先修算法，别查协议）
  ******************************************************************************
  */

#include "main.h"
#include "mhs_app.h"
#include "mhs_port.h"
#include "desc_blob.h"
#include <string.h>

/* ==========================================================================
 *  命令字
 *  方向约定：0x0x 主机问我 / 0x8x 我答你 / 0xEx 我拒你
 *  应答字基本服从「命令字 | 0x80」，唯一缺口是 0x05 RELEASE 没有 0x85，
 *  因为一期不做租约；二期补上 RELEASE_ACK 就接回来了。
 * ========================================================================== */
#define CMD_PROBE         0x01U   /* 询问你是谁：payload 固定 "MHS1"，防别的串口设备误应答 */
#define CMD_GET_DESC      0x02U   /* 索要参数表：payload = offset(2)+want(2) */
#define CMD_CLAIM         0x03U   /* 申请接管：payload = lease_ms(2)+host_id(4)，共 6 字节 */
#define CMD_HEARTBEAT     0x04U   /* 心跳续租：payload = lease_id(2)，共 2 字节 */
#define CMD_RELEASE       0x05U   /* 主动交还：payload = lease_id(2)，共 2 字节 */
#define CMD_READ          0x06U   /* 读参数：payload = param_id(1) */
#define CMD_WRITE         0x07U   /* 写参数：payload = param_id(1)+value(int32) */

#define RSP_PROBE_ACK     0x81U   /* 探测应答 16 字节：身份 + 能力位 + 参数表 CRC32 指纹 */
#define RSP_DESC_CHUNK    0x82U   /* 参数表分块：total(2)+off(2)+crc32(4)+数据(n) */
#define RSP_CLAIM_ACK     0x83U   /* 接管应答 27 字节：lease_id(2)+state(1)+6 参数快照(24) */
#define RSP_HB_ACK        0x84U   /* 心跳应答 3 字节：state(1)+剩余毫秒(2)，一期无遥测 */
#define RSP_RELEASE_ACK   0x85U   /* 交还应答 1 字节：status(1)，0=成功（把一期的 0x85 缺口补上了） */
#define RSP_READ_ACK      0x86U   /* 读应答 5 字节：id(1)+value(int32 小端) */
#define RSP_WRITE_ACK     0x87U   /* 写应答 7 字节：id+result+state+value（回读值） */
#define RSP_ERROR         0xE0U   /* 通用拒绝 2 字节：code(1)+detail(1) */

/* ==========================================================================
 *  错误码：走 RSP_ERROR 的 code 字段，与 manifest.errors 一一对应
 *  主机拿到 code 就能直接出人话，不必自己猜
 * ========================================================================== */
#define ERR_FRAME         0x01U   /* 帧错：CRC 不对 / LEN 超限 / payload 长度不够。重发是合理的 */
#define ERR_UNKNOWN_CMD   0x02U   /* 命令字不认识：协议版本不匹配，重发没用 */
#define ERR_BUSY          0x03U   /* 已被别人接管：detail = 当前 lease_id 低 8 位 */
#define ERR_NO_LEASE      0x04U   /* 票不对或已过期：detail = 当前 lease_id 低 8 位 */
#define ERR_BAD_PARAM     0x05U   /* 参数不存在，或存在但只读；detail 带回 param_id */
#define ERR_BAD_STATE     0x06U   /* 当前状态不允许：FAULT 时拒绝一切写 */
#define ERR_LIMIT         0x07U   /* 越界：超出 manifest 的硬限值，且绝不回写旧值 */
#define ERR_HW            0x08U   /* 硬件故障【预留：继电器粘死、测量通路断】 */

/* ==========================================================================
 *  能力位图：一个 32 位整数，每个 bit = 我会不会这个命令，随 PROBE_ACK 上报
 * ========================================================================== */
#define CAP_PROBE         0x01U   /* bit0：支持 PROBE */
#define CAP_GET_DESC      0x02U   /* bit1：支持 GET_DESC（可在线拉参数表） */
#define CAP_CLAIM         0x04U   /* bit2：支持 CLAIM（租约接管） */
#define CAP_READ          0x08U   /* bit3：支持 READ */
#define CAP_WRITE         0x10U   /* bit4：支持 WRITE（即有执行权威） */
#define CAP_TELEM         0x20U   /* bit5：周期遥测【一期没有】 */
#define CAP_RELEASE       0x40U   /* bit6：支持 RELEASE（主动交还） */
/* 只声明真正实现的能力：0x5F = PROBE|GET_DESC|CLAIM|READ|WRITE|RELEASE。
 * 遥测 0x20 仍没做，所以不报 —— 虚报比不报更糟，
 * 主机会照着你说的去调，然后拿到一片 ERR_UNKNOWN_CMD */
#define CAP_BITS          (CAP_PROBE | CAP_GET_DESC | CAP_CLAIM | CAP_READ | CAP_WRITE | CAP_RELEASE)

/* ==========================================================================
 *  设备状态：值取 0/2/4 而非 0/1/2，跳号给中间态留位
 * ========================================================================== */
#define S_IDLE            0U      /* 空闲：上电初始态 / 租约已交还，任何人都能写 */
#define S_READY           1U      /* 已接管：租约有效，但还没动过任何执行器 */
#define S_RUNNING         2U      /* 运行中：led_state=1 */
#define S_FAULT           4U      /* 故障：拒绝一切写，只能复位 */

/* ==========================================================================
 *  灯：PC13（不占 PA13，PA13 是 SWDIO，占了会掐掉自己的下载线）
 *  PC13 低电平点亮。60ms 亮 + 60ms 灭，人眼数得清，也不拖慢主循环
 * ========================================================================== */
#define LED_PORT          GPIOC
#define LED_PIN           GPIO_PIN_13
#define BLINK_ON_MS       60U
#define BLINK_OFF_MS      60U

/* ==========================================================================
 *  租约（二期）
 *  为什么需要：Agent 崩了 / 拔线了，板子不能永远停在「等人下命令」。
 *  租约就是一张有时限的票，到期自动作废，谁都能重新接管。
 * ========================================================================== */
#define LEASE_MS_MIN      500U      /* 申请时长下限：再短还没写完就过期了 */
#define LEASE_MS_MAX      60000U    /* 申请时长上限：60 秒，再长就不叫心跳了 */
#define LEASE_MS_DEFAULT  3000U     /* 兜底时长（协议建议 3000） */

/* ==========================================================================
 *  设备真实状态：全局变量是唯一真源，manifest 只描述它们的类型和范围，不存值
 * ========================================================================== */
static uint8_t  g_dev_state   = S_IDLE;   /* 状态机当前值 */
static int32_t  g_led_state   = 0;        /* param 1：灯亮灭 0/1 */
static int32_t  g_blink_times = 0;        /* param 2：闪烁次数 0~20，写入即触发闪 */
static int32_t  g_pwm_duty    = 0;        /* param 6：占空比 0~85，专门用来当「越界拒绝」的靶子 */
static uint32_t g_err_crc     = 0;        /* param 4：累计 CRC 错帧数，只读 */
static uint32_t g_err_frame   = 0;        /* 累计帧层错误（LEN 超限、半帧超时），不上报，调试用 */

/* 租约：设备只有一个所有者，同一时刻只能有一张有效的票 */
typedef struct
{
  uint8_t  active;      /* 0=没人接管（AUTO 模式） 1=已被接管 */
  uint16_t id;          /* 票号，每次 CLAIM 成功递增；0 保留表示「无租约」，所以从 1 开始 */
  uint32_t host_id;     /* 接管方标识，仅用于排查「是谁占着」 */
  uint16_t ms;          /* 本次租约时长（毫秒），由 CLAIM 请求带上来 */
  uint32_t ts;          /* 最近一次续期时刻（HAL_GetTick），超时靠它判 */
} LeaseCtx_t;

static LeaseCtx_t g_lease;
static uint32_t   g_err_lease = 0;        /* 累计租约超时次数，不上报，调试用 */

/* 灯语上下文：非阻塞，主循环每圈推一次 */
typedef struct
{
  uint8_t  phase;      /* 0=空闲 1=亮着等灭 2=灭着等亮 */
  uint8_t  remain;     /* 还剩几组「亮+灭」没闪完 */
  uint32_t next;       /* 下一次翻转的 tick */
} BlinkCtx_t;

static BlinkCtx_t g_blink;

/* 函数原型 */
static void     led_raw(uint8_t on);
static void     blink_start(uint8_t n, uint32_t now);
static void     blink_tick(uint32_t now);
static void     send_error(uint8_t seq, uint8_t code, uint8_t detail);
static void     dispatch(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len);
static void     handle_probe(uint8_t seq);
static void     handle_get_desc(uint8_t seq, const uint8_t *pl, uint16_t len);
static void     handle_read(uint8_t seq, const uint8_t *pl, uint16_t len);
static void     handle_write(uint8_t seq, const uint8_t *pl, uint16_t len);
static void     handle_claim(uint8_t seq, const uint8_t *pl, uint16_t len);
static void     handle_heartbeat(uint8_t seq, const uint8_t *pl, uint16_t len);
static void     handle_release(uint8_t seq, const uint8_t *pl, uint16_t len);
static uint8_t  param_writable(uint8_t id);
static uint8_t  param_in_range(uint8_t id, int32_t v);
static int32_t  param_get(uint8_t id, uint8_t *found);
static uint8_t  param_set(uint8_t id, int32_t v, int32_t *out);
static void     legacy_byte(uint8_t b);

/* ==========================================================================
 *  灯
 * ========================================================================== */
static void led_raw(uint8_t on)
{
  /* 真正写引脚的地方，别处不允许直接操作 GPIO */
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
    led_raw((uint8_t)g_led_state);        /* 灭一下，回到参数代表的真实状态 */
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
    case 1U:   /* led_state    rw 0~1 */
    case 2U:   /* blink_times  rw 0~20 */
    case 6U:   /* pwm_duty     rw 0~85 */
      return 1U;
    default:   /* 3/4/5 只读，其余不存在 */
      return 0U;
  }
}

static uint8_t param_in_range(uint8_t id, int32_t v)
{
  /* 硬限值来自 manifest 生成的 HARD_*_MIN/MAX，不是主机传什么就信什么 */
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
    case 3U: return (int32_t)(HAL_GetTick() / 1000U);   /* uptime_s，开机秒数 */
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
      g_blink.phase = 0U;                 /* 手动开关灯会打断正在进行的闪烁 */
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
 *  发送拒绝帧的统一出口
 * ========================================================================== */
static void send_error(uint8_t seq, uint8_t code, uint8_t detail)
{
  uint8_t o[2];

  o[0] = code;
  o[1] = detail;
  mhs_port_send(RSP_ERROR, seq, o, 2U);
}

/* ==========================================================================
 *  四个命令的 handler
 * ========================================================================== */
static void handle_probe(uint8_t seq)
{
  uint8_t o[16];

  /* 身份 16 字节。不读参数、不改状态，纯只读，所以最安全，用来做链路连通第一步 */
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

  mhs_port_send(RSP_PROBE_ACK, seq, o, 16U);
}

static void handle_get_desc(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  static uint8_t o[8U + 256U];      /* 8 字节块头 + 最多 256 字节数据 */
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
    want = 256U;                    /* 钳到 256：再大就超出 o[] 和单帧上限了 */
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

  /* 每块都重报 total 和 crc32：主机在任何一块就能发现「这不是我要的那份说明书」 */
  o[0] = (uint8_t)(DESC_TOTAL_LEN & 0xFFU);
  o[1] = (uint8_t)((DESC_TOTAL_LEN >> 8) & 0xFFU);
  o[2] = (uint8_t)(off & 0xFFU);
  o[3] = (uint8_t)((off >> 8) & 0xFFU);
  o[4] = (uint8_t)(DESC_CRC32 & 0xFFU);
  o[5] = (uint8_t)((DESC_CRC32 >> 8) & 0xFFU);
  o[6] = (uint8_t)((DESC_CRC32 >> 16) & 0xFFU);
  o[7] = (uint8_t)((DESC_CRC32 >> 24) & 0xFFU);
  memcpy(&o[8], &g_desc_blob[off], n);

  mhs_port_send(RSP_DESC_CHUNK, seq, o, (uint16_t)(8U + n));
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
  mhs_port_send(RSP_READ_ACK, seq, o, 5U);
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
  /* 租约校验（放在最前面，先验票再谈参数）：
     没人接管 -> 老格式 5 字节，谁都能写，手动测试不受影响
     已被接管 -> 必须带 7 字节格式，末 2 字节是 lease_id，票不对直接拒 */
  if (g_lease.active != 0U)
  {
    uint16_t lid;

    if (len < 7U)
    {
      send_error(seq, ERR_NO_LEASE, (uint8_t)(g_lease.id & 0xFFU));
      return;
    }
    lid = (uint16_t)((uint16_t)pl[5] | (uint16_t)((uint16_t)pl[6] << 8));
    if (lid != g_lease.id)
    {
      send_error(seq, ERR_NO_LEASE, (uint8_t)(g_lease.id & 0xFFU));
      return;
    }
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
  /* 状态收敛：灯亮着就是 RUNNING；灯灭时，有租约算 READY（还等着下一条命令），没租约算 IDLE */
  if (g_led_state != 0)
  {
    g_dev_state = S_RUNNING;
  }
  else
  {
    g_dev_state = (g_lease.active != 0U) ? (uint8_t)S_READY : (uint8_t)S_IDLE;
  }

  /* 第 6 步：ACK 直接带回结果 / 状态 / 回读值，主机不必再补一帧 READ */
  u = (uint32_t)out;
  o[0] = id;
  o[1] = 0U;                                /* RESULT_OK */
  o[2] = g_dev_state;
  o[3] = (uint8_t)(u & 0xFFU);
  o[4] = (uint8_t)((u >> 8) & 0xFFU);
  o[5] = (uint8_t)((u >> 16) & 0xFFU);
  o[6] = (uint8_t)((u >> 24) & 0xFFU);
  mhs_port_send(RSP_WRITE_ACK, seq, o, 7U);
}

/* ==========================================================================
 *  租约三个 handler（二期）
 * ========================================================================== */
static void handle_claim(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint8_t  o[27];                   /* lease_id(2) + state(1) + 6 参数快照(24) */
  uint16_t want_ms;
  uint32_t now = HAL_GetTick();
  uint32_t u;
  int32_t  v;
  uint8_t  found;
  uint8_t  i;

  if (len < 6U)
  {
    send_error(seq, ERR_FRAME, 0U);  /* 少了 lease_ms 或 host_id */
    return;
  }
  want_ms = (uint16_t)((uint16_t)pl[0] | (uint16_t)((uint16_t)pl[1] << 8));

  /* 第 1 步：别人的票还没过期，就不许抢 —— 这是租约存在的意义 */
  if (g_lease.active != 0U)
  {
    if ((uint32_t)(now - g_lease.ts) <= (uint32_t)g_lease.ms)
    {
      send_error(seq, ERR_BUSY, (uint8_t)(g_lease.id & 0xFFU));
      return;
    }
    g_lease.active = 0U;            /* 已经超时了，等于没主，走下面的接管流程 */
  }

  /* 第 2 步：时长越界一律拒，不静默钳位 —— 钳位会让主机按错的值去算心跳周期 */
  if ((want_ms < LEASE_MS_MIN) || (want_ms > LEASE_MS_MAX))
  {
    send_error(seq, ERR_LIMIT, 0U);
    return;
  }

  /* 第 3 步：发票 */
  g_lease.id++;
  if (g_lease.id == 0U)
  {
    g_lease.id = 1U;                /* 0 专门表示「无租约」，跳过 */
  }
  g_lease.active  = 1U;
  g_lease.ms      = want_ms;
  g_lease.ts      = now;
  g_lease.host_id = (uint32_t)pl[2] | ((uint32_t)pl[3] << 8) |
                    ((uint32_t)pl[4] << 16) | ((uint32_t)pl[5] << 24);
  g_dev_state     = (g_led_state != 0) ? (uint8_t)S_RUNNING : (uint8_t)S_READY;
  blink_start(6U, now);

  /* 第 4 步：应答里直接带 6 个参数的快照，主机拿完就建立了本地镜像，
     不用再挨个 READ 一遍 —— 抢接管时状态是一致的，不会读到半截 */
  o[0] = (uint8_t)(g_lease.id & 0xFFU);
  o[1] = (uint8_t)((g_lease.id >> 8) & 0xFFU);
  o[2] = g_dev_state;
  for (i = 0U; i < 6U; i++)
  {
    v = param_get((uint8_t)(i + 1U), &found);
    if (found == 0U)
    {
      v = 0;
    }
    u = (uint32_t)v;
    o[3U + i * 4U]      = (uint8_t)(u & 0xFFU);
    o[3U + i * 4U + 1U] = (uint8_t)((u >> 8) & 0xFFU);
    o[3U + i * 4U + 2U] = (uint8_t)((u >> 16) & 0xFFU);
    o[3U + i * 4U + 3U] = (uint8_t)((u >> 24) & 0xFFU);
  }
  mhs_port_send(RSP_CLAIM_ACK, seq, o, 27U);
}

static void handle_heartbeat(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint8_t  o[3];                    /* state(1) + 剩余毫秒(2) */
  uint16_t lid;
  uint32_t now = HAL_GetTick();

  if (len < 2U)
  {
    send_error(seq, ERR_FRAME, 0U);
    return;
  }
  lid = (uint16_t)((uint16_t)pl[0] | (uint16_t)((uint16_t)pl[1] << 8));

  if (g_lease.active == 0U)
  {
    send_error(seq, ERR_NO_LEASE, 0U);        /* 早就过期了，重新 CLAIM */
    return;
  }
  if (lid != g_lease.id)
  {
    send_error(seq, ERR_NO_LEASE, (uint8_t)(g_lease.id & 0xFFU));  /* 拿旧票来续，告诉它现价 */
    return;
  }

  /* 续期：把时钟拨到现在，剩余时间自然回满 */
  g_lease.ts = now;

  o[0] = g_dev_state;
  o[1] = (uint8_t)(g_lease.ms & 0xFFU);
  o[2] = (uint8_t)((g_lease.ms >> 8) & 0xFFU);
  mhs_port_send(RSP_HB_ACK, seq, o, 3U);
}

static void handle_release(uint8_t seq, const uint8_t *pl, uint16_t len)
{
  uint8_t  o[1];
  uint16_t lid;

  if (len < 2U)
  {
    send_error(seq, ERR_FRAME, 0U);
    return;
  }
  lid = (uint16_t)((uint16_t)pl[0] | (uint16_t)((uint16_t)pl[1] << 8));

  if (g_lease.active == 0U)
  {
    send_error(seq, ERR_NO_LEASE, 0U);
    return;
  }
  if (lid != g_lease.id)
  {
    send_error(seq, ERR_NO_LEASE, (uint8_t)(g_lease.id & 0xFFU));
    return;
  }

  g_lease.active = 0U;
  g_dev_state    = (g_led_state != 0) ? (uint8_t)S_RUNNING : (uint8_t)S_IDLE;
  blink_start(8U, HAL_GetTick());

  o[0] = 0U;                        /* 0 = 交还成功 */
  mhs_port_send(RSP_RELEASE_ACK, seq, o, 1U);
}

/* ==========================================================================
 *  分发：命令字 -> handler
 *  一期没实现的 CLAIM/HEARTBEAT/RELEASE 会落到 default 被明确拒绝，而不是没反应
 * ========================================================================== */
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
    case CMD_CLAIM:
      handle_claim(seq, pl, len);
      break;
    case CMD_HEARTBEAT:
      handle_heartbeat(seq, pl, len);
      break;
    case CMD_RELEASE:
      handle_release(seq, pl, len);
      break;
    default:
      blink_start(3U, HAL_GetTick());
      send_error(seq, ERR_UNKNOWN_CMD, cmd);
      break;
  }
}

/* ==========================================================================
 *  旧单字节协议：上一版 Python 灯 skill 还在用，整段保留，一行别删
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
      mhs_port_write_raw((const uint8_t *)"ON\r\n", 4U);
      break;
    case 0x02U:
      g_led_state   = 0;
      g_blink.phase = 0U;
      led_raw(0U);
      mhs_port_write_raw((const uint8_t *)"OFF\r\n", 5U);
      break;
    case 0x03U:
      g_led_state   = (g_led_state != 0) ? 0 : 1;
      g_blink.phase = 0U;
      led_raw((uint8_t)g_led_state);
      if (g_led_state != 0)
      {
        mhs_port_write_raw((const uint8_t *)"TOGGLE:ON\r\n", 11U);
      }
      else
      {
        mhs_port_write_raw((const uint8_t *)"TOGGLE:OFF\r\n", 12U);
      }
      break;
    case 0x00U:
      if (g_led_state != 0)
      {
        mhs_port_write_raw((const uint8_t *)"STATE:ON\r\n", 10U);
      }
      else
      {
        mhs_port_write_raw((const uint8_t *)"STATE:OFF\r\n", 11U);
      }
      break;
    default:
      mhs_port_write_raw((const uint8_t *)"ERR\r\n", 5U);
      break;
  }
}

/* ==========================================================================
 *  传输层回调（由 mhs_port.c 调）
 * ========================================================================== */
void mhs_app_on_frame(uint8_t cmd, uint8_t seq, const uint8_t *pl, uint16_t len)
{
  blink_start(1U, HAL_GetTick());        /* 闪 1 下 = 收到一帧合法帧 */
  dispatch(cmd, seq, pl, len);
}

void mhs_app_on_frame_error(uint8_t seq, uint8_t source)
{
  switch (source)
  {
    case MHS_ERR_SRC_CRC:
      g_err_crc++;
      blink_start(2U, HAL_GetTick());
      /* 拒，但一定要有应答，不能静默 —— 主机在等这一帧 */
      send_error(seq, ERR_FRAME, 0U);
      break;
    case MHS_ERR_SRC_LEN:
      g_err_frame++;
      blink_start(4U, HAL_GetTick());
      break;
    case MHS_ERR_SRC_TIMEOUT:
      g_err_frame++;
      blink_start(2U, HAL_GetTick());
      break;
    default:
      break;
  }
}

void mhs_app_on_stray_byte(uint8_t b)
{
  legacy_byte(b);
}

/* ==========================================================================
 *  初始化与轮询
 * ========================================================================== */
void mhs_app_init(void)
{
  g_dev_state   = S_IDLE;
  g_led_state   = 0;
  g_lease.active  = 0U;             /* 上电没人接管，AUTO 模式 */
  g_lease.id      = 0U;
  g_lease.host_id = 0U;
  g_lease.ms      = LEASE_MS_DEFAULT;
  g_lease.ts      = 0U;
  g_err_lease     = 0U;
  g_blink.phase = 0U;
  g_blink.remain = 0U;
  led_raw(0U);

  /* L0 上电自检：CRC 算法对不对。错了就常亮死等 —— 先修算法，别去查协议 */
  if (mhs_port_crc16((const uint8_t *)"123456789", 9U) != 0x29B1U)
  {
    g_dev_state = S_FAULT;
    led_raw(1U);
    while (1) { }
  }
  blink_start(1U, HAL_GetTick());        /* 闪 1 下 = 自检通过，可以开始收帧了 */

  mhs_port_write_raw((const uint8_t *)"READY\r\n", 7U);
}

void mhs_app_poll(void)
{
  uint32_t now = HAL_GetTick();

  blink_tick(now);

  /* 租约超时回落：到点还没收到心跳就自动作废，绝不卡在「等 Agent」。
     减法比较天然抗 tick 溢出（无符号回绕），不用管 49 天一圈 */
  if ((g_lease.active != 0U) && ((uint32_t)(now - g_lease.ts) > (uint32_t)g_lease.ms))
  {
    g_lease.active = 0U;
    g_err_lease++;
    g_dev_state = (g_led_state != 0) ? (uint8_t)S_RUNNING : (uint8_t)S_IDLE;
    blink_start(7U, now);
  }
}
