#!/usr/bin/env python3
# Web dashboard for the YouTube-via-PC prototype.
# Standard library only: HTTP server + status API + small background router poller.

import ipaddress
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("YT_CONFIG", str(BASE_DIR / "config.json")))


def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("config load warning:", e, file=sys.stderr)
        return {}


CONFIG = load_config()
LOG_PATH = BASE_DIR / "yt_sni_proxy.log"
DASHBOARD_LOG = BASE_DIR / "yt_dashboard.log"
DASHBOARD_HTML = BASE_DIR / "yt_dashboard.html"
SYSTEM_PS1 = BASE_DIR / "yt_dashboard_system.ps1"
RESTART_PS1 = BASE_DIR / "yt_dashboard_restart_proxy.ps1"
RESTART_USER_PS1 = BASE_DIR / "yt_dashboard_user_restart.ps1"
FIREWALL_CLIENT_PS1 = BASE_DIR / "yt_dashboard_allow_client.ps1"
WB_DRIVER = BASE_DIR / "wb_driver.py"
PYTHON_EXE = Path(sys.executable).with_name("python.exe")
ROUTER_HOST = str(CONFIG.get("router_host", "10.77.31.1"))
LISTEN_HOST = str(CONFIG.get("dashboard_host", "0.0.0.0"))
LISTEN_PORT = int(CONFIG.get("dashboard_port", 8090))
PROXY_PORT = int(CONFIG.get("proxy_port", 8443))
PROXY_TASK_NAME = str(CONFIG.get("task_proxy_name", "YoutubeViaPcProxy"))
# User mode: the dashboard and proxy run as the current user (no UAC, no
# scheduled tasks). Proxy restarts are then done by a PowerShell helper
# instead of Task Scheduler.
USER_MODE = ("--user-mode" in sys.argv) or (os.environ.get("YT_USER_MODE") == "1")
ROUTER_OK_INTERVAL = 20.0
ROUTER_FAIL_INTERVAL = 8.0
SYS_CACHE_TTL = 2.0

logger = logging.getLogger("yt_dashboard")

ROUTER_NAT_COMMENT = "phone-youtube-sni-proxy"
ROUTER_QUIC_COMMENT = "phone-youtube-block-quic"
ROUTER_IPV6_COMMENT = "phone-block-ipv6"
ROUTER_COMMANDS = [
    "/ip firewall nat print stats without-paging where comment=" + ROUTER_NAT_COMMENT,
    "/ip firewall filter print stats without-paging where comment=" + ROUTER_QUIC_COMMENT,
    "/ipv6 firewall filter print stats without-paging where comment=" + ROUTER_IPV6_COMMENT,
]
ROUTER_SRC_COMMANDS = [
    "/ip firewall nat print without-paging where comment=" + ROUTER_NAT_COMMENT,
    "/ip firewall filter print without-paging where comment=" + ROUTER_QUIC_COMMENT,
    "/ipv6 firewall filter print without-paging where comment=" + ROUTER_IPV6_COMMENT,
]


def setup_logging():
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = RotatingFileHandler(DASHBOARD_LOG, maxBytes=1_500_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)


def iso_to_epoch(value):
    if not value:
        return None
    try:
        s = str(value).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        # Windows "o" format has 7 fractional digits; trim to 6 for safety.
        m = re.match(r"^(.*\.\d{6})\d+([+-]\d\d:\d\d)$", s)
        if m:
            s = m.group(1) + m.group(2)
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Client range settings (WireGuard clients intercepted by MikroTik)
# ---------------------------------------------------------------------------

MIN_PREFIX4 = 8
MIN_PREFIX6 = 16
_config_lock = threading.Lock()


def parse_client_subnet(value, version=4, allow_empty=False):
    """Return a canonical CIDR string. A bare IP becomes /32 or /128."""
    text = str(value or "").strip()
    if not text:
        if allow_empty:
            return ""
        raise ValueError("диапазон не задан")
    if "/" not in text:
        text += "/32" if version == 4 else "/128"
    try:
        net = ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise ValueError("некорректный IPv%d-диапазон: %s" % (version, value))
    if net.version != version:
        raise ValueError("ожидается IPv%d-адрес или подсеть, получено: %s" % (version, value))
    min_prefix = MIN_PREFIX4 if version == 4 else MIN_PREFIX6
    if net.prefixlen < min_prefix:
        raise ValueError(
            "слишком широкий диапазон /%d; минимально допустимый — /%d" % (net.prefixlen, min_prefix)
        )
    return str(net)


def current_client_subnet():
    """Configured IPv4 client range; legacy phone_ipv4 is used as a fallback."""
    try:
        if str(CONFIG.get("client_subnet") or "").strip():
            return parse_client_subnet(CONFIG.get("client_subnet"), 4)
        phone = str(CONFIG.get("phone_ipv4") or "").strip()
        if phone:
            return parse_client_subnet(phone, 4)
    except ValueError:
        return ""
    return ""


def current_client_subnet6():
    try:
        return parse_client_subnet(CONFIG.get("client_subnet6"), 6, allow_empty=True)
    except ValueError:
        return ""


def save_config(updates):
    """Atomically merge updates into config.json and reload CONFIG in place."""
    with _config_lock:
        try:
            disk = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(disk, dict):
                raise ValueError("config.json должен содержать JSON-объект")
        except FileNotFoundError:
            disk = dict(CONFIG)
        except Exception as e:
            raise RuntimeError("не удалось перечитать config.json: %s" % e)
        disk.update(updates)
        tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
        try:
            tmp.write_text(json.dumps(disk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(CONFIG_PATH))
        except Exception as e:
            try:
                tmp.unlink()
            except Exception:
                pass
            raise RuntimeError("не удалось записать config.json: %s" % e)
        CONFIG.clear()
        CONFIG.update(disk)


def _allowed_list(key):
    value = CONFIG.get(key)
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _subnet_covered(net, allowed):
    for item in allowed:
        try:
            other = ipaddress.ip_network(str(item).strip(), strict=False)
        except ValueError:
            continue
        if other.version == net.version and net.subnet_of(other):
            return True
    return False


def run_ps_file(path, timeout, extra_args=None):
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)]
    cmd.extend(str(x) for x in (extra_args or []))
    proc = subprocess.run(
        cmd,
        cwd=str(BASE_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", errors="replace").replace("\ufeff", "")
    err = proc.stderr.decode("utf-8", errors="replace").replace("\ufeff", "")
    return proc.returncode, out, err


def last_json_line(text):
    for line in reversed(text.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            return json.loads(s)
    raise ValueError("JSON object not found in output: " + text[-400:])


# ---------------------------------------------------------------------------
# Proxy log parsing
# ---------------------------------------------------------------------------

CLOSED_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO closed sni=(\S+) peer=(\S+) "
    r"dur=([\d.]+)s up=(\d+) down=(\d+)(.*)$"
)
DENIED_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO denied sni=(\S+) peer=(\S+)")
LISTEN_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO listening on")


def parse_log_time(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


def parse_proxy_log():
    now = time.time()
    empty = {
        "exists": False,
        "size": 0,
        "modified_at": None,
        "modified_age_s": None,
        "path": str(LOG_PATH),
        "last_listen_at": None,
        "last_activity_at": None,
        "last_activity_age_s": None,
        "closed_last_hour": 0,
        "down_last_hour": 0,
        "up_last_hour": 0,
        "errors_last_hour": 0,
        "denied_last_hour": 0,
        "recent": [],
        "problems": [],
        "top_snis": [],
        "timeline": [],
        "raw_tail": [],
    }
    if not LOG_PATH.exists():
        return empty

    st = LOG_PATH.stat()
    try:
        text = LOG_PATH.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        empty["exists"] = True
        empty["size"] = st.st_size
        empty["modified_at"] = st.st_mtime
        empty["modified_age_s"] = max(0, now - st.st_mtime)
        empty["read_error"] = str(e)
        return empty

    lines = text.splitlines()
    events = []
    last_listen = None
    for line in lines:
        m = CLOSED_RE.match(line)
        if m:
            ts = parse_log_time(m.group(1))
            rest = m.group(7)
            first_m = re.search(r"first=(\S+)", rest)
            cstat_m = re.search(r"status_client_up=(\S+)", rest)
            ustat_m = re.search(r"status_up_client=(\S+)", rest)
            first = first_m.group(1) if first_m else None
            cstat = cstat_m.group(1) if cstat_m else None
            ustat = ustat_m.group(1) if ustat_m else None
            statuses = [x for x in (cstat, ustat) if x]
            if any(x.startswith("err") or x.startswith("exception") for x in statuses):
                result, label = "error", "ошибка"
            elif any(x == "cancelled" for x in statuses):
                result, label = "cancelled", "отменено"
            else:
                result, label = "ok", "нормально"
            events.append({
                "ts": ts,
                "time": m.group(1)[11:],
                "date": m.group(1)[:10],
                "type": "closed",
                "sni": m.group(2),
                "peer": m.group(3),
                "duration_s": float(m.group(4)),
                "up_bytes": int(m.group(5)),
                "down_bytes": int(m.group(6)),
                "first": first,
                "status_client_up": cstat,
                "status_up_client": ustat,
                "result": result,
                "result_label": label,
            })
            continue

        m = DENIED_RE.match(line)
        if m:
            ts = parse_log_time(m.group(1))
            events.append({
                "ts": ts,
                "time": m.group(1)[11:],
                "date": m.group(1)[:10],
                "type": "denied",
                "sni": m.group(2),
                "peer": m.group(3),
                "duration_s": None,
                "up_bytes": 0,
                "down_bytes": 0,
                "first": None,
                "status_client_up": None,
                "status_up_client": None,
                "result": "denied",
                "result_label": "отклонено",
            })
            continue

        lm = LISTEN_RE.match(line)
        if lm:
            last_listen = parse_log_time(lm.group(1))

    events.sort(key=lambda e: e["ts"])
    last_activity = events[-1]["ts"] if events else None
    hour_ago = now - 3600
    recent_hour = [e for e in events if e["ts"] >= hour_ago]
    closed_hour = [e for e in recent_hour if e["type"] == "closed"]

    top = {}
    for e in closed_hour:
        d = top.setdefault(e["sni"], {"sni": e["sni"], "bytes": 0, "up_bytes": 0, "count": 0, "errors": 0})
        d["bytes"] += e["down_bytes"]
        d["up_bytes"] += e["up_bytes"]
        d["count"] += 1
        if e["result"] == "error":
            d["errors"] += 1
    top_snis = sorted(top.values(), key=lambda x: (-x["bytes"], -x["count"]))[:8]

    # 12 one-minute buckets, oldest first.
    cur_minute = int(now // 60)
    timeline = []
    buckets = {}
    for i in range(12):
        start = (cur_minute - 11 + i) * 60
        label = datetime.fromtimestamp(start).strftime("%H:%M")
        item = {"start": start, "label": label, "bytes": 0, "count": 0}
        timeline.append(item)
        buckets[start] = item
    for e in closed_hour:
        b = int(e["ts"] // 60) * 60
        if b in buckets:
            buckets[b]["bytes"] += e["down_bytes"]
            buckets[b]["count"] += 1

    recent = sorted(events, key=lambda e: e["ts"], reverse=True)[:25]
    problems = [e for e in reversed(events) if e["result"] in ("error", "denied")][:8]

    return {
        "exists": True,
        "size": st.st_size,
        "modified_at": st.st_mtime,
        "modified_age_s": max(0, now - st.st_mtime),
        "path": str(LOG_PATH),
        "last_listen_at": last_listen,
        "last_activity_at": last_activity,
        "last_activity_age_s": (now - last_activity) if last_activity else None,
        "closed_last_hour": len(closed_hour),
        "down_last_hour": sum(e["down_bytes"] for e in closed_hour),
        "up_last_hour": sum(e["up_bytes"] for e in closed_hour),
        "errors_last_hour": sum(1 for e in closed_hour if e["result"] == "error"),
        "denied_last_hour": sum(1 for e in recent_hour if e["result"] == "denied"),
        "recent": recent,
        "problems": problems,
        "top_snis": top_snis,
        "timeline": timeline,
        "raw_tail": [ln[:600] for ln in lines[-80:]],
    }


# ---------------------------------------------------------------------------
# PC system snapshot (PowerShell, cached)
# ---------------------------------------------------------------------------

_sys_lock = threading.Lock()
_sys_cache = {"ts": 0.0, "data": None, "error": None}


def get_system_snapshot(force=False):
    now = time.time()
    with _sys_lock:
        if not force and _sys_cache["data"] is not None and now - _sys_cache["ts"] < SYS_CACHE_TTL:
            return _sys_cache["data"], _sys_cache["error"]
        try:
            rc, out, err = run_ps_file(
                SYSTEM_PS1, 25,
                ["-ProxyPort", str(PROXY_PORT), "-ProxyTaskName", PROXY_TASK_NAME],
            )
            if rc != 0:
                raise RuntimeError("PowerShell exit %s: %s" % (rc, (err or out)[-300:]))
            data = last_json_line(out)
            _sys_cache["data"] = data
            _sys_cache["error"] = None
            _sys_cache["ts"] = now
            return data, None
        except Exception as e:
            err_text = str(e)
            logger.warning("system snapshot failed: %s", err_text)
            _sys_cache["error"] = err_text
            _sys_cache["ts"] = now
            return _sys_cache["data"], err_text


# ---------------------------------------------------------------------------
# Router 3011 poller
# ---------------------------------------------------------------------------

_router_lock = threading.Lock()
_router_state = {
    "ok": False,
    "error": "Подключаюсь к 3011…",
    "fetched_at": None,
    "last_ok_at": None,
    "rules": {
        "nat": {"present": None, "bytes": 0, "packets": 0},
        "quic": {"present": None, "bytes": 0, "packets": 0},
        "ipv6": {"present": None, "bytes": 0, "packets": 0},
    },
}


def parse_rule_stats(body):
    # Lines look like:  0 dstnat  dst-nat  53 916      564
    #                   0 forward  reject  605 772      474
    #                   0 forward  reject  336 632    2 488
    # Bytes and packets may contain thousands separators (spaces).
    best = None
    for line in body.splitlines():
        m = re.match(r"^\s*\d+\s+\S+\s+\S+\s+([\d ]+)\s*$", line)
        if m:
            nums = m.group(1).split()
            if len(nums) >= 2:
                try:
                    best = {"present": True, "bytes": int("".join(nums[:-1])), "packets": int(nums[-1])}
                except ValueError:
                    pass
    if best is None:
        return {"present": False, "bytes": 0, "packets": 0}
    return best


_router_op_lock = threading.Lock()
_router_wake = threading.Event()
SRC_ADDRESS_RE = re.compile(r"src-address=([^\s;\"]+)")
WB_ERROR_MARKERS = (
    "Traceback",
    "AuthenticationError",
    "Script Error",
    "syntax error",
    "bad parameter",
    "no such item",
    "invalid value",
    "input does not match",
    "timeout",
)


def run_wb_commands(commands, timeout=60):
    """Run WinBox terminal commands serially and return raw driver output."""
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    with _router_op_lock:
        proc = subprocess.run(
            [str(PYTHON_EXE), str(WB_DRIVER), ROUTER_HOST] + list(commands),
            cwd=str(BASE_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    out = proc.stdout.decode("utf-8", errors="replace")
    lowered = out.lower()
    if proc.returncode != 0 or any(marker in out or marker.lower() in lowered for marker in WB_ERROR_MARKERS):
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        raise RuntimeError("wb_driver: " + (" | ".join(lines[-3:]) if lines else "exit %s" % proc.returncode))
    return out


def _wb_sections(out):
    """Map each command text to the concatenated bodies from wb_driver output."""
    sections = {}
    for part in out.split("### CMD: ")[1:]:
        first, _, body = part.partition("\n")
        sections.setdefault(first.strip(), []).append(body)
    return sections


def _src_from_body(body, version=None):
    for match in SRC_ADDRESS_RE.finditer(body):
        try:
            net = ipaddress.ip_network(match.group(1), strict=False)
        except ValueError:
            continue
        if version is None or net.version == version:
            return str(net)
    return None


def read_router_client_range():
    """Read the current src-address values of the three project rules."""
    out = run_wb_commands(ROUTER_SRC_COMMANDS, timeout=60)
    sections = _wb_sections(out)
    nat = _src_from_body("".join(sections.get(ROUTER_SRC_COMMANDS[0], [])), 4)
    quic = _src_from_body("".join(sections.get(ROUTER_SRC_COMMANDS[1], [])), 4)
    ipv6 = _src_from_body("".join(sections.get(ROUTER_SRC_COMMANDS[2], [])), 6)
    return {"nat": nat, "quic": quic, "ipv6": ipv6}


def _write_router_client_range(v4, v6):
    """Set src-address on the project rules and verify the result on 3011.

    v6 empty means "leave the IPv6 rule untouched".
    """
    set_nat = "/ip firewall nat set [find comment=%s] src-address=%s" % (ROUTER_NAT_COMMENT, v4)
    set_quic = "/ip firewall filter set [find comment=%s] src-address=%s" % (ROUTER_QUIC_COMMENT, v4)
    set_ipv6 = "/ipv6 firewall filter set [find comment=%s] src-address=%s" % (ROUTER_IPV6_COMMENT, v6)
    commands = [set_nat, set_quic]
    if v6:
        commands.append(set_ipv6)
    commands.extend(ROUTER_SRC_COMMANDS)
    out = run_wb_commands(commands, timeout=90)
    sections = _wb_sections(out)

    checks = [
        ("NAT TCP/443", ROUTER_SRC_COMMANDS[0], 4, v4),
        ("QUIC UDP/443", ROUTER_SRC_COMMANDS[1], 4, v4),
    ]
    if v6:
        checks.append(("IPv6 filter", ROUTER_SRC_COMMANDS[2], 6, v6))
    problems = []
    for label, cmd, version, expected in checks:
        got = _src_from_body("".join(sections.get(cmd, [])), version)
        if got is None:
            problems.append("%s: правило не найдено или у него нет src-address" % label)
        elif ipaddress.ip_network(got, strict=False) != ipaddress.ip_network(expected, strict=False):
            problems.append("%s: на 3011 %s, ожидалось %s" % (label, got, expected))
    if problems:
        raise RuntimeError("; ".join(problems))


def collect_router_rules():
    out = run_wb_commands(ROUTER_COMMANDS, timeout=45)
    parsed = {}
    for part in out.split("### CMD: ")[1:]:
        first, _, body = part.partition("\n")
        if ROUTER_NAT_COMMENT in first:
            parsed["nat"] = parse_rule_stats(body)
        elif ROUTER_QUIC_COMMENT in first:
            parsed["quic"] = parse_rule_stats(body)
        elif ROUTER_IPV6_COMMENT in first:
            parsed["ipv6"] = parse_rule_stats(body)
    missing = [k for k in ("nat", "quic", "ipv6") if k not in parsed]
    if missing:
        raise RuntimeError("wb_driver: не разобраны ответы для " + ", ".join(missing))
    return parsed


def wake_router_poller():
    _router_wake.set()


def router_loop():
    global _router_state
    prev_rules = None
    prev_ts = None
    fail_streak = 0
    while True:
        attempt_ts = time.time()
        try:
            rules = collect_router_rules()
            with _router_lock:
                if prev_rules is not None and prev_ts is not None:
                    dt = max(0.001, attempt_ts - prev_ts)
                    for key in ("nat", "quic", "ipv6"):
                        cur = rules[key]
                        old = prev_rules.get(key, {})
                        if cur["present"] and old.get("present"):
                            cur["delta_packets"] = max(0, cur["packets"] - old.get("packets", 0))
                            cur["delta_bytes"] = max(0, cur["bytes"] - old.get("bytes", 0))
                            cur["sample_s"] = round(dt, 1)
                        else:
                            cur["delta_packets"] = None
                            cur["delta_bytes"] = None
                            cur["sample_s"] = round(dt, 1)
                else:
                    for key in ("nat", "quic", "ipv6"):
                        rules[key]["delta_packets"] = None
                        rules[key]["delta_bytes"] = None
                        rules[key]["sample_s"] = None
                _router_state = {
                    "ok": True,
                    "error": None,
                    "fetched_at": attempt_ts,
                    "last_ok_at": attempt_ts,
                    "rules": rules,
                }
            prev_rules = rules
            prev_ts = attempt_ts
            fail_streak = 0
            sleep_for = ROUTER_OK_INTERVAL
        except Exception as e:
            err_text = str(e).replace("\n", " ")
            if len(err_text) > 400:
                err_text = err_text[:400] + "…"
            with _router_lock:
                _router_state = {
                    "ok": False,
                    "error": err_text,
                    "fetched_at": attempt_ts,
                    "last_ok_at": _router_state.get("last_ok_at"),
                    "rules": prev_rules if prev_rules is not None else _router_state.get("rules"),
                }
            logger.warning("router 3011 poll failed: %s", err_text)
            # Back off when 3011 is unreachable: each attempt may take the full
            # WinBox timeout, and hammering the router must not keep it busy.
            fail_streak = min(fail_streak + 1, 5)
            sleep_for = min(90.0, ROUTER_FAIL_INTERVAL * (2 ** (fail_streak - 1)))
        _router_wake.wait(sleep_for)
        _router_wake.clear()


def get_router_snapshot():
    with _router_lock:
        data = json.loads(json.dumps(_router_state))
    now = time.time()
    data["age_s"] = round(max(0, now - data["last_ok_at"]), 1) if data.get("last_ok_at") else None
    data["checked_age_s"] = round(max(0, now - data["fetched_at"]), 1) if data.get("fetched_at") else None
    data["checked_at"] = data.get("fetched_at")
    if data.get("last_ok_at"):
        data["last_ok_at_iso"] = datetime.fromtimestamp(data["last_ok_at"]).astimezone().isoformat(timespec="seconds")
    if data.get("fetched_at"):
        data["checked_at_iso"] = datetime.fromtimestamp(data["fetched_at"]).astimezone().isoformat(timespec="seconds")
    return data


# ---------------------------------------------------------------------------
# Overall assessment
# ---------------------------------------------------------------------------

def compute_overall(proxy, router):
    if not proxy.get("running"):
        detail = (
            "Порт %s не слушается. Нажми «Перезапустить прокси» или проверь задачу %s."
            % (PROXY_PORT, PROXY_TASK_NAME)
        )
        if proxy.get("system_error"):
            detail = "Не удалось получить статус ПК: " + proxy["system_error"][:180]
        return {"state": "down", "title": "Прокси не работает", "detail": detail}

    if not proxy.get("zapret", {}).get("running"):
        return {
            "state": "warn",
            "title": "Прокси работает, но zapret не запущен",
            "detail": "Без winws2 YouTube через ПК может не открыться. Проверь winws2 на ПК.",
        }

    if not router.get("ok"):
        if router.get("last_ok_at"):
            detail = "Прокси работает, но 3011 сейчас не отвечает. Показаны последние полученные данные (возраст %s с)." % (
                int(router.get("age_s") or 0)
            )
        else:
            detail = (
                "Прокси слушает %s, но получить данные от 3011 пока не удалось: %s"
                % (PROXY_PORT, str(router.get("error") or "нет ответа")[:180])
            )
        return {"state": "warn", "title": "Прокси работает, 3011 не отвечает", "detail": detail}

    rules = router.get("rules") or {}
    if not rules.get("nat", {}).get("present"):
        return {
            "state": "warn",
            "title": "Перехват на 3011 отключён",
            "detail": "На 3011 нет правила phone-youtube-sni-proxy — YouTube из WireGuard идёт мимо ПК.",
        }
    if not rules.get("quic", {}).get("present"):
        return {
            "state": "warn",
            "title": "Не отклоняется QUIC на 3011",
            "detail": "Правило phone-youtube-block-quic не найдено; возможны долгие ожидания.",
        }
    if not rules.get("ipv6", {}).get("present"):
        return {
            "state": "warn",
            "title": "Не отклоняется IPv6 телефона",
            "detail": "Правило phone-block-ipv6 не найдено; вернутся 10-секундные IPv6-таймауты.",
        }

    age = proxy.get("log", {}).get("last_activity_age_s")
    clients = proxy.get("clients") or 0
    if clients > 0 or (age is not None and age <= 30):
        if age is not None and age <= 30:
            detail = "Идёт трафик через WireGuard; последняя активность %s с назад." % int(age)
        else:
            detail = "Есть открытые TCP-сессии через WireGuard."
        return {"state": "ok", "title": "Работает", "detail": detail}

    subnet = current_client_subnet()
    detail = "Прокси слушает %s, перехват на 3011 включён (диапазон %s). Активности из WireGuard сейчас нет." % (
        PROXY_PORT, subnet or "не задан"
    )
    return {"state": "idle", "title": "Готов к работе", "detail": detail}


# ---------------------------------------------------------------------------
# Status assembly and controls
# ---------------------------------------------------------------------------

def build_proxy(sysdata, loginfo, syserror):
    sysdata = sysdata or {}
    now = time.time()
    raw_proxy = sysdata.get("proxy")
    running = bool(raw_proxy)
    started_at = iso_to_epoch(raw_proxy.get("started_at")) if raw_proxy else None
    uptime_s = round(max(0, now - started_at), 1) if started_at else None

    raw_task = sysdata.get("task")
    task = None
    if raw_task:
        state = raw_task.get("state") or "Unknown"
        state_labels = {
            "Running": "выполняется",
            "Ready": "готова",
            "Disabled": "отключена",
            "Queued": "в очереди",
            "Unknown": "неизвестно",
        }
        result = raw_task.get("last_result")
        result_labels = {
            0: "успешно",
            267009: "выполняется",
            267011: "ещё не запускалась",
            267014: "отменена",
        }
        task = {
            "name": raw_task.get("name"),
            "state": state,
            "state_label": state_labels.get(state, state),
            "last_result": result,
            "last_result_label": result_labels.get(result, ("код %s" % result) if result is not None else "н/д"),
            "last_run": iso_to_epoch(raw_task.get("last_run")),
        }

    zlist = []
    for z in sysdata.get("zapret") or []:
        zlist.append({"pid": z.get("pid"), "started_at": iso_to_epoch(z.get("started_at"))})

    return {
        "running": running,
        "pid": raw_proxy.get("pid") if raw_proxy else None,
        "address": raw_proxy.get("address") if raw_proxy else None,
        "port": raw_proxy.get("port", PROXY_PORT) if raw_proxy else PROXY_PORT,
        "process": raw_proxy.get("process") if raw_proxy else None,
        "started_at": started_at,
        "uptime_s": uptime_s,
        "task": task,
        "zapret": {"running": bool(zlist), "pids": [z["pid"] for z in zlist if z.get("pid")], "items": zlist},
        "clients": int(sysdata.get("clients") or 0),
        "upstreams_total": int(sysdata.get("upstream_total") or 0),
        "upstreams": sysdata.get("upstreams") or [],
        "log": loginfo,
        "system_error": syserror,
        "system_fetched_at": now,
    }


def build_status():
    sysdata, syserror = get_system_snapshot()
    loginfo = parse_proxy_log()
    proxy = build_proxy(sysdata, loginfo, syserror)
    router = get_router_snapshot()
    overall = compute_overall(proxy, router)
    host = (sysdata or {}).get("host") or ""
    return {
        "generated_at": time.time(),
        "generated_at_iso": now_iso(),
        "host": host,
        "version": "1.1",
        "meta": {
            "router_host": ROUTER_HOST,
            "proxy_port": PROXY_PORT,
            "dashboard_port": LISTEN_PORT,
            "phone_ipv4": str(CONFIG.get("phone_ipv4", "")),
            "client_subnet": current_client_subnet(),
            "client_subnet6": current_client_subnet6(),
            "task_proxy_name": PROXY_TASK_NAME,
            "user_mode": USER_MODE,
        },
        "proxy": proxy,
        "router": router,
        "overall": overall,
        "refresh_seconds": 5,
    }


_restart_lock = threading.Lock()
_settings_lock = threading.Lock()


def resolve_pythonw():
    candidates = [CONFIG.get("pythonw_path")]
    try:
        candidates.append(str(Path(sys.executable).with_name("pythonw.exe")))
    except Exception:
        pass
    try:
        if CONFIG.get("python_path"):
            candidates.append(str(Path(str(CONFIG.get("python_path"))).with_name("pythonw.exe")))
    except Exception:
        pass
    for candidate in candidates:
        if candidate and Path(str(candidate)).is_file():
            return Path(str(candidate))
    fallback = Path(sys.executable)
    if fallback.is_file():
        return fallback
    raise RuntimeError("pythonw.exe не найден; укажите pythonw_path в config.json")


def restart_proxy():
    if not _restart_lock.acquire(blocking=False):
        return 409, {"success": False, "error": "Перезапуск уже выполняется."}
    try:
        logger.info("proxy restart requested (%s mode)", "user" if USER_MODE else "system")
        invalidate_system_cache()
        if USER_MODE:
            rc, out, err = run_ps_file(
                RESTART_USER_PS1, 45,
                [
                    "-ProxyPort", str(PROXY_PORT),
                    "-ProxyScript", str(BASE_DIR / "yt_sni_proxy.py"),
                    "-Pythonw", str(resolve_pythonw()),
                    "-WorkDir", str(BASE_DIR),
                ],
            )
        else:
            rc, out, err = run_ps_file(
                RESTART_PS1, 45,
                ["-ProxyPort", str(PROXY_PORT), "-ProxyTaskName", PROXY_TASK_NAME],
            )
        try:
            res = last_json_line(out)
        except Exception:
            res = {"success": False, "error": "Не удалось разобрать ответ PowerShell: " + ((err or out)[-300:])}
        res.setdefault("success", False)
        res["log"] = ((err or out)[-500:]) if not res.get("success") else None
        logger.info("proxy restart result: %s", json.dumps(res, ensure_ascii=False))
        return (200 if res.get("success") else 500), res
    except Exception as e:
        logger.exception("proxy restart failed")
        return 500, {"success": False, "error": str(e)}
    finally:
        _restart_lock.release()


def invalidate_system_cache():
    with _sys_lock:
        _sys_cache["ts"] = 0.0


def set_client_range(raw4, raw6):
    """Apply a new client range to MikroTik rules, config.json and firewall."""
    if not _settings_lock.acquire(blocking=False):
        return 409, {"success": False, "error": "Сохранение настроек уже выполняется."}
    try:
        try:
            new4 = parse_client_subnet(raw4, 4)
            new6 = parse_client_subnet(raw6, 6, allow_empty=True)
        except ValueError as e:
            return 400, {"success": False, "error": str(e)}

        old4 = current_client_subnet()
        old6 = current_client_subnet6()
        try:
            actual = read_router_client_range()
        except Exception as e:
            return 502, {
                "success": False,
                "error": "Не удалось прочитать правила 3011: " + str(e).replace("\n", " ")[:400],
            }
        if not actual.get("nat") or not actual.get("quic"):
            return 409, {
                "success": False,
                "error": "На 3011 не найдены правила перехвата. Импортируйте mikrotik/setup.rsc или восстановите правила, затем повторите.",
            }
        rollback4 = actual["nat"]
        rollback6 = actual.get("ipv6") or old6
        if new6 and not rollback6:
            return 409, {
                "success": False,
                "error": "Не удалось определить текущий IPv6-диапазон правила на 3011; измените только IPv4 или сначала восстановите IPv6-правило.",
            }

        logger.info(
            "client range change requested: router=%s/%s -> %s/%s (config %s/%s)",
            actual["nat"], actual.get("ipv6") or "-", new4, new6 or "(keep)", old4 or "-", old6 or "-",
        )
        try:
            _write_router_client_range(new4, new6)
        except Exception as e:
            err = str(e).replace("\n", " ")
            rollback_ok = True
            rollback_err = None
            try:
                _write_router_client_range(rollback4, rollback6 if new6 else "")
            except Exception as re:
                rollback_ok = False
                rollback_err = str(re).replace("\n", " ")
            msg = "Не удалось применить диапазон на 3011: " + err[:400]
            if rollback_ok:
                msg += ". Прежние значения правил восстановлены."
            else:
                msg += ". ВНИМАНИЕ: откат не удался: " + str(rollback_err)[:300]
            logger.error("client range apply failed: %s", msg)
            return 502, {"success": False, "error": msg}

        updates = {"client_subnet": new4}
        if new6:
            updates["client_subnet6"] = new6
        net4 = ipaddress.ip_network(new4, strict=False)
        for key in ("proxy_allowed_remote", "dashboard_allowed_remote"):
            allowed = _allowed_list(key)
            if not _subnet_covered(net4, allowed):
                updates[key] = allowed + [new4]
        try:
            save_config(updates)
        except Exception as e:
            rb_ok = True
            rb_err = None
            try:
                _write_router_client_range(rollback4, rollback6 if new6 else "")
            except Exception as re:
                rb_ok = False
                rb_err = str(re).replace("\n", " ")
            msg = "Диапазон применён на 3011, но конфигурация не сохранена: %s." % e
            if rb_ok:
                msg += " Прежние значения правил на 3011 восстановлены."
            else:
                msg += " Откат на 3011 не удался: " + str(rb_err)[:300]
            logger.error("client range config save failed: %s", msg)
            return 500, {"success": False, "error": msg}

        fw = {"success": True, "changed": [], "missing": [], "error": None}
        try:
            rc, out, err = run_ps_file(FIREWALL_CLIENT_PS1, 30, ["-Subnet", new4])
            res = last_json_line(out)
            fw = {
                "success": bool(res.get("success")),
                "changed": res.get("changed") or [],
                "missing": res.get("missing") or [],
                "error": res.get("error"),
            }
        except Exception as e:
            fw = {"success": False, "changed": [], "missing": [], "error": str(e)[-300:]}

        warnings = []
        if fw.get("success") is False:
            warnings.append(
                "Диапазон на 3011 применён, но правила фаервола Windows не обновлены: %s. "
                "Добавьте %s в разрешённые удалённые адреса ytpc-proxy-in / ytpc-dashboard-in "
                "или переустановите pc/install.ps1 от администратора." % (fw.get("error") or "неизвестная ошибка", new4)
            )
        elif fw.get("missing"):
            warnings.append(
                "Правила фаервола Windows не найдены: %s. Панель и прокси доступны с этого ПК; "
                "чтобы открыть доступ из LAN/WireGuard, запустите pc/install.ps1 от администратора." % ", ".join(fw["missing"])
            )
        elif fw.get("changed"):
            logger.info("windows firewall updated for %s: %s", new4, ", ".join(fw["changed"]))

        wake_router_poller()
        invalidate_system_cache()
        logger.info("client range applied: %s -> %s%s", old4 or "-", new4, ("; ipv6 -> " + new6) if new6 else "")
        return 200, {
            "success": True,
            "client_subnet": new4,
            "client_subnet6": new6 or current_client_subnet6(),
            "router": {"changed": ["nat", "quic"] + (["ipv6"] if new6 else [])},
            "firewall": fw,
            "warnings": warnings,
        }
    finally:
        _settings_lock.release()


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "YT-Dashboard/1.0"
    sys_version = ""

    def log_message(self, fmt, *args):
        logger.debug("http %s " + fmt, self.client_address[0], *args)

    def _send(self, code, body, content_type, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                html = DASHBOARD_HTML.read_text(encoding="utf-8")
                self._send(200, html, "text/html; charset=utf-8")
            elif path == "/api/status":
                self._json(200, build_status())
            elif path == "/api/health":
                self._json(200, {"ok": True, "time": time.time()})
            elif path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._json(404, {"error": "not found"})
        except Exception as e:
            logger.exception("GET %s failed", path)
            self._json(500, {"error": str(e)})

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/api/proxy/restart", "/api/settings/client-range"):
            self._json(404, {"success": False, "error": "not found"})
            return

        # CSRF guard: require our custom header and same-origin when Origin is present.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if origin and host and urlparse(origin).netloc != host:
            self._json(403, {"success": False, "error": "forbidden origin"})
            return

        if path == "/api/proxy/restart":
            if self.headers.get("X-Dashboard-Action") != "restart-proxy":
                self._json(403, {"success": False, "error": "missing X-Dashboard-Action header"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(min(length, 4096))
            except Exception:
                pass
            code, result = restart_proxy()
            invalidate_system_cache()
            self._json(code, result)
            return

        if self.headers.get("X-Dashboard-Action") != "set-client-range":
            self._json(403, {"success": False, "error": "missing X-Dashboard-Action header"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 4096:
                raise ValueError("пустое или слишком большое тело запроса")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("ожидается JSON-объект")
        except Exception as e:
            self._json(400, {"success": False, "error": "некорректный запрос: %s" % e})
            return
        code, result = set_client_range(payload.get("subnet"), payload.get("subnet6"))
        self._json(code, result)


def main():
    setup_logging()
    logger.info("dashboard starting on %s:%s pid=%s", LISTEN_HOST, LISTEN_PORT, os.getpid())
    t = threading.Thread(target=router_loop, name="router-3011", daemon=True)
    t.start()
    server = DashboardServer((LISTEN_HOST, LISTEN_PORT), Handler)
    logger.info("dashboard listening on http://%s:%s", LISTEN_HOST, LISTEN_PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
