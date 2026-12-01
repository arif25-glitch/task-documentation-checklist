"""Public, read-only sharing over a Cloudflare quick tunnel.

The tunnel is started on demand from the UI, the URL is remembered across
service restarts, and every request that arrives through it must carry the
share token and must be a GET. Nothing in this module touches the checklist DB.
"""

import json
import os
import re
import signal
import subprocess
import threading
import time
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get("CHECKLIST_STATE_DIR") or BASE
STATE_PATH = os.path.join(STATE_DIR, "share.json")
LOG_PATH = os.path.join(STATE_DIR, "share.log")
BINARY = os.environ.get("CLOUDFLARED", "/usr/local/bin/cloudflared")
LOCAL = os.environ.get("CHECKLIST_LOCAL", "http://127.0.0.1:8090")
URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
LOCK = threading.RLock()


def _read():
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _write(data):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, STATE_PATH)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8") as fh:
            state = fh.read().rsplit(")", 1)[1].split()[0]
        return state != "Z"
    except (OSError, IndexError):
        return False


def _clear():
    try:
        os.remove(STATE_PATH)
    except OSError:
        pass


def status():
    """Current share state, pruning a state file whose process died."""
    data = _read()
    if not data:
        return {"active": False}
    if not _alive(data.get("pid")):
        _clear()
        return {"active": False}
    return {
        "active": True,
        "url": data.get("url"),
        "token": data.get("token"),
        "started_at": data.get("started_at"),
        "pid": data.get("pid"),
        "list_id": data.get("list_id"),
    }


def start(list_id=None):
    """Start a quick tunnel for one list, or return the one already running.

    A link only ever exposes a single list, so asking to share a different
    list tears the old tunnel down instead of widening the existing link.
    """
    if list_id is not None:
        list_id = int(list_id)
    with LOCK:
        current = status()
        if current.get("active") and current.get("url"):
            if current.get("list_id") == list_id:
                return current
            stop()

        if not os.path.isfile(BINARY):
            raise RuntimeError("cloudflared is not installed")

        token = uuid.uuid4().hex
        started = time.strftime("%Y-%m-%dT%H:%M:%S")
        log = open(LOG_PATH, "ab", buffering=0)
        log.write(f"\n=== share start {started} ===\n".encode())
        proc = subprocess.Popen(
            [BINARY, "tunnel", "--no-autoupdate", "--url", LOCAL],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

        found = {"event": threading.Event()}

        def pump():
            for raw in proc.stdout:
                log.write(raw)
                text = raw.decode("utf-8", "replace")
                m = URL_RE.search(text)
                if m and "url" not in found:
                    found["url"] = m.group(0)
                    found["event"].set()

        threading.Thread(target=pump, daemon=True).start()

        found["event"].wait(25)
        if not found.get("url"):
            proc.terminate()
            raise RuntimeError("tunnel did not report a URL; see share.log")

        data = {
            "pid": proc.pid,
            "url": found["url"],
            "token": token,
            "started_at": started,
            "list_id": list_id,
        }
        _write(data)
        return {"active": True, **data}


def stop():
    """Stop the tunnel and forget its URL."""
    with LOCK:
        data = _read()
        if not data:
            return {"active": False}
        pid = data.get("pid")
        if _alive(pid):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
            for _ in range(40):
                if not _alive(pid):
                    break
                time.sleep(0.1)
        _clear()
        return {"active": False}


def check(token):
    """True when this request may read through the public tunnel."""
    data = status()
    if not data.get("active"):
        return False
    return bool(token) and token == data.get("token")


def scope(token):
    """List id this token may read, or None when the token is not valid."""
    data = status()
    if not data.get("active") or not token or token != data.get("token"):
        return None
    return data.get("list_id")
