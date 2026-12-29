# MikroTik (RouterOS 7)

Проверено на RouterOS **7.25.3**.

## Что делает `setup.rsc`

- переменные вверху файла (значения по умолчанию — вымышленный пример, замените своими):
  - `ytPhone4` — IPv4 телефона в WireGuard (по умолчанию `10.88.63.7/32`);
  - `ytPhone6` — IPv6 ULA телефона (по умолчанию `fd42:6b1d:9e57::7/128`);
  - `ytPc4` — IPv4 ПК с прокси (`10.77.31.24`);
  - `ytProxyPort` — порт прокси на ПК (`8443`);
- удаляет прежние объекты проекта с комментариями `phone-youtube-*` / `phone-block-ipv6`
  и список `yt`, затем создаёт заново:
  - **address-list `yt`**: 21 основной домен, 10 дополнительных Google‑доменов,
    3 явных IP, 8 IPv4‑диапазонов Google и `203.0.113.0/24` (локальный GGC);
  - **dstnat**: TCP/443 с `ytPhone4` и адресов из `yt` → `ytPc4:ytProxyPort`
    (`comment=phone-youtube-sni-proxy`);
  - **filter forward reject**: UDP/443 с `ytPhone4` в `yt` (QUIC) с ICMP port unreachable
    (`comment=phone-youtube-block-quic`);
  - **IPv6 filter forward reject**: весь forwarded‑трафик с `ytPhone6` с
    `icmp-admin-prohibited` (`comment=phone-block-ipv6`), чтобы приложение не ждало
    10 секунд на IPv6;
- удаляет и заново добавляет 22 статических A‑записи DNS для
  `youtube.com`, `www.youtube.com`, `m.youtube.com` с комментарием `user-youtube-doh`;
- сбрасывает DNS‑кэш.

## Импорт

1. Просмотрите и при необходимости измените переменные в начале `setup.rsc`.
2. Загрузите файл в корень файлов роутера (WinBox → Files).
3. В WinBox Terminal:
   ```
   /import file-name=setup.rsc
   ```
   Если терминал находится не в корне файлов, укажите путь:
   `/import file-name="mikrotik/setup.rsc"` или полный путь в файловой системе роутера.

## Проверка

```
/ip firewall nat print stats where comment="phone-youtube-sni-proxy"
/ip firewall filter print stats where comment="phone-youtube-block-quic"
/ipv6 firewall filter print stats where comment="phone-block-ipv6"
/ip firewall address-list print count-only where list=yt
/ip dns static print where comment="user-youtube-doh"
```

- NAT‑правило должно иметь `action=dst-nat to-addresses=10.77.31.24 to-ports=8443`.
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
