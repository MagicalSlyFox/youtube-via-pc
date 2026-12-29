# YouTube via PC

**YouTube на телефоне через WireGuard → MikroTik → Windows‑ПК (SNI‑прокси + zapret) с веб‑панелью.**

Проект для ситуации, когда на телефоне работает WireGuard на домашний MikroTik, но YouTube
режется DPI. Трафик YouTube/Google заворачивается на ПК, где TLS/SNI‑прокси открывает
собственные соединения через zapret. MikroTik не приходится делать hairpin‑маршрутизацию
через ПК; на ПК не нужны WinNAT и IP‑forwarding.

> В публичном репозитории все IP-адреса, подсети и имена в примерах — **вымышленные**
> (RFC1918 и документационные диапазоны). Замените их на свои; рабочие значения храните
> только в `pc/config.json` и локальных файлах, которые не коммитятся.

## Схема

```
телефон 10.88.63.7 (WireGuard peer)
   │  WG
   ▼
MikroTik 10.77.31.1
   ├─ dstnat: TCP/443 из списка yt → ПК 10.77.31.24:8443
   ├─ reject: QUIC UDP/443 → чтобы клиент перешёл на TCP
   └─ reject: IPv6 телефона за пределы туннеля → чтобы не было 10‑с таймаутов
   │
   ▼
ПК 10.77.31.24:8443 — yt_sni_proxy.py
   ├─ читает SNI из TLS ClientHello (только Google/YouTube allowlist)
   ├─ открывает TCP к SNI:443 по IPv4
   └─ zapret (winws2) обходит DPI на исходящих соединениях ПК
   │
   ▼
YouTube / googlevideo
```

Почему не чистый L3‑маршрут через ПК: `mark-routing → ПК` без NAT на ПК ломается из‑за
особенностей conntrack RouterOS при возврате трафика через тот же интерфейс (hairpin).
WinNAT на той же Ethernet‑карте тоже не заработал. SNI‑прокси на ПК решает задачу на
уровне приложения и не требует менять WireGuard или сетевую схему ПК.

## Что в проекте

- **`mikrotik/setup.rsc`** — импортируемая конфигурация RouterOS 7: список `yt`,
  три правила и 22 статических A‑записи для youtube.com / www / m.
- **`mikrotik/rollback.rsc`** — снятие только этих правил.
- **`pc/yt_sni_proxy.py`** — TLS SNI pass‑through прокси (Python stdlib).
- **`pc/yt_dashboard.py` + `pc/yt_dashboard.html`** — веб‑панель состояния на порту 8090:
  статусы ПК/прокси/задачи/zapret/3011, счётчики, график, SNI, ошибки, лог и перезапуск прокси.
- **`pc/wb_driver.py` + `pc/winbox_terminal_client.py`** — опрос счётчиков MikroTik через WinBox (8291).
- **`pc/install.ps1`** — установка: зависимости Python, две задачи Windows (SYSTEM, автозапуск),
  правила фаервола, запуск и проверка портов.
- **`pc/uninstall.ps1`** — удаление задач и правил фаервола.
- **`pc/config.example.json`** — шаблон конфигурации; рабочий `pc/config.json` не коммитится.
- **`docs/`** — архитектура, панель, диагностика.

Проверялось на Windows 11, MikroTik RouterOS 7.x, Python 3.x, WireGuard Back‑to‑Home и zapret.

Проверка: `mikrotik/setup.rsc` импортирован на RouterOS 7.25.3
(`Script file loaded and executed successfully`, 43 статические записи `yt`, 22 DNS‑записи,
3 правила); `pc/install.ps1` зарегистрировал и запустил задачи, панель отдаёт статус,
кнопка перезапускает прокси. Временный тестовый HTTP‑сервер и его правило фаервола удалены.

## Требования

- Windows 10/11 на ПК: Python 3.10+ (для задач нужны `python.exe` и `pythonw.exe`),
  установленный и запущенный zapret (`winws2`) для обхода DPI.
- MikroTik RouterOS 7: включён WinBox (8291), есть пользователь с правами на firewall и DNS.
- WireGuard на MikroTik и телефон, IP‑адресация как в схеме (или поправьте конфиг/скрипты).
- Python‑пакеты для опроса MikroTik через WinBox: `pycryptodome`, `ecdsa` (см. `pc/requirements.txt`;
  `install.ps1` пытается установить их сам).
- ПК должен быть включён: без него YouTube/Google с телефона через этот WireGuard работать не будут.

## Быстрый старт

### 1. MikroTik

1. Откройте `mikrotik/setup.rsc` и проверьте переменные в начале файла:
   ```
   :local ytPhone4 "10.88.63.7/32"
   :local ytPhone6 "fd42:6b1d:9e57::7/128"
   :local ytPc4 "10.77.31.24"
   :local ytProxyPort "8443"
   ```
   Если ваши адреса/порт отличаются — поправьте здесь и в `pc/config.json`.
   Диапазон `203.0.113.0/24` в блоке `yt` — **заглушка** для локального Google Global Cache
   (TEST-NET-3); замените его на реальный /24 вашей сети (как найти — в `mikrotik/README.md`).
2. Загрузите `setup.rsc` в файлы роутера (WinBox → Files → drag & drop) или вставьте его
   содержимое в WinBox Terminal.
3. Выполните в терминале роутера:
   ```
   /import file-name=setup.rsc
   ```
4. Проверьте:
   ```
   /ip firewall nat print stats where comment="phone-youtube-sni-proxy"
   /ip firewall filter print stats where comment="phone-youtube-block-quic"
   /ipv6 firewall filter print stats where comment="phone-block-ipv6"
   :put [:len [/ip firewall address-list find list=yt]]
   ```
   Должны быть три правила с растущими счётчиками и ~40+ записей в `yt`
   (31 домен + 3 IP + 9 диапазонов; динамические IP добавляются при резолве доменов).

Подробнее: [`mikrotik/README.md`](mikrotik/README.md).

> Скрипт меняет только объекты с комментариями `phone-youtube-*` / `phone-block-ipv6`,
> `user-youtube-doh` и список `yt`. Повторный импорт безопасен: старые объекты проекта
> удаляются и создаются заново (счётчики при этом обнуляются).

### 2. ПК

1. Скопируйте проект на ПК, например в `C:\youtube-via-pc` (допустим и другой путь).
2. В папке `pc`:
   ```
   copy config.example.json config.json
   notepad config.json
   ```
   Заполните:
   - `router_password` — пароль администратора MikroTik (используется для WinBox‑логина
     и открытия терминала; в файлах репозитория его нет);
   - при необходимости `router_user`, `router_host`, `router_winbox_port`, порты;
   - `python_path` / `pythonw_path`, если Python не в PATH и `install.ps1` его не найдёт
     (например, `C:\Python312\python.exe` и `...\pythonw.exe`).
3. Установите Python‑зависимости (install.ps1 также попробует это сделать):
   ```
   py -m pip install -r requirements.txt
   ```
4. Запустите PowerShell **от имени администратора** и выполните:
   ```
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\youtube-via-pc\pc\install.ps1
   ```
   Скрипт:
   - зарегистрирует задачи `YoutubeViaPcProxy` и `YoutubeViaPcDashboard`
     (SYSTEM, запуск при старте ПК);
   - создаст правила фаервола `ytpc-proxy-in` (TCP 8443) и
     `ytpc-dashboard-in` (TCP 8090) с адресами из конфига;
   - запустит обе задачи и проверит порты.
5. Откройте панель: **http://<LAN-IP-ПК>:8090/** (по умолчанию `http://10.77.31.24:8090/`).
   С телефона при включённом WireGuard — тот же адрес.

Лог установки: `C:\Users\Public\yt-via-pc-install.log`.

### 3. Телефон

Включите WireGuard, откройте YouTube. Если ранее приложение получало NXDOMAIN, переключите
WireGuard выкл/вкл или откройте новую вкладку — DNS‑кэш Android/Chrome мог запомнить ошибку.

## Конфигурация `pc/config.json`

| Поле | Назначение | Пример |
|---|---|---|
| `python_path` / `pythonw_path` | Python для задач; пусто = автоопределение | `C:\Python312\python.exe` |
| `proxy_host`, `proxy_port` | адрес/порт SNI‑прокси | `0.0.0.0`, `8443` |
| `dashboard_host`, `dashboard_port` | адрес/порт веб‑панели | `0.0.0.0`, `8090` |
| `proxy_allowed_remote` | откуда фаервол пускает на 8443 | `10.77.31.0/24`, `10.88.63.0/24`, `10.77.31.1` |
| `dashboard_allowed_remote` | откуда пускает на 8090 | `10.77.31.0/24`, `10.88.63.0/24` |
| `router_host`, `router_winbox_port` | MikroTik и WinBox‑порт | `10.77.31.1`, `8291` |
| `router_user`, `router_password` | доступ к WinBox/терминалу | `admin`, ваш пароль |
| `router_timeout` | таймаут WinBox‑клиента, сек | `15` |
| `task_proxy_name` | имя задачи прокси | `YoutubeViaPcProxy` |
| `task_dashboard_name` | имя задачи панели (необязательно) | `YoutubeViaPcDashboard` |
| `phone_ipv4` | только для подписи телефона в панели | `10.88.63.7` |

`config.json` содержит пароль и поэтому **не должен попадать в git**. В репозитории есть
только `config.example.json` с `"router_password": "CHANGE_ME"`.

## Как это работает

1. **Телефон → MikroTik.** TCP/443 к адресам из `yt` попадает в `dstnat` и уходит на
   `10.77.31.24:8443`. Штатный `srcnat` Back‑to‑Home маскирует телефон под `10.77.31.1`.
2. **SNI‑прокси на ПК.** Принимает TLS ClientHello, вытаскивает SNI, проверяет allowlist
   Google/YouTube, открывает собственное TCP‑соединение к `SNI:443` (IPv4) и прозрачно
   проксирует TLS. Сертификаты не подменяются.
3. **zapret** на ПК обрабатывает исходящие соединения прокси и обходит DPI.
4. **Ответ** возвращается на телефон через 3011 по исходному соединению.
5. **QUIC** (UDP/443) для списка `yt` отклоняется с ICMP unreachable, чтобы YouTube
   перешёл на TCP.
6. **IPv6** телефона за пределы ULA‑туннеля отклоняется, чтобы приложение не висело по
   10 секунд на IPv6‑попытках.
7. **DNS.** 22 статических A‑записи на 3011 лечат NXDOMAIN для youtube.com/www/m, когда
   провайдерский резолвер отдаёт NXDOMAIN (8.8.8.8 в проверенной сети делал то же самое).
   Это снимок, полученный через DoH; при изменении адресов обновите записи.

Веб‑панель (порт 8090) читает лог `yt_sni_proxy.log`, опрашивает Windows‑задачи/процессы
и раз в ~20 с забирает счётчики 3011 через WinBox. Подробно: [`docs/DASHBOARD.md`](docs/DASHBOARD.md).

## Известные ограничения

- **Пауза ~4–5 секунд при переключении ролика.** Первый Onesie‑запрос после переключения
  может быть закрыт сервером YouTube раньше времени (`net.read`, `cerrcode.-355`). В логе
  прокси первым приходит FIN от сервера; это ограничение связки клиента и SNI‑прокси.
  Холодный старт при этом быстрый (~6 с до воспроизведения в проверенной сети).
- **ПК должен быть включён** и задача прокси — работать. Если ПК выключен, YouTube/Google
  через этот WireGuard‑профиль не работают; остальной интернет с телефона продолжает работать.
- **SNI allowlist.** Прокси пропускает только Google/YouTube‑домены; TLS без SNI/ECH и
  нестандартные порты не поддерживаются. QUIC для этих адресов отклоняется.
- **Диапазоны Google и локальный cache.** `203.0.113.0/24` в `setup.rsc` — заглушка
  (TEST-NET-3), а не реальный адрес. В своей сети замените её на /24, в который
  резолвятся `rrN---sn-<cluster>.googlevideo.com`; такие локальные GGC‑узлы не входят
  в AS‑диапазоны Google. Если в логе приложения видны `connecttimeout` к таким хостам,
  добавьте их диапазоны в `yt`.
- **IPv6** с телефона в интернет в этой схеме намеренно не выпускается.
- **Веб‑панель без логина** — только для доверенной LAN/WireGuard; фаервол ограничивает
  доступ подсетями из конфига. Не публикуйте порт 8090 в интернет.
- **Windows‑часть** использует PowerShell, WinBox и SMB‑пути; на Linux/macOS она не тестировалась.
- **Пароль роутера** хранится в `pc/config.json` в открытом виде: ограничьте права на файл,
  не коммитьте его и при необходимости смените пароль/права пользователя WinBox.

## Диагностика

| Симптом | Что проверить |
|---|---|
| Панель недоступна | Задача `YoutubeViaPcDashboard`, порт 8090, правило `ytpc-dashboard-in`, фаервол |
| Панель: «Прокси не работает» | Задача `YoutubeViaPcProxy`, порт 8443, лог `pc/yt_sni_proxy.log` |
| Панель: «3011 не отвечает» | Сеть до 10.77.31.1:8291, `router_user`/`router_password`, WinBox-доступ |
| Панель: «Перехват отключён» | Импортирован ли `mikrotik/setup.rsc`, есть ли комментарии `phone-youtube-*` |
| YouTube в приложении не грузится | WireGuard, `phone-block-ipv6`, DNS‑записи, zapret, логи SNI‑прокси |
| Долгий старт | Проверить, нет ли IPv6‑таймаутов и `connecttimeout` к хостам googlevideo; добавить их IP в `yt` |
| Пауза при переключении | Известное ограничение ~4–5 с (Onesie); см. `docs/ARCHITECTURE.md` |
| После перезагрузки ПК не работает | Задачи должны быть `Running`; `install.ps1` регистрирует их с триггером AtStartup |

Больше команд и разборов: [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

## Удаление

- Снять правила MikroTik: импортировать `mikrotik/rollback.rsc` (снимает только объекты проекта).
- Снять задачи и фаервол на ПК (elevated PowerShell):
  ```
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\youtube-via-pc\pc\uninstall.ps1
  ```
  Файлы, `config.json` и логи остаются; их можно удалить вручную.

## Безопасность и приватность

- В репозитории нет паролей, токенов, логов и персональных данных.
- `pc/config.json`, `*.log`, `__pycache__`, виртуальные окружения исключены через `.gitignore`.
- API перезапуска прокси требует заголовок `X-Dashboard-Action: restart-proxy` и проверяет
  Origin/Host; это защита от случайного CSRF, а не полноценная авторизация.
- Не открывайте порты 8443/8090 наружу и не используйте один пароль `admin` для WinBox
  в интернете; ограничьте доступ к WinBox списком адресов.
- Репозиторий публикуется приватным. Если будете делать публичным, проверьте, что в
  истории коммитов нет `config.json`, логов и реальных адресов/данных.

## Лицензия и сторонние компоненты

Лицензия проекта не задана. Для опроса WinBox используются Python‑пакеты
[`pycryptodome`](https://pypi.org/project/pycryptodome/) и [`ecdsa`](https://pypi.org/project/ecdsa/).
`pc/winbox_terminal_client.py` — включённый в проект вспомогательный WinBox‑клиент.
zapret устанавливается и настраивается отдельно; в репозиторий он не входит.
