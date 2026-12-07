# Запуск с реальными данными Binance

## Установка зависимостей

```bash
pip install -r requirements.txt
```

## Проверка подключения к Binance

```bash
python3 test_binance.py
```

## Запуск анализа

### Базовый запуск (ETH, 4h)

```bash
python3 run_real.py --asset ETH --timeframes 4h
```

### Анализ нескольких таймфреймов

```bash
python3 run_real.py --asset ETH --timeframes 15m,4h,1d
```

### Анализ SOL

```bash
python3 run_real.py --asset SOL --timeframes 4h,1d
```

### С экспортом в JSON

```bash
python3 run_real.py --asset ETH --timeframes 4h,1d --export-json --output signals.json
```

### С настройкой минимальной уверенности

```bash
python3 run_real.py --asset ETH --timeframes 4h --min-confidence 0.7
```

## Параметры

- `--asset` - актив (ETH, SOL)
- `--timeframes` - таймфреймы через запятую (15m, 4h, 1d, 1M)
- `--min-confidence` - минимальная уверенность сигнала (0.0-1.0)
- `--export-json` - экспортировать результаты в JSON
- `--output` - путь к файлу вывода
- `--limit` - количество свечей для загрузки (по умолчанию 500)
- `--config` - путь к конфигурационному файлу

## Примеры использования

### Полный анализ ETH на всех таймфреймах

```bash
python3 run_real.py --asset ETH --timeframes 15m,4h,1d,1M --export-json
```

### Анализ с высокой уверенностью

```bash
python3 run_real.py --asset ETH --timeframes 4h --min-confidence 0.8 --export-json
```

### Загрузка большего количества данных

```bash
python3 run_real.py --asset ETH --timeframes 1d --limit 1000
```


## Фоновый запуск (launchd)

Цикл скринера + трекер TP/SL работают как сервис: стартуют при входе в систему,
перезапускаются при падении, `caffeinate` не даёт Mac уснуть.

```bash
ops/service.sh install    # установить и запустить (после правки ops/*.plist — повторить)
ops/service.sh status     # состояние и pid
ops/service.sh restart    # перезапустить (нужно после правок кода)
ops/service.sh stop       # остановить до следующего входа в систему
ops/service.sh uninstall  # убрать автозапуск
```

Логи: `logs/screener.log` (ротация 10 × 10 МБ), падения процесса — `logs/launchd.out`.
Подробные построчные индикаторы по каждому активу — `LOG_LEVEL=DEBUG`.

## Веб-страница «Полки продавцов и покупателей»

Отдельный процесс, скринер не трогает и в БД не пишет:

```bash
.venv/bin/python shelves_web.py            # http://127.0.0.1:8787
.venv/bin/python shelves_web.py --port 9000
```

По выбранной монете из `config.yaml` показывает плотности стакана Binance
(продавцы сверху, покупатели снизу) и уровни с графика с пометкой, стоит ли
на уровне объём в стакане. Сверху — свечной график с этими уровнями и тепловой
картой ликвидаций (оценка по росту открытого интереса фьючерсов Binance за ~21 день,
не биржевые данные; отключается галочкой).
Вторая страница, http://127.0.0.1:8787/results — результаты тестов: paper-тест (сделки и
открытые сигналы из базы, включая бэкапы), бэктесты из `data/backtest*.json` и исследование
стратегий из `data/research_spot.json`. База открывается только на чтение. Обновление раз в 10 секунд, лог — `logs/shelves_web.log`.
