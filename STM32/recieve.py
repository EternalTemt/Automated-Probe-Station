import glob
import sys
import time
import serial

# Автоматически ищем первый подключенный usbmodem
ports = glob.glob("/dev/cu.usbmodem*")
if not ports:
    print("Ошибка: плата не найдена в /dev/cu.usbmodem*")
    sys.exit(1)

port = ports[0]
print(f"Подключаюсь к {port}...")

with serial.Serial(port, 115200, timeout=1.0) as s:
    time.sleep(0.2)  # Даём STM32 время на инициализацию после открытия порта
    print("Готово! Введите команду (например: PING, SET 1 1, STATUS, DOOR). Выход: Ctrl+C")
    
    while True:
        try:
            cmd = input("> ").strip()
            if not cmd:
                continue
            
            s.write((cmd + "\r").encode())
            response = s.readline().decode(errors="ignore").strip()
            
            if response:
                print(response)
            else:
                print("(нет ответа от платы)")
                
        except KeyboardInterrupt:
            print("\nВыход.")
            break

