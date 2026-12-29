#!/usr/bin/env python3
# Web dashboard for the YouTube-via-PC prototype.
# Standard library only: HTTP server + status API + small background router poller.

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


def load_config():
    path = Path(os.environ.get("YT_CONFIG", str(BASE_DIR / "config.json")))
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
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
WB_DRIVER = BASE_DIR / "wb_driver.py"
PYTHON_EXE = Path(sys.executable).with_name("python.exe")
ROUTER_HOST = str(CONFIG.get("router_host", "10.77.31.1"))
LISTEN_HOST = str(CONFIG.get("dashboard_host", "0.0.0.0"))
LISTEN_PORT = int(CONFIG.get("dashboard_port", 8090))
PROXY_PORT = int(CONFIG.get("proxy_port", 8443))
PROXY_TASK_NAME = str(CONFIG.get("task_proxy_name", "YoutubeViaPcProxy"))
ROUTER_OK_INTERVAL = 20.0
ROUTER_FAIL_INTERVAL = 8.0
SYS_CACHE_TTL = 2.0

logger = logging.getLogger("yt_dashboard")

ROUTER_COMMANDS = [
    "/ip firewall nat print stats without-paging where comment=phone-youtube-sni-proxy",
    "/ip firewall filter print stats without-paging where comment=phone-youtube-block-quic",
    "/ipv6 firewall filter print stats without-paging where comment=phone-block-ipv6",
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


def collect_router_rules():
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.run(
        [str(PYTHON_EXE), str(WB_DRIVER), ROUTER_HOST] + ROUTER_COMMANDS,
        cwd=str(BASE_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=45,
    )
    out = proc.stdout.decode("utf-8", errors="replace")
    if "Traceback" in out or "AuthenticationError" in out or "syntax error" in out or proc.returncode != 0:
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        raise RuntimeError("wb_driver: " + (" | ".join(lines[-3:]) if lines else "exit %s" % proc.returncode))

    parsed = {}
    for part in out.split("### CMD: ")[1:]:
        first, _, body = part.partition("\n")
        if "phone-youtube-sni-proxy" in first:
            parsed["nat"] = parse_rule_stats(body)
        elif "phone-youtube-block-quic" in first:
            parsed["quic"] = parse_rule_stats(body)
        elif "phone-block-ipv6" in first:
            parsed["ipv6"] = parse_rule_stats(body)
    missing = [k for k in ("nat", "quic", "ipv6") if k not in parsed]
    if missing:
        raise RuntimeError("wb_driver: не разобраны ответы для " + ", ".join(missing))
    return parsed


def router_loop():
    global _router_state
    prev_rules = None
    prev_ts = None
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
            sleep_for = ROUTER_FAIL_INTERVAL
        time.sleep(sleep_for)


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
            "detail": "На 3011 нет правила phone-youtube-sni-proxy — YouTube с телефона идёт мимо ПК.",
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
            detail = "Идёт трафик с телефона; последняя активность %s с назад." % int(age)
        else:
            detail = "Есть открытые TCP-сессии с телефона."
        return {"state": "ok", "title": "Работает", "detail": detail}

    detail = "Прокси слушает %s, перехват на 3011 включён. Активности с телефона сейчас нет." % PROXY_PORT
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
        "version": "1.0",
        "meta": {
            "router_host": ROUTER_HOST,
            "proxy_port": PROXY_PORT,
            "dashboard_port": LISTEN_PORT,
            "phone_ipv4": str(CONFIG.get("phone_ipv4", "")),
            "task_proxy_name": PROXY_TASK_NAME,
        },
        "proxy": proxy,
        "router": router,
        "overall": overall,
        "refresh_seconds": 5,
    }


_restart_lock = threading.Lock()


def restart_proxy():
    if not _restart_lock.acquire(blocking=False):
        return 409, {"success": False, "error": "Перезапуск уже выполняется."}
    try:
        logger.info("proxy restart requested")
        invalidate_system_cache()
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
        if path != "/api/proxy/restart":
            self._json(404, {"success": False, "error": "not found"})
            return

        # CSRF guard: require our custom header and same-origin when Origin is present.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if origin and host and urlparse(origin).netloc != host:
            self._json(403, {"success": False, "error": "forbidden origin"})
            return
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
