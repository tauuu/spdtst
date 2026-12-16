# VPN Speed Monitor (SOCKS5)

Небольшое веб-приложение для регулярной проверки скорости VPN/прокси, доступных по **SOCKS5**.  
Подходит для запуска в Docker / TrueNAS Scale и отдаёт удобные JSON-эндпоинты для Home Assistant.

## Возможности

- Периодическая проверка скорости по расписанию (интервал задаётся в **часах**)
- Несколько SOCKS5 прокси (имя + host/IP + порт, включение/выключение)
- Ручной запуск теста из GUI
- История измерений (SQLite)
- Сводка по последнему состоянию каждого прокси
- Эндпоинты для Home Assistant (`/api/ha/summary`, `/api/ha/proxy/<name>`)

## Как это работает

Для каждого прокси приложение скачивает тестовый объём данных через `socks5h://host:port` (по умолчанию с `https://speed.cloudflare.com/__down?bytes=...`) и считает:

- **Скорость скачивания (Mbps)**
- **Задержку до первого байта (ms)**
- Успех/ошибку и текст ошибки

Результаты сохраняются в `data/app.db`.

## Быстрый запуск (Docker Compose)

```bash
docker compose up -d --build
```

После запуска GUI будет доступен на:

- `http://<HOST>:8000/`

Данные (настройки и история) сохраняются в папку `./data`.

## Запуск на TrueNAS Scale (Custom App / Compose)

1. Создайте директорию для приложения, например `/mnt/tank/apps/vpn-speed-monitor`.
2. Скопируйте туда проект (или соберите образ и используйте свой compose).
3. Используйте `docker-compose.yml` из репозитория (порт `8000`, volume `./data:/data`).
4. Откройте веб-интерфейс по адресу `http://<TRUENAS-IP>:8000`.

> Примечание: контейнеру нужен доступ в интернет и сетевой доступ до ваших SOCKS5 прокси.

## Настройки GUI

- **Периодичность (часы)** — как часто запускать тест
- **Размер теста (МБ)** — сколько данных скачивать на один тест
- **Таймаут (сек)** — максимальное время ожидания на прокси
- **Лимит записей в БД** — сколько последних записей истории хранить (старые удаляются автоматически)
- **URL теста** — endpoint, поддерживающий параметр `bytes` (по умолчанию Cloudflare)
- **Прокси** — список `name / host / port / enabled`

В блоке истории есть кнопки:
- **Удалить историю прокси** — удаляет историю выбранного в фильтре прокси (полезно, если ошиблись в имени)
- **Очистить всю историю** — удаляет все записи истории, настройки прокси остаются

## API (для Home Assistant)

### Сводка по всем прокси
`GET /api/ha/summary`

Пример структуры ответа:

```json
{
  "status": "ok",
  "running": false,
  "next_run_at": "2026-12-16T12:00:00+00:00",
  "interval_hours": 6,
  "proxies": {
    "nl-vpn": {
      "name": "nl-vpn",
      "host": "10.0.0.5",
      "port": 1080,
      "enabled": true,
      "success": true,
      "download_mbps": 42.31,
      "latency_ms": 180.5,
      "last_test": "2026-12-16T06:00:00+00:00",
      "error": null
    }
  }
}
```

### Один прокси (последний результат + статистика)
`GET /api/ha/proxy/<NAME>`

Возвращает последний результат и агрегаты (`avg_mbps`, `min_mbps`, `max_mbps`, `samples`).

## Пример Home Assistant (REST sensor)

```yaml
# configuration.yaml
rest:
  - resource: http://<MONITOR-IP>:8000/api/ha/summary
    scan_interval: 300
    sensor:
      - name: "VPN NL Speed"
        value_template: "{{ value_json.proxies['nl-vpn'].download_mbps }}"
        unit_of_measurement: "Mbps"
        device_class: data_rate
        state_class: measurement
        json_attributes_path: "$.proxies['nl-vpn']"
        json_attributes:
          - name
          - host
          - port
          - success
          - latency_ms
          - last_test
          - error
```

Если имя прокси содержит пробелы/символы, удобнее использовать endpoint одного прокси:

```yaml
rest:
  - resource: http://<MONITOR-IP>:8000/api/ha/proxy/nl-vpn
    scan_interval: 300
    sensor:
      - name: "VPN NL Speed"
        value_template: "{{ value_json.download_mbps }}"
        unit_of_measurement: "Mbps"
        json_attributes:
          - success
          - latency_ms
          - last_test
          - error
          - avg_mbps
          - max_mbps
          - min_mbps
```

## Локальный запуск без Docker (для разработки)

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## Структура

```text
app/
  main.py        # FastAPI API + scheduler + static hosting
  storage.py     # SQLite config/results
  tester.py      # SOCKS5 speed test logic
  static/        # GUI (HTML/CSS/JS)
data/            # runtime data (created automatically / mounted volume)
Dockerfile
docker-compose.yml
```

## Примечания

- Для SOCKS5 используется `socks5h://` (DNS резолвится через прокси).
- Тест потребляет трафик (размер задаётся в настройках).
- Если прокси недоступен, в истории и в HA будет `success=false` и текст ошибки.
