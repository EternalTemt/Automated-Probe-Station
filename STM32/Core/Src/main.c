/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "usb_device.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include "usbd_cdc_if.h"
#include <string.h>
#include <stdio.h>
/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */

/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/

/* USER CODE BEGIN PV */
volatile uint8_t cmd_ready;
char cmd_buffer[CMD_BUFFER_SIZE];
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
static void MX_GPIO_Init(void);
static void MX_SPI1_Init(void);
static void MX_SPI2_Init(void);
static void MX_USART2_UART_Init(void);
static void MX_USART3_UART_Init(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
#define IS_DOOR_OPEN() (LL_GPIO_IsInputPinSet(GPIOB, LL_GPIO_PIN_0) == 0) 

#define RELAY_PULSE_MS 100 // TODO: make clean && make && make flash
#define INVERT_MASK_A  0x00
#define INVERT_MASK_B  0x08

#define MCP_OPCODE_WRITE 0x40  // Команда записи
#define MCP_REG_IODIRA   0x00  // Регистр направления Порта A (0 = выход, 1 = вход)
#define MCP_REG_IODIRB   0x01  // Регистр направления Порта B (0 = выход, 1 = вход)
#define MCP_REG_OLATA    0x14  // Выходы Порта A
#define MCP_REG_OLATB    0x15  // Выходы Порта B

// {chip (0=D5/SPI2, 1=D6/SPI1), mask_set (_P), mask_rst (_N)}
static const uint8_t relay_cfg[16][3] = {
  // Сторона A (0..7 -> OLATA)
  {0, 0x01, 0x02},
  {0, 0x04, 0x08},
  {1, 0x10, 0x20},
  {1, 0x40, 0x80},
  {0, 0x10, 0x20},
  {0, 0x40, 0x80},
  {1, 0x01, 0x02},
  {1, 0x04, 0x08},
  // Сторона B (8..15 -> OLATB)
  {0, 0x02, 0x01},
  {0, 0x08, 0x04},
  {1, 0x20, 0x10},
  {1, 0x80, 0x40},
  {0, 0x20, 0x10},
  {0, 0x80, 0x40},
  {1, 0x02, 0x01},
  {1, 0x08, 0x04} 
};

static uint8_t active_pin_a = 0;
static uint8_t active_pin_b = 0;

// Функция для записи одного байта в SPI
static inline void SPI_LL_WriteByte(SPI_TypeDef *SPIx, uint8_t byte)
{
  while (!LL_SPI_IsActiveFlag_TXE(SPIx)); // Ждём, пока буфер передачи не станет пустым
  LL_SPI_TransmitData8(SPIx, byte); // Передаём байт
  while (LL_SPI_IsActiveFlag_BSY(SPIx)); // Ждём, пока SPI не завершит передачу
}

// Запись в микросхему D5 (Канал A: SPI2, CS = PB12)
void MCP_A_WriteReg(uint8_t reg_addr, uint8_t data)
{
  LL_GPIO_ResetOutputPin(GPIOB, LL_GPIO_PIN_12); // Опускаем CS_A (PB12) в 0
  LL_mDelay(1);
  SPI_LL_WriteByte(SPI2, MCP_OPCODE_WRITE);
  SPI_LL_WriteByte(SPI2, reg_addr);
  SPI_LL_WriteByte(SPI2, data);
  LL_mDelay(1);
  LL_GPIO_SetOutputPin(GPIOB, LL_GPIO_PIN_12);   // Поднимаем CS_A (PB12) в 1
}

// Запись в микросхему D6 (Канал B: SPI1, CS = PA4)
void MCP_B_WriteReg(uint8_t reg_addr, uint8_t data)
{
  LL_GPIO_ResetOutputPin(GPIOA, LL_GPIO_PIN_4);  // Опускаем CS_B (PA4) в 0
  LL_mDelay(1);
  SPI_LL_WriteByte(SPI1, MCP_OPCODE_WRITE);
  SPI_LL_WriteByte(SPI1, reg_addr);
  SPI_LL_WriteByte(SPI1, data);
  LL_mDelay(1);
  LL_GPIO_SetOutputPin(GPIOA, LL_GPIO_PIN_4);    // Поднимаем CS_B (PA4) в 1
}

void MCP23S17_Init(void)
{
  // 1. Включаем оба модуля SPI, если они ещё не включены
  if (!LL_SPI_IsEnabled(SPI1)) LL_SPI_Enable(SPI1);
  if (!LL_SPI_IsEnabled(SPI2)) LL_SPI_Enable(SPI2);

  // 2. Переводим оба пина CS в исходное состояние (1)
  LL_GPIO_SetOutputPin(GPIOB, LL_GPIO_PIN_12); // CS_A (SPI2)
  LL_GPIO_SetOutputPin(GPIOA, LL_GPIO_PIN_4);  // CS_B (SPI1)

  // 3. Сначала сбрасываем защёлки выходов в 0 (драйверы DRV8835 в покое)
  MCP_A_WriteReg(MCP_REG_OLATA, 0x00);
  MCP_B_WriteReg(MCP_REG_OLATA, 0x00);
  MCP_A_WriteReg(MCP_REG_OLATB, 0x00);
  MCP_B_WriteReg(MCP_REG_OLATB, 0x00);
  //LL_mDelay(RELAY_PULSE_MS);
  // 4. Теперь настраиваем порты A и B обеих микросхем как выходы
  MCP_A_WriteReg(MCP_REG_IODIRA, 0x00);
  MCP_A_WriteReg(MCP_REG_IODIRB, 0x00);
  MCP_B_WriteReg(MCP_REG_IODIRA, 0x00);
  MCP_B_WriteReg(MCP_REG_IODIRB, 0x00);
}

void Relay_Pulse(uint8_t idx, uint8_t state)
{
  if (idx >= 16) return;

  uint8_t chip = relay_cfg[idx][0];
  uint8_t reg  = (idx < 8) ? MCP_REG_OLATA : MCP_REG_OLATB;
  uint8_t mask = state ? relay_cfg[idx][1] : relay_cfg[idx][2];

  if (chip == 0)
  {
    MCP_A_WriteReg(reg, mask);
    LL_mDelay(RELAY_PULSE_MS);
    MCP_A_WriteReg(reg, 0x00);
  }
  else
  {
    MCP_B_WriteReg(reg, mask);
    LL_mDelay(RELAY_PULSE_MS);
    MCP_B_WriteReg(reg, 0x00);
  }
}

void Relay_ResetAll(void)
{
  for (uint8_t i = 0; i < 16; i++)
  {
    Relay_Pulse(i, 0);
  }
  active_pin_a = 1;
  active_pin_b = 1;
}

static void Route_Side(uint8_t base_idx, uint8_t pin, uint8_t inv_mask)
{
  uint8_t p  = pin - 1;
  uint8_t b3 = (p >> 3) & 1;
  uint8_t b2 = (p >> 2) & 1;
  uint8_t b1 = (p >> 1) & 1;
  uint8_t b0 = p & 1;

  Relay_Pulse(base_idx + 0,            b3 ^ ((inv_mask >> 0) & 1));
  Relay_Pulse(base_idx + 1,            b2 ^ ((inv_mask >> 1) & 1));
  Relay_Pulse(base_idx + 2 + b3,       b1 ^ ((inv_mask >> 2) & 1));
  Relay_Pulse(base_idx + 4 + (p >> 2), b0 ^ ((inv_mask >> 3) & 1));
}

void Route_PogoPair(uint8_t pin_a, uint8_t pin_b)
{
  Route_Side(0, pin_a, INVERT_MASK_A);
  Route_Side(8, pin_b, INVERT_MASK_B);
  active_pin_a = pin_a;
  active_pin_b = pin_b;
}

void Handle_Command(char *cmd)
{
  char resp[64];

  if (strcmp(cmd, "PING") == 0)
  {
    int len = snprintf(resp, sizeof(resp), "PONG\r\n");
    CDC_Transmit_FS((uint8_t *)resp, (uint16_t)len);
  }
  else if (strncmp(cmd, "SET ", 4) == 0)
  {
    int pa = 0, pb = 0;
    if (sscanf(&cmd[4], "%d %d", &pa, &pb) == 2 && pa >= 1 && pa <= 16 && pb >= 1 && pb <= 16)
    {
      Route_PogoPair((uint8_t)pa, (uint8_t)pb);
      int len = snprintf(resp, sizeof(resp), "OK: SET A%d B%d\r\n", pa, pb);
      CDC_Transmit_FS((uint8_t *)resp, (uint16_t)len);
    }
    else
    {
      int len = snprintf(resp, sizeof(resp), "ERR: Use SET <1..16> <1..16>\r\n");
      CDC_Transmit_FS((uint8_t *)resp, (uint16_t)len);
    }
  }
  else if (strcmp(cmd, "DOOR") == 0)
  {
    uint8_t opened = IS_DOOR_OPEN() ? 1 : 0;
    int len = snprintf(resp, sizeof(resp), "DOOR: %u\r\n", opened);
    CDC_Transmit_FS((uint8_t *)resp, (uint16_t)len);
  }
  
  else if (strcmp(cmd, "STATUS") == 0)
  {
    uint8_t opened = IS_DOOR_OPEN() ? 1 : 0;
    int len = snprintf(resp, sizeof(resp), "STATUS: A%u B%u DOOR=%u\r\n", active_pin_a, active_pin_b, opened);
    CDC_Transmit_FS((uint8_t *)resp, (uint16_t)len);
  }
  
  else
  {
    int len = snprintf(resp, sizeof(resp), "ERR: Unknown command\r\n");
    CDC_Transmit_FS((uint8_t *)resp, (uint16_t)len);
  }
}

/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{

  /* USER CODE BEGIN 1 */

  /* USER CODE END 1 */

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */

  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */

  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_USB_DEVICE_Init();
  MX_SPI1_Init();
  MX_SPI2_Init();
  MX_USART2_UART_Init();
  MX_USART3_UART_Init();
  /* USER CODE BEGIN 2 */
  MCP23S17_Init();
  Relay_ResetAll();
  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
    if (cmd_ready)
    {
      Handle_Command(cmd_buffer);
      cmd_ready = 0;
    }
  }
  /* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  LL_FLASH_SetLatency(LL_FLASH_LATENCY_1);
  while(LL_FLASH_GetLatency()!= LL_FLASH_LATENCY_1)
  {
  }
  LL_RCC_HSE_EnableBypass();
  LL_RCC_HSE_Enable();

   /* Wait till HSE is ready */
  while(LL_RCC_HSE_IsReady() != 1)
  {

  }
  LL_RCC_PLL_ConfigDomain_SYS(LL_RCC_PLLSOURCE_HSE_DIV_1, LL_RCC_PLL_MUL_6);
  LL_RCC_PLL_Enable();

   /* Wait till PLL is ready */
  while(LL_RCC_PLL_IsReady() != 1)
  {

  }
  LL_RCC_SetAHBPrescaler(LL_RCC_SYSCLK_DIV_1);
  LL_RCC_SetAPB1Prescaler(LL_RCC_APB1_DIV_2);
  LL_RCC_SetAPB2Prescaler(LL_RCC_APB2_DIV_1);
  LL_RCC_SetSysClkSource(LL_RCC_SYS_CLKSOURCE_PLL);

   /* Wait till System clock is ready */
  while(LL_RCC_GetSysClkSource() != LL_RCC_SYS_CLKSOURCE_STATUS_PLL)
  {

  }
  LL_SetSystemCoreClock(48000000);

   /* Update the time base */
  if (HAL_InitTick (TICK_INT_PRIORITY) != HAL_OK)
  {
    Error_Handler();
  }
  LL_RCC_SetUSBClockSource(LL_RCC_USB_CLKSOURCE_PLL);
}

/**
  * @brief SPI1 Initialization Function
  * @param None
  * @retval None
  */
static void MX_SPI1_Init(void)
{

  /* USER CODE BEGIN SPI1_Init 0 */

  /* USER CODE END SPI1_Init 0 */

  LL_SPI_InitTypeDef SPI_InitStruct = {0};

  LL_GPIO_InitTypeDef GPIO_InitStruct = {0};

  /* Peripheral clock enable */
  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_SPI1);

  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOA);
  /**SPI1 GPIO Configuration
  PA5   ------> SPI1_SCK
  PA7   ------> SPI1_MOSI
  */
  GPIO_InitStruct.Pin = LL_GPIO_PIN_5|LL_GPIO_PIN_7;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_ALTERNATE;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /* USER CODE BEGIN SPI1_Init 1 */

  /* USER CODE END SPI1_Init 1 */
  /* SPI1 parameter configuration*/
  SPI_InitStruct.TransferDirection = LL_SPI_FULL_DUPLEX;
  SPI_InitStruct.Mode = LL_SPI_MODE_MASTER;
  SPI_InitStruct.DataWidth = LL_SPI_DATAWIDTH_8BIT;
  SPI_InitStruct.ClockPolarity = LL_SPI_POLARITY_LOW;
  SPI_InitStruct.ClockPhase = LL_SPI_PHASE_1EDGE;
  SPI_InitStruct.NSS = LL_SPI_NSS_SOFT;
  SPI_InitStruct.BaudRate = LL_SPI_BAUDRATEPRESCALER_DIV8;
  SPI_InitStruct.BitOrder = LL_SPI_MSB_FIRST;
  SPI_InitStruct.CRCCalculation = LL_SPI_CRCCALCULATION_DISABLE;
  SPI_InitStruct.CRCPoly = 10;
  LL_SPI_Init(SPI1, &SPI_InitStruct);
  /* USER CODE BEGIN SPI1_Init 2 */

  /* USER CODE END SPI1_Init 2 */

}

/**
  * @brief SPI2 Initialization Function
  * @param None
  * @retval None
  */
static void MX_SPI2_Init(void)
{

  /* USER CODE BEGIN SPI2_Init 0 */

  /* USER CODE END SPI2_Init 0 */

  LL_SPI_InitTypeDef SPI_InitStruct = {0};

  LL_GPIO_InitTypeDef GPIO_InitStruct = {0};

  /* Peripheral clock enable */
  LL_APB1_GRP1_EnableClock(LL_APB1_GRP1_PERIPH_SPI2);

  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOB);
  /**SPI2 GPIO Configuration
  PB13   ------> SPI2_SCK
  PB15   ------> SPI2_MOSI
  */
  GPIO_InitStruct.Pin = LL_GPIO_PIN_13|LL_GPIO_PIN_15;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_ALTERNATE;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  /* USER CODE BEGIN SPI2_Init 1 */

  /* USER CODE END SPI2_Init 1 */
  /* SPI2 parameter configuration*/
  SPI_InitStruct.TransferDirection = LL_SPI_FULL_DUPLEX;
  SPI_InitStruct.Mode = LL_SPI_MODE_MASTER;
  SPI_InitStruct.DataWidth = LL_SPI_DATAWIDTH_8BIT;
  SPI_InitStruct.ClockPolarity = LL_SPI_POLARITY_LOW;
  SPI_InitStruct.ClockPhase = LL_SPI_PHASE_1EDGE;
  SPI_InitStruct.NSS = LL_SPI_NSS_SOFT;
  SPI_InitStruct.BaudRate = LL_SPI_BAUDRATEPRESCALER_DIV4;
  SPI_InitStruct.BitOrder = LL_SPI_MSB_FIRST;
  SPI_InitStruct.CRCCalculation = LL_SPI_CRCCALCULATION_DISABLE;
  SPI_InitStruct.CRCPoly = 10;
  LL_SPI_Init(SPI2, &SPI_InitStruct);
  /* USER CODE BEGIN SPI2_Init 2 */

  /* USER CODE END SPI2_Init 2 */

}

/**
  * @brief USART2 Initialization Function
  * @param None
  * @retval None
  */
static void MX_USART2_UART_Init(void)
{

  /* USER CODE BEGIN USART2_Init 0 */

  /* USER CODE END USART2_Init 0 */

  LL_USART_InitTypeDef USART_InitStruct = {0};

  LL_GPIO_InitTypeDef GPIO_InitStruct = {0};

  /* Peripheral clock enable */
  LL_APB1_GRP1_EnableClock(LL_APB1_GRP1_PERIPH_USART2);

  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOA);
  /**USART2 GPIO Configuration
  PA2   ------> USART2_TX
  PA3   ------> USART2_RX
  */
  GPIO_InitStruct.Pin = LL_GPIO_PIN_2;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_ALTERNATE;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  GPIO_InitStruct.Pin = LL_GPIO_PIN_3;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_FLOATING;
  LL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /* USER CODE BEGIN USART2_Init 1 */

  /* USER CODE END USART2_Init 1 */
  USART_InitStruct.BaudRate = 115200;
  USART_InitStruct.DataWidth = LL_USART_DATAWIDTH_8B;
  USART_InitStruct.StopBits = LL_USART_STOPBITS_1;
  USART_InitStruct.Parity = LL_USART_PARITY_NONE;
  USART_InitStruct.TransferDirection = LL_USART_DIRECTION_TX_RX;
  USART_InitStruct.HardwareFlowControl = LL_USART_HWCONTROL_NONE;
  USART_InitStruct.OverSampling = LL_USART_OVERSAMPLING_16;
  LL_USART_Init(USART2, &USART_InitStruct);
  LL_USART_ConfigAsyncMode(USART2);
  LL_USART_Enable(USART2);
  /* USER CODE BEGIN USART2_Init 2 */

  /* USER CODE END USART2_Init 2 */

}

/**
  * @brief USART3 Initialization Function
  * @param None
  * @retval None
  */
static void MX_USART3_UART_Init(void)
{

  /* USER CODE BEGIN USART3_Init 0 */

  /* USER CODE END USART3_Init 0 */

  LL_USART_InitTypeDef USART_InitStruct = {0};

  LL_GPIO_InitTypeDef GPIO_InitStruct = {0};

  /* Peripheral clock enable */
  LL_APB1_GRP1_EnableClock(LL_APB1_GRP1_PERIPH_USART3);

  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOB);
  /**USART3 GPIO Configuration
  PB10   ------> USART3_TX
  PB11   ------> USART3_RX
  */
  GPIO_InitStruct.Pin = LL_GPIO_PIN_10;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_ALTERNATE;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  GPIO_InitStruct.Pin = LL_GPIO_PIN_11;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_FLOATING;
  LL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  /* USER CODE BEGIN USART3_Init 1 */

  /* USER CODE END USART3_Init 1 */
  USART_InitStruct.BaudRate = 115200;
  USART_InitStruct.DataWidth = LL_USART_DATAWIDTH_8B;
  USART_InitStruct.StopBits = LL_USART_STOPBITS_1;
  USART_InitStruct.Parity = LL_USART_PARITY_NONE;
  USART_InitStruct.TransferDirection = LL_USART_DIRECTION_TX_RX;
  USART_InitStruct.HardwareFlowControl = LL_USART_HWCONTROL_NONE;
  USART_InitStruct.OverSampling = LL_USART_OVERSAMPLING_16;
  LL_USART_Init(USART3, &USART_InitStruct);
  LL_USART_ConfigAsyncMode(USART3);
  LL_USART_Enable(USART3);
  /* USER CODE BEGIN USART3_Init 2 */

  /* USER CODE END USART3_Init 2 */

}

/**
  * @brief GPIO Initialization Function
  * @param None
  * @retval None
  */
static void MX_GPIO_Init(void)
{
  LL_GPIO_InitTypeDef GPIO_InitStruct = {0};
  /* USER CODE BEGIN MX_GPIO_Init_1 */
  
  /* USER CODE END MX_GPIO_Init_1 */

  /* GPIO Ports Clock Enable */
  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOD);
  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOA);
  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_GPIOB);

  /**/
  LL_GPIO_SetOutputPin(GPIOA, LL_GPIO_PIN_1|LL_GPIO_PIN_4);

  /**/
  LL_GPIO_SetOutputPin(GPIOB, LL_GPIO_PIN_1|LL_GPIO_PIN_12);

  /**/
  GPIO_InitStruct.Pin = LL_GPIO_PIN_1;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_OUTPUT;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_LOW;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /**/
  GPIO_InitStruct.Pin = LL_GPIO_PIN_4;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_OUTPUT;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  /**/
  GPIO_InitStruct.Pin = LL_GPIO_PIN_0;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_FLOATING;
  LL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  /**/
  GPIO_InitStruct.Pin = LL_GPIO_PIN_1;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_OUTPUT;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_LOW;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  /**/
  GPIO_InitStruct.Pin = LL_GPIO_PIN_12;
  GPIO_InitStruct.Mode = LL_GPIO_MODE_OUTPUT;
  GPIO_InitStruct.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  GPIO_InitStruct.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  LL_GPIO_Init(GPIOB, &GPIO_InitStruct);

  /* USER CODE BEGIN MX_GPIO_Init_2 */

  /* USER CODE END MX_GPIO_Init_2 */
}

/* USER CODE BEGIN 4 */

/* USER CODE END 4 */

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
  /* User can add his own implementation to report the HAL error return state */
  __disable_irq();
  while (1)
  {
  }
  /* USER CODE END Error_Handler_Debug */
}
#ifdef USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
  /* User can add his own implementation to report the file name and line number,
     ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */
