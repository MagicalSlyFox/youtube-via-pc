# Диагностика

## Быстрые проверки

На ПК (обычный PowerShell):

```
Get-Content .\pc\yt_sni_proxy.log -Tail 30
Get-Content .\pc\yt_dashboard.log -Tail 30
Get-Content C:\Users\Public\yt-via-pc-install.log -Tail 50
Get-NetTCPConnection -LocalPort 8443,8090 -State Listen
Get-ScheduledTask -TaskName "YoutubeViaPcProxy","YoutubeViaPcDashboard"
Get-Content .\pc\config.json -Raw
```

На MikroTik:

```
/ip firewall nat print stats where comment="phone-youtube-sni-proxy"
/ip firewall filter print stats where comment="phone-youtube-block-quic"
/ipv6 firewall filter print stats where comment="phone-block-ipv6"
/ip firewall address-list print where list=yt
/ip dns static print where comment="user-youtube-doh"
/ip firewall connection print where src-address=10.88.63.7
```

## Панель

| Проблема | Причина / действие |
|---|---|
| Страница не открывается | Задача `YoutubeViaPcDashboard` не Running, порт 8090 занят/не слушается, правило `ytpc-dashboard-in` отсутствует, 8090 закрыт фаерволом. Смотри `yt-via-pc-install.log`. |
| Общий статус «Прокси не работает» | Порт 8443 не слушается. Кнопка перезапуска или `Stop-ScheduledTask` + `Start-ScheduledTask`, затем `yt_sni_proxy.log`. |
| «3011 не отвечает» | Неверный `router_password`/`router_user`, WinBox 8291 закрыт фаерволом MikroTik или не тот `router_host`. Проверь `wb_driver.py` вручную. |
| «Перехват на 3011 отключён» | Не импортирован `mikrotik/setup.rsc` или правила удалены. Импортируй заново. |
| «zapret не запущен» | Не запущен `winws2`. Перезапусти zapret на ПК. |
| Карточка задачи «нет данных» | Панель запущена не как SYSTEM или задача переименована. Проверь `task_proxy_name` и установку. |
| Кнопка перезапуска не работает | Панель не имеет прав остановить задачу или задача называется иначе. Запускай панель как SYSTEM (install.ps1) и проверь `task_proxy_name`. |

## SNI-прокси

- Лог: `pc/yt_sni_proxy.log`. Строки `denied` означают SNI вне allowlist; приложение может
  ругаться на такие запросы, но для YouTube это обычно аналитика.
- `closed ... first=... status_client_up=... status_up_client=...`:
  - `eof` — штатное закрытие;
  - `err:ConnectionResetError` — сброс TCP;
  - `cancelled` — вторая сторона закрыта по таймауту/ошибке.
- Если в логе `upstream connect failed`, проверь интернет ПК и DNS.
- Если порт 8443 занят другим процессом, измени `proxy_port` в `config.json` и переустанови.
- Если журнал не создаётся, проверь права на запись в каталог `pc` у SYSTEM.

## MikroTik

- `/import` остановился с ошибкой: проверь, что файл загружен в корень Files и что синтаксис
  не изменён; переменные в начале `setup.rsc` должны быть строками в кавычках.
- Счётчики NAT не растут: проверь, что телефон действительно подключён к этому WireGuard,
  а его `src-address` совпадает с `ytPhone4`.
- В списке `yt` только домены и нет динамических IP: проверь DNS на роутере
  (`/ip dns print`, `/resolve youtube.com`); RouterOS должен резолвить домены для address-list.
- В `/ip firewall nat print` правило стоит ниже другого dstnat: setup использует
  `place-before=0`; проверь порядок правил и перемести `phone-youtube-sni-proxy` наверх.
- После `setup.rsc` пропал другой доступ: скрипт не должен менять чужие правила; проверь
  комментарии удаляемых правил. Проект использует только `phone-youtube-sni-proxy`,
  `phone-youtube-block-quic`, `phone-block-ipv6`, `user-youtube-doh` и список `yt`.

## Телефон / YouTube

- **NXDOMAIN / DNS_PROBE_FINISHED_NXDOMAIN.** Обнови DoH A‑записи для youtube.com / www /
  m в `mikrotik/setup.rsc`, импортируй заново и выключи/включи WireGuard на телефоне.
  Убедись, что `-Private DNS` в Android выключен.
- **Долгий старт, IPv6‑таймауты.** Проверь правило `phone-block-ipv6` и IPv6‑адрес телефона.
- **`connecttimeout` к `rrN---sn-....googlevideo.com`.** IP этого хоста не попал в `yt`.
  Разреши имя на ПК (`nslookup`) и добавь его /24 или IP в `setup.rsc`.
- **YouTube не грузится, но интернет есть.** Проверь zapret, логи SNI‑прокси, DNS‑записи,
  counters NAT. Попробуй переключить WireGuard выкл/вкл.
- **Пауза 4–5 секунд при переключении ролика.** Известное ограничение первого Onesie‑запроса;
  в логе прокси первым приходит `first=up_client ... eof` от сервера. См. `ARCHITECTURE.md`.
- **Приложение закрывали/ставили на паузу вручную?** Это не делает панель; панель только
  перезапускает SNI‑прокси. Она не отправляет команды на телефон.

## Python и зависимости

```
python --version
python -m pip install -r pc\requirements.txt
python pc\yt_dashboard.py        # запуск панели вручную для отладки (Ctrl+C для остановки)
python pc\yt_sni_proxy.py 8444   # тестовый прокси на другом порту
```

При ручном запуске панели на 8090 сначала останови задачу `YoutubeViaPcDashboard`,
иначе порт будет занят. Проверка MikroTik вручную:

```
python pc\wb_driver.py 10.77.31.1 "/ip firewall nat print stats where comment=phone-youtube-sni-proxy"
```

Пароль берётся из `pc/config.json` или `MIKROTIK_PASSWORD`; в командной строке его указывать не нужно.

## Полный сброс

1. `mikrotik/rollback.rsc` на 3011.
2. `pc/uninstall.ps1` на ПК (elevated).
3. Заново заполнить `config.json`, импортировать `setup.rsc`, выполнить `install.ps1`.
