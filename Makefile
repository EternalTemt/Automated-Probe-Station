PY := .asp_env/bin/python
.DEFAULT_GOAL := help

.PHONY: help install run test clean-data stm32-gui

help: ## Показать список доступных команд
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-12s %s\n", $$1, $$2}'

install: ## Создать .asp_env и поставить зависимости из requirements.txt
	if [ ! -d .asp_env ]; then python3 -m venv .asp_env; fi
	$(PY) -m pip install -r requirements.txt

# Если найдутся любители запускать программу через Windoes, то вам пригодятся команды
# 	py -m venv .asp_env_win
# 	.\.asp_env_win\Scripts\python.exe -m pip install -r requirements.txt
#   .\.asp_env_win\Scripts\python.exe demo\main.py

run: ## Запустить GUI; данные сохраняются в demo/data/
	$(PY) demo/main.py

stm32-gui: ## Отправлять STM32 PING/SET/RESET из GUI; порт выбирается вручную
	$(PY) tools/stm32_gui.py

# test: ## Headless-проверка всего сценария без железа и дисплея
# 	QT_QPA_PLATFORM=offscreen $(PY) -u demo/smoke_check.py

clean-data: ## Очистить demo/data/ от результатов прогонов
	rm -rf demo/data/*
