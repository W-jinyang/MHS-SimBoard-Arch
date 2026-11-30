/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : USART1 指令状态机 demo（PC13 板载指示灯）
  ******************************************************************************
  * 协议（单字节指令，115200 8N1，PA9=TX / PA10=RX）
  *   0x01 -> 灯亮      应答 "ON\r\n"
  *   0x02 -> 灯灭      应答 "OFF\r\n"
  *   0x03 -> 翻转      应答 "TOGGLE:ON\r\n" / "TOGGLE:OFF\r\n"
  *   0x00 -> 查状态    应答 "STATE:ON\r\n" / "STATE:OFF\r\n"
  *   其它 -> 丢弃      应答 "ERR:0xNN\r\n"
  *
  * 上电发 "READY\r\n"，默认态 LED_OFF（PC13 高电平，板载灯灭）。
  * 注意：不再接管 PA13（SWDIO），保留 SWD 下载/调试能力。
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"

/* USER CODE BEGIN Includes */

/* USER CODE END Includes */

/* USER CODE BEGIN PD */
/* 指令码 —— 与上位机 config.MOTOR_CMD 保持一致 */
#define CMD_LED_ON    0x01U
#define CMD_LED_OFF   0x02U
#define CMD_LED_TOGGLE 0x03U
#define CMD_LED_QUERY 0x00U
/* USER CODE END PD */

/* USER CODE BEGIN PV */
/* 灯的状态机：只有这两个状态，任何指令都只是状态迁移 */
typedef enum
{
  LED_STATE_OFF = 0,
  LED_STATE_ON  = 1
} LedState_t;

static volatile LedState_t g_led_state = LED_STATE_OFF;

/* 接收状态机：等待指令 -> 执行 -> 应答 -> 回到等待 */
typedef enum
{
  RX_WAIT_CMD = 0,
  RX_EXEC_CMD,
  RX_REPLY
} RxState_t;

static volatile RxState_t g_rx_state = RX_WAIT_CMD;
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
static void MX_GPIO_Init(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* USER CODE BEGIN 0 */
static void Uart1_Init(void)
{
  RCC->APB2ENR |= RCC_APB2ENR_USART1EN;
  USART1->CR1 = 0U;
  USART1->BRR = 0x0271U;                        /* 72MHz / 115200 = 625 */
  USART1->CR1 = USART_CR1_UE | USART_CR1_TE | USART_CR1_RE;
}

static void Uart1_Send(const char *s)
{
  while (*s != '\0')
  {
    while ((USART1->SR & USART_SR_TXE) == 0U) { }
    USART1->DR = (uint32_t)(uint8_t)(*s++);
  }
}

/* 状态迁移的唯一出口：状态变了，引脚才跟着变 */
static void Led_Apply(LedState_t st)
{
  g_led_state = st;
  /* Blue Pill 板载 LED 接 PC13，低电平点亮 */
  if (st == LED_STATE_ON)
  {
    HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, GPIO_PIN_RESET);
  }
  else
  {
    HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, GPIO_PIN_SET);
  }
}
/* USER CODE END 0 */

int main(void)
{
  /* USER CODE BEGIN 1 */

  /* USER CODE END 1 */

  HAL_Init();
  SystemClock_Config();
  MX_GPIO_Init();

  /* USER CODE BEGIN 2 */
  Uart1_Init();
  Led_Apply(LED_STATE_OFF);            /* 上电默认灯灭 */
  Uart1_Send("READY\r\n");
  /* USER CODE END 2 */

  while (1)
  {
    /* USER CODE BEGIN 3 */
    switch (g_rx_state)
    {
      case RX_WAIT_CMD:
        if ((USART1->SR & USART_SR_RXNE) != 0U)
        {
          uint8_t cmd = (uint8_t)(USART1->DR & 0xFFU);
          g_rx_state = RX_EXEC_CMD;
          /* 把刚收到的字节先缓存起来，下一拍执行（保证"收到就一定有应答"） */
          (void)cmd;
          /* 指令立即执行，避免悬空状态 */
          switch (cmd)
          {
            case CMD_LED_ON:
              Led_Apply(LED_STATE_ON);
              Uart1_Send("ON\r\n");
              break;
            case CMD_LED_OFF:
              Led_Apply(LED_STATE_OFF);
              Uart1_Send("OFF\r\n");
              break;
            case CMD_LED_TOGGLE:
              Led_Apply(g_led_state == LED_STATE_ON ? LED_STATE_OFF : LED_STATE_ON);
              Uart1_Send(g_led_state == LED_STATE_ON ? "TOGGLE:ON\r\n" : "TOGGLE:OFF\r\n");
              break;
            case CMD_LED_QUERY:
              Uart1_Send(g_led_state == LED_STATE_ON ? "STATE:ON\r\n" : "STATE:OFF\r\n");
              break;
            default:
            {
              char buf[16];
              buf[0] = 'E'; buf[1] = 'R'; buf[2] = 'R'; buf[3] = ':'; buf[4] = '0'; buf[5] = 'x';
              buf[6] = (char)("0123456789ABCDEF"[(cmd >> 4) & 0x0FU]);
              buf[7] = (char)("0123456789ABCDEF"[cmd & 0x0FU]);
              buf[8] = '\r'; buf[9] = '\n'; buf[10] = '\0';
              Uart1_Send(buf);
              break;
            }
          }
          g_rx_state = RX_WAIT_CMD;
        }
        break;

      case RX_EXEC_CMD:
      case RX_REPLY:
      default:
        g_rx_state = RX_WAIT_CMD;      /* 兜底：状态机永远能回到等待 */
        break;
    }
  }
  /* USER CODE END 3 */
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

  /* PC13：板载 LED，先给高（灭） */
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
