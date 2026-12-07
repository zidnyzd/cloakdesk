"""Pengawas tab Chromium yang hanya mendeteksi dan mencatat masalah tanpa mengubah tab."""
import json
import os
import threading
import time
import urllib.request

DEFAULT_INTERVAL_SECONDS = 30.0
MIN_INTERVAL_SECONDS = 5.0
PROBE_TIMEOUT_SECONDS = 2.0
CONTENT_MIN_LEN = 20
LOADING_MAX_SECONDS = 120.0
LOG_MAX_BYTES = 1024 * 1024
LOG_FILENAME = "tab-watchdog.log"
LOG_BACKUP_FILENAME = "tab-watchdog.log.1"

PROBE_EXPRESSION = (
    "JSON.stringify({"
    "u: String(location.href || ''),"
    "t: String(document.title || ''),"
    "r: String(document.readyState || ''),"
    "n: document.body && typeof document.body.innerText === 'string' "
    "? document.body.innerText.trim().length : 0,"
    "f: document.querySelectorAll ? document.querySelectorAll('iframe').length : 0,"
    "h: Boolean(document.hidden)"
    "})"
)

_lock = threading.Lock()
_stop_event = threading.Event()
_thread = None
_issues = {}
_targets = {}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_http_url(url):
    return isinstance(url, str) and (
        url.startswith("http://") or url.startswith("https://")
    )


def _had_content(previous):
    if not isinstance(previous, dict):
        return False
    if previous.get("had_content"):
        return True
    prev_n = previous.get("n")
    if _is_number(prev_n) and prev_n >= CONTENT_MIN_LEN:
        return True
    max_n = previous.get("max_n")
    if _is_number(max_n) and max_n >= CONTENT_MIN_LEN:
        return True
    return False


def _interval_seconds():
    raw = os.environ.get("ANTIDETECT_TAB_WATCHDOG_INTERVAL")
    if raw is None or not str(raw).strip():
        return DEFAULT_INTERVAL_SECONDS
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_SECONDS
    return max(MIN_INTERVAL_SECONDS, parsed)


def classify(probe, previous, age_seconds):
    """Klasifikasi status satu tab berdasarkan hasil probe CDP dan riwayat sebelumnya."""
    if probe is None or isinstance(probe, BaseException) or not isinstance(probe, dict):
        return "tidak_menjawab"

    ready_state = probe.get("r")
    if (
        ready_state == "loading"
        and _is_number(age_seconds)
        and age_seconds > LOADING_MAX_SECONDS
    ):
        return "memuat_lama"

    url = probe.get("u") or ""
    text_len = probe.get("n")
    iframe_count = probe.get("f")
    if (
        ready_state == "complete"
        and _is_http_url(url)
        and _is_number(text_len)
        and text_len < CONTENT_MIN_LEN
        and _is_number(iframe_count)
        and iframe_count == 0
        and _had_content(previous)
    ):
        return "kosong"

    return None


def _write_log(profile_id, record, profiles_dir=None):
    if profiles_dir is None:
        from . import launcher

        base_dir = launcher.PROFILES_DIR
    else:
        base_dir = profiles_dir
    log_path = base_dir / str(profile_id) / LOG_FILENAME
    backup_path = log_path.with_name(LOG_BACKUP_FILENAME)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    encoded = line.encode("utf-8")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists():
            size = log_path.stat().st_size
            if size > 0 and size + len(encoded) > LOG_MAX_BYTES:
                os.replace(log_path, backup_path)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _fetch_targets(debugging_address, timeout=PROBE_TIMEOUT_SECONDS):
    url = f"http://{debugging_address}/json/list"
    with urllib.request.urlopen(url, timeout=timeout) as response:
        data = json.load(response)
    if not isinstance(data, list):
        return []
    return data


def _probe_target(ws_client, ws_url, timeout=PROBE_TIMEOUT_SECONDS):
    payload = json.dumps({
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {"expression": PROBE_EXPRESSION, "returnByValue": True},
    })
    deadline = time.monotonic() + float(timeout)
    ws = None
    try:
        # Tekan header Origin agar handshake CDP lokal tidak ditolak 403.
        ws = ws_client.create_connection(
            ws_url, timeout=timeout, suppress_origin=True
        )
        ws.send(payload)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if hasattr(ws, "settimeout"):
                ws.settimeout(remaining)
            raw = ws.recv()
            if not raw:
                return None
            msg = json.loads(raw)
            if not isinstance(msg, dict) or msg.get("id") != 1:
                continue
            if "error" in msg:
                return None
            outer = msg.get("result")
            if not isinstance(outer, dict) or "exceptionDetails" in outer:
                return None
            inner = outer.get("result")
            if not isinstance(inner, dict):
                return None
            value = inner.get("value")
            if isinstance(value, str):
                parsed = json.loads(value)
                return parsed if isinstance(parsed, dict) else None
            if isinstance(value, dict):
                return value
            return None
    except Exception:
        return None
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def scan_once(now=None):
    """Jalankan satu siklus pemeriksaan tab untuk seluruh instance profil terbuka."""
    from . import launcher

    try:
        instances = launcher.open_instances()
    except Exception:
        return []

    check_time = float(time.time() if now is None else now)
    active_profiles = {
        inst["profile_id"]
        for inst in instances
        if isinstance(inst, dict) and inst.get("profile_id") is not None
    }

    with _lock:
        for key in list(_issues.keys()):
            if key[0] not in active_profiles:
                _issues.pop(key, None)
        for key in list(_targets.keys()):
            if key[0] not in active_profiles:
                _targets.pop(key, None)

    if not instances:
        return []

    # Impor sebelum loop agar ketiadaan paket websocket tidak dianggap tab macet.
    try:
        import websocket as ws_client
    except Exception:
        return issues()

    seen_by_profile = {}
    all_fetched = {}
    results = []

    for inst in instances:
        if not isinstance(inst, dict):
            continue
        profile_id = inst.get("profile_id")
        debugging_address = inst.get("debugging_address")
        engine_pid = inst.get("pid")
        if profile_id is None or not debugging_address:
            continue
        all_fetched.setdefault(profile_id, True)
        seen_by_profile.setdefault(profile_id, set())

        try:
            targets = _fetch_targets(debugging_address, timeout=PROBE_TIMEOUT_SECONDS)
        except Exception:
            all_fetched[profile_id] = False
            continue

        for target in targets:
            if not isinstance(target, dict) or target.get("type") != "page":
                continue
            target_id = target.get("id")
            if not target_id:
                continue
            seen_by_profile[profile_id].add(target_id)
            ws_url = target.get("webSocketDebuggerUrl")
            if not ws_url:
                continue
            probe = _probe_target(ws_client, ws_url, timeout=PROBE_TIMEOUT_SECONDS)
            results.append((
                profile_id,
                target_id,
                engine_pid,
                target.get("url") or "",
                target.get("title") or "",
                probe,
            ))

    log_events = []
    ts_int = int(check_time)

    with _lock:
        for profile_id, ok in all_fetched.items():
            if not ok:
                continue
            seen_ids = seen_by_profile.get(profile_id, set())
            for key in list(_issues.keys()):
                if key[0] == profile_id and key[1] not in seen_ids:
                    _issues.pop(key, None)
            for key in list(_targets.keys()):
                if key[0] == profile_id and key[1] not in seen_ids:
                    _targets.pop(key, None)

        for profile_id, target_id, engine_pid, fallback_url, fallback_title, probe in results:
            key = (profile_id, target_id)
            state = _targets.get(key)
            if state is None:
                state = {"first_seen": check_time, "had_content": False, "max_n": 0}
                _targets[key] = state
            age_seconds = max(0.0, check_time - state["first_seen"])
            kind = classify(probe, state, age_seconds)

            if isinstance(probe, dict):
                text_len = probe.get("n")
                if _is_number(text_len):
                    if text_len >= CONTENT_MIN_LEN:
                        state["had_content"] = True
                    if text_len > state["max_n"]:
                        state["max_n"] = int(text_len)
                url = probe.get("u") or fallback_url
                title = probe.get("t") if probe.get("t") is not None else fallback_title
            else:
                url = fallback_url
                title = fallback_title

            prev_issue = _issues.get(key)
            if kind is not None:
                if prev_issue is None or prev_issue.get("kind") != kind:
                    _issues[key] = {
                        "profile_id": profile_id,
                        "target_id": target_id,
                        "url": url,
                        "title": title,
                        "kind": kind,
                        "since": ts_int,
                        "pid": engine_pid,
                    }
                    log_events.append((
                        profile_id,
                        {
                            "ts": ts_int,
                            "event": "issue",
                            "profile_id": profile_id,
                            "target_id": target_id,
                            "kind": kind,
                            "url": url,
                            "title": title,
                            "pid": engine_pid,
                        },
                    ))
                else:
                    prev_issue["url"] = url
                    prev_issue["title"] = title
                    prev_issue["pid"] = engine_pid
            elif prev_issue is not None:
                _issues.pop(key, None)
                log_events.append((
                    profile_id,
                    {
                        "ts": ts_int,
                        "event": "recovered",
                        "profile_id": profile_id,
                        "target_id": target_id,
                        "kind": None,
                        "previous_kind": prev_issue.get("kind"),
                        "url": url,
                        "title": title,
                        "pid": engine_pid,
                    },
                ))

        snapshot = [dict(item) for item in _issues.values()]

    for profile_id, record in log_events:
        _write_log(profile_id, record)

    snapshot.sort(key=lambda item: (item["since"], str(item["profile_id"]), str(item["target_id"])))
    return snapshot


def issues():
    """Kembalikan salinan daftar issue tab aktif secara thread-safe."""
    with _lock:
        snapshot = [dict(item) for item in _issues.values()]
    snapshot.sort(key=lambda item: (item["since"], str(item["profile_id"]), str(item["target_id"])))
    return snapshot


def clear_issue(profile_id, target_id):
    """Hapus issue satu target dari memori setelah dimuat ulang pengguna."""
    now = time.time()
    removed = False
    with _lock:
        direct_key = (profile_id, target_id)
        if direct_key in _issues:
            _issues.pop(direct_key, None)
            removed = True
        else:
            for key in list(_issues.keys()):
                if str(key[0]) == str(profile_id) and str(key[1]) == str(target_id):
                    _issues.pop(key, None)
                    removed = True
        for key, state in list(_targets.items()):
            if str(key[0]) == str(profile_id) and str(key[1]) == str(target_id):
                state["first_seen"] = now
    return removed


def reset_state():
    """Kosongkan state memori watchdog untuk keperluan pengujian."""
    with _lock:
        _issues.clear()
        _targets.clear()


def start():
    """Mulai satu thread daemon pengawas tab secara idempotent."""
    global _thread
    if os.environ.get("ANTIDETECT_TAB_WATCHDOG") == "0":
        return None
    with _lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        _stop_event.clear()
        interval = _interval_seconds()

        def _worker():
            while not _stop_event.wait(interval):
                try:
                    scan_once()
                except Exception:
                    pass

        _thread = threading.Thread(
            target=_worker, name="antidetect-tab-watchdog", daemon=True
        )
        _thread.start()
        return _thread


def stop(timeout=2.0):
    """Hentikan thread daemon pengawas tab jika sedang berjalan."""
    global _thread
    with _lock:
        _stop_event.set()
        thread = _thread
        _thread = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
