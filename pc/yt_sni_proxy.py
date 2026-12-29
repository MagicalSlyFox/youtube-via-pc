# Minimal TLS SNI pass-through proxy for YouTube/Google traffic on the PC.
# It reads the TLS ClientHello SNI and tunnels the raw TLS stream to host:443.
# The PC originates the upstream connection itself (through zapret), so
# RouterOS does not have to hairpin-forward returning packets to the phone.
#
# Usage: python yt_sni_proxy.py [listen_port]
# Settings are read from config.json next to this script (or YT_CONFIG).

import asyncio
import json
import logging
import os
import socket
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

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
LISTEN_HOST = str(CONFIG.get("proxy_host", "0.0.0.0"))
_CFG_PORT = int(CONFIG.get("proxy_port", 8443))
LISTEN_PORT = int(sys.argv[1]) if len(sys.argv) > 1 else _CFG_PORT
UPSTREAM_PORT = 443
MAX_HELLO = 65536
HANDSHAKE_TIMEOUT = 12.0
CONNECT_TIMEOUT = 15.0
LOG_PATH = str(CONFIG.get("proxy_log") or (BASE_DIR / "yt_sni_proxy.log"))

# Only Google/YouTube hostnames are allowed through this LAN proxy.
ALLOWED_SUFFIXES = (
    "youtube.com",
    "youtu.be",
    "yt.be",
    "googlevideo.com",
    "ytimg.com",
    "ggpht.com",
    "googleusercontent.com",
    "youtube-nocookie.com",
    "youtubekids.com",
    "googleapis.com",
    "google.com",
    "google.ru",
    "google.kz",
    "google.by",
    "google.com.ua",
    "google.co.uk",
    "google.de",
    "google.fr",
    "google.it",
    "google.es",
    "google.pl",
    "google.com.tr",
    "gstatic.com",
    "googleadservices.com",
    "googlesyndication.com",
    "googletagmanager.com",
    "googletagservices.com",
    "google-analytics.com",
    "app-measurement.com",
    "crashlytics.com",
    "doubleclick.net",
    "gvt1.com",
    "gvt2.com",
)

logger = logging.getLogger("yt_sni_proxy")


def setup_logging():
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = RotatingFileHandler(LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)


def read_u16(data, pos):
    if pos + 2 > len(data):
        return None
    return int.from_bytes(data[pos:pos + 2], "big")


def parse_client_hello(body):
    """Extract SNI hostname from a TLS ClientHello handshake body."""
    # version(2) + random(32)
    if len(body) < 34:
        return None
    pos = 34
    if pos + 1 > len(body):
        return None
    sid_len = body[pos]
    pos += 1 + sid_len
    cs_len = read_u16(body, pos)
    if cs_len is None:
        return None
    pos += 2 + cs_len
    if pos + 1 > len(body):
        return None
    cm_len = body[pos]
    pos += 1 + cm_len
    ext_len = read_u16(body, pos)
    if ext_len is None:
        return None
    pos += 2
    end = min(pos + ext_len, len(body))
    while pos + 4 <= end:
        etype = read_u16(body, pos)
        elen = read_u16(body, pos + 2)
        if etype is None or elen is None:
            return None
        pos += 4
        if pos + elen > end:
            return None
        if etype == 0:  # server_name
            ext = body[pos:pos + elen]
            if len(ext) < 2:
                return None
            list_len = read_u16(ext, 0)
            if list_len is None:
                return None
            p = 2
            list_end = min(2 + list_len, len(ext))
            while p + 3 <= list_end:
                name_type = ext[p]
                name_len = read_u16(ext, p + 1)
                if name_len is None:
                    return None
                p += 3
                if name_type == 0 and p + name_len <= len(ext):
                    try:
                        return ext[p:p + name_len].decode("ascii")
                    except UnicodeDecodeError:
                        return None
                p += name_len
        pos += elen
    return None


def try_parse_sni(buf):
    """Return (sni, need_more). sni is None until a complete hello is read."""
    if len(buf) < 5:
        return None, True
    off = 0
    hs = bytearray()
    while off + 5 <= len(buf):
        typ = buf[off]
        rec_len = int.from_bytes(buf[off + 3:off + 5], "big")
        if typ != 0x16 or rec_len > 18432:
            return None, False
        if off + 5 + rec_len > len(buf):
            return None, True
        hs.extend(buf[off + 5:off + 5 + rec_len])
        off += 5 + rec_len
        if len(hs) >= 4:
            if hs[0] != 1:
                return None, False
            hs_len = int.from_bytes(hs[1:4], "big")
            if hs_len > MAX_HELLO:
                return None, False
            if len(hs) >= 4 + hs_len:
                return parse_client_hello(bytes(hs[4:4 + hs_len])), False
    return None, True


def is_allowed(host):
    if not host:
        return False
    h = host.lower().rstrip(".")
    return any(h == s or h.endswith("." + s) for s in ALLOWED_SUFFIXES)


def set_nodelay(writer):
    try:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass


async def pipe(reader, writer, counter):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
            counter[0] += len(data)
    except (asyncio.CancelledError, GeneratorExit):
        raise
    except Exception as e:
        return "err:" + type(e).__name__
    # Propagate a clean half-close so the peer can finish its response.
    try:
        if writer.can_write_eof():
            writer.write_eof()
    except Exception:
        pass
    return "eof"


def task_status(task):
    if task.cancelled():
        return "cancelled"
    if not task.done():
        return "pending"
    exc = task.exception()
    if exc is not None:
        return "exception:" + type(exc).__name__
    return str(task.result())


async def handle(reader, writer):
    peer = writer.get_extra_info("peername")
    peer_s = "%s:%s" % (peer[0], peer[1]) if peer else "?"
    started = time.monotonic()
    up_writer = None
    sni = None
    c2u = [0]
    u2c = [0]
    try:
        buf = bytearray()
        deadline = started + HANDSHAKE_TIMEOUT
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                logger.info("timeout waiting client hello peer=%s bytes=%d", peer_s, len(buf))
                return
            chunk = await asyncio.wait_for(reader.read(4096), left)
            if not chunk:
                return
            buf.extend(chunk)
            if len(buf) > MAX_HELLO:
                logger.info("client hello too large peer=%s bytes=%d", peer_s, len(buf))
                return
            sni, need_more = try_parse_sni(buf)
            if sni:
                break
            if not need_more:
                logger.info("unparseable tls hello peer=%s bytes=%d first=%s", peer_s, len(buf), bytes(buf[:8]).hex())
                return

        if not is_allowed(sni):
            logger.info("denied sni=%s peer=%s", sni or "<none>", peer_s)
            return

        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(sni, UPSTREAM_PORT, family=socket.AF_INET),
                CONNECT_TIMEOUT,
            )
        except Exception as e:
            logger.info("upstream connect failed sni=%s peer=%s err=%r", sni, peer_s, e)
            return

        set_nodelay(writer)
        set_nodelay(up_writer)
        up_writer.write(buf)
        await up_writer.drain()

        t1 = asyncio.create_task(pipe(reader, up_writer, c2u))
        t2 = asyncio.create_task(pipe(up_reader, writer, u2c))
        done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        first_task = t1 if t1 in done else t2
        first_status = task_status(first_task)
        # If either side failed (reset, broken pipe, ...), tear the other side
        # down promptly so the app does not sit in a multi-second read timeout.
        # If the app abandoned a speculative connection before any data flowed,
        # release the upstream socket quickly. If data is flowing and the close
        # was clean, give the other direction up to 10 minutes: a data-bearing
        # half-closed connection can legitimately stream for a long time and
        # must not be cut off.
        if pending:
            if first_status.startswith("err") or first_status.startswith("exception"):
                grace = 0.1
            elif c2u[0] == 0 and u2c[0] == 0:
                grace = 0.5
            else:
                grace = 600.0
            await asyncio.wait(pending, timeout=grace)
            for p in pending:
                p.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        dur = time.monotonic() - started
        logger.info(
            "closed sni=%s peer=%s dur=%.1fs up=%d down=%d first=%s status_client_up=%s status_up_client=%s",
            sni, peer_s, dur, c2u[0], u2c[0],
            "client_up" if first_task is t1 else "up_client",
            task_status(t1), task_status(t2),
        )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.info("error sno=%s peer=%s err=%r", sni or "<none>", peer_s, e)
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        if up_writer is not None:
            try:
                up_writer.close()
                await up_writer.wait_closed()
            except Exception:
                pass


async def main():
    setup_logging()
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT, reuse_address=True)
    addrs = ", ".join(str(s.getsockname()) for s in server.sockets or [])
    logger.info("listening on %s (SNI pass-through proxy)", addrs)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
