# MikroTik (RouterOS 7)

Проверено на RouterOS **7.25.3**.

## Что делает `setup.rsc`

- переменные вверху файла (значения по умолчанию — вымышленный пример, замените своими):
  - `ytClient4` — IPv4‑диапазон клиентов WireGuard (по умолчанию `10.88.63.0/24`);
    один клиент можно записать как `/32`;
  - `ytClient6` — IPv6 ULA‑префикс клиентов (по умолчанию `fd42:6b1d:9e57::/64`);
  - `ytPc4` — IPv4 ПК с прокси (`10.77.31.24`);
  - `ytProxyPort` — порт прокси на ПК (`8443`);
- удаляет прежние объекты проекта с комментариями `phone-youtube-*` / `phone-block-ipv6`
  и список `yt`, затем создаёт заново:
  - **address-list `yt`**: 21 основной домен, 10 дополнительных Google‑доменов,
    3 явных IP, 8 IPv4‑диапазонов Google и `203.0.113.0/24` (локальный GGC);
  - **dstnat**: TCP/443 с адресов из `ytClient4` в список `yt` → `ytPc4:ytProxyPort`
    (`comment=phone-youtube-sni-proxy`);
  - **filter forward reject**: UDP/443 с `ytClient4` в `yt` (QUIC) с ICMP port unreachable
    (`comment=phone-youtube-block-quic`);
  - **IPv6 filter forward reject**: весь forwarded‑трафик с `ytClient6` с
    `icmp-admin-prohibited` (`comment=phone-block-ipv6`), чтобы приложение не ждало
    10 секунд на IPv6;
- удаляет и заново добавляет 22 статических A‑записи DNS для
  `youtube.com`, `www.youtube.com`, `m.youtube.com` с комментарием `user-youtube-doh`;
- сбрасывает DNS‑кэш.

Имена комментариев `phone-youtube-*` и `phone-block-ipv6` исторические: на них опираются
панель и `rollback.rsc`, поэтому они сохранены, хотя правило теперь действует на диапазон.

## Импорт

1. Просмотрите и при необходимости измените переменные в начале `setup.rsc`.
2. Загрузите файл в корень файлов роутера (WinBox → Files).
3. В WinBox Terminal:
   ```
   /import file-name=setup.rsc
   ```
   Если терминал находится не в корне файлов, укажите путь:
   `/import file-name="mikrotik/setup.rsc"` или полный путь в файловой системе роутера.

## Смена диапазона из веб-панели

После импорта `setup.rsc` диапазон можно менять без повторного импорта и без WinBox:
в панели на ПК есть блок **«Диапазон клиентов WireGuard»** с полями IPv4 и IPv6 и кнопкой
**«Применить на 3011»**. Панель через WinBox меняет `src-address` только у трёх правил:

- `phone-youtube-sni-proxy` (NAT TCP/443 → ПК);
- `phone-youtube-block-quic` (reject QUIC);
- `phone-block-ipv6` (reject IPv6 клиентов).

IPv4‑диапазон обязателен, IPv6 можно оставить пустым — тогда IPv6‑правило не меняется.
Одиночный адрес тоже допустим (станет `/32` или `/128`). После изменения панель читает
правила обратно и сверяет `src-address`; при ошибке пытается вернуть прежние значения.
Новый IPv4‑диапазон также добавляется в `client_subnet` и в разрешённые адреса фаервола
Windows (если у панели достаточно прав). Сам `setup.rsc` при этом не переписывается —
если переимпортировать его позже, он вернёт диапазон из переменных в начале файла.

Чтобы изменить диапазон навсегда для новых установок, поправьте `ytClient4`/`ytClient6`
в `setup.rsc` (или в вашем локальном `setup.local.rsc`) и переимпортируйте его.

## Проверка

```
/ip firewall nat print stats where comment="phone-youtube-sni-proxy"
/ip firewall filter print stats where comment="phone-youtube-block-quic"
/ipv6 firewall filter print stats where comment="phone-block-ipv6"
/ip firewall address-list print count-only where list=yt
/ip dns static print where comment="user-youtube-doh"
/ip firewall nat print without-paging where comment="phone-youtube-sni-proxy"
/ip firewall filter print without-paging where comment="phone-youtube-block-quic"
/ipv6 firewall filter print without-paging where comment="phone-block-ipv6"
```

- NAT‑правило должно иметь `action=dst-nat to-addresses=10.77.31.24 to-ports=8443`.
- В `src-address` правил должны быть ваши диапазоны: для примеров из репозитория это
  `10.88.63.0/24` и `fd42:6b1d:9e57::/64` (вымышленные адреса).
- Счётчики должны расти, когда телефон обращается к YouTube.
- В `yt` после резолва доменов должно быть около 160–170 записей (статические + динамические).

## DNS‑записи

В проверенной сети DNS‑фильтр отдавал **NXDOMAIN** для apex‑домена `youtube.com`
(через 8.8.8.8 тоже). IP взяты через DoH `https://dns.google/resolve?name=...&type=A`
и внесены в `/ip dns static`; это снимок на 30.12.2026. Если YouTube снова начнёт
показывать `DNS_PROBE_FINISHED_NXDOMAIN`, обновите A‑записи:

```
curl.exe "https://dns.google/resolve?name=youtube.com&type=A"
curl.exe "https://dns.google/resolve?name=www.youtube.com&type=A"
curl.exe "https://dns.google/resolve?name=m.youtube.com&type=A"
```
Замените записи с комментарием `user-youtube-doh` и выполните `/ip dns cache flush`.

## Локальный Google Global Cache

В `setup.rsc` диапазон `203.0.113.0/24` — **заглушка** (TEST-NET-3), а не реальный
Google Global Cache. В вашей сети узнайте, в какие адреса резолвятся узлы
`rrN---sn-<cluster>.googlevideo.com`:
```
nslookup rr2---sn-<...>.googlevideo.com
nslookup rr3---sn-<...>.googlevideo.com
```
Замените заглушку в `yt` на полученные /24 (или добавьте конкретные IP).
Без этого часть видеопотока может идти с телефона напрямую и получать
`connecttimeout` ~4–8 с. Если в логе приложения
встречается `type=connecttimeout` к `*.googlevideo.com`, почти наверняка его IP не
попал в список.

## Откат

```
/import file-name=rollback.rsc
```

Удаляются только:
- NAT‑правило с комментарием `phone-youtube-sni-proxy`;
- фильтры `phone-youtube-block-quic` и `phone-block-ipv6`;
- address-list `yt`;
- DNS‑записи с комментарием `user-youtube-doh`.

Если DNS‑записи нужно оставить — закомментируйте соответствующие строки в `rollback.rsc`.
Mangle/routing‑правила `viaPC`, WinNAT и прочие следы старых экспериментов этот скрипт
не создаёт и не удаляет; если они остались от ручных тестов, удалите их отдельно.
