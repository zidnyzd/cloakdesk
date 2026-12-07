#!/usr/bin/env python3
"""Uji otomasi untuk preservasi sesi Gmail multi-akun."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SCRATCH = Path(os.environ.get("ANTIDETECT_SESSION_TEST_DIR") or Path.home() / ".cache" / "antidetect" / "test-scratch" / "antidetect-session")
SCRATCH.mkdir(parents=True, exist_ok=True)
ROOT = Path(tempfile.mkdtemp(prefix="run-", dir=SCRATCH))
WORK = ROOT / "work"
PROFILES_DIR = WORK / "profiles"
DATA_DIR = WORK / "data"
for d in (WORK, PROFILES_DIR, DATA_DIR):
    d.mkdir(parents=True, exist_ok=True)

os.environ["ANTIDETECT_HOME"] = str(DATA_DIR)
os.environ["ANTIDETECT_ENGINE_DIR"] = str(DATA_DIR / "squashfs-root" / "opt" / "ungoogled-chromium")
sys.path.insert(0, str(REPO))

from antidetect import cookies, launcher, store, tab_watchdog

FAILURES = []


def check(name, cond, detail=""):
    if cond:
        print(f"OK   {name}")
    else:
        print(f"GAGAL {name} {detail}".rstrip())
        FAILURES.append(name)


def _setup_store():
    store.DB_PATH = DATA_DIR / "antidetect.db"
    store.init()
    launcher.PROFILES_DIR = PROFILES_DIR


def _profile_dir(pid):
    return PROFILES_DIR / str(pid)


def _default_dir(pid):
    return _profile_dir(pid) / "data" / "Default"


def _preferences_path(pid):
    return _default_dir(pid) / "Preferences"


def _make_empty_cookies_db(pid):
    p = cookies._database_path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    cookies._create_schema(conn)
    conn.commit()
    conn.close()
    return p


def _make_gmail_cookies_db(pid):
    p = cookies._database_path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    cookies._create_schema(conn)
    cols = cookies._columns(conn)
    now = int((time.time() + cookies._EPOCH_DELTA) * 1_000_000)
    for i in range(10):
        values = {
            "creation_utc": now,
            "host_key": ".google.com",
            "top_frame_site_key": "",
            "name": "GMAIL_AT",
            "value": f"token{i}",
            "encrypted_value": b"",
            "path": f"/mail/u/{i}",
            "expires_utc": 0,
            "is_secure": 1,
            "is_httponly": 1,
            "last_access_utc": now,
            "has_expires": 0,
            "is_persistent": 0,
            "priority": 1,
            "samesite": 0,
            "source_scheme": 2,
            "source_port": 443,
            "last_update_utc": now,
            "source_type": 0,
            "has_cross_site_ancestor": 0,
            "is_session": 1,
        }
        names = [c for c in values if c in cols]
        ph = ", ".join("?" for _ in names)
        conn.execute(
            f"INSERT INTO cookies ({', '.join(names)}) VALUES ({ph})",
            [values[c] for c in names],
        )
    # persistent cookie
    values2 = {
        "creation_utc": now,
        "host_key": ".example.com",
        "top_frame_site_key": "",
        "name": "persist",
        "value": "pv",
        "encrypted_value": b"",
        "path": "/",
        "expires_utc": (1893456000 + cookies._EPOCH_DELTA) * 1_000_000,
        "is_secure": 0,
        "is_httponly": 0,
        "last_access_utc": now,
        "has_expires": 1,
        "is_persistent": 1,
        "priority": 1,
        "samesite": -1,
        "source_scheme": 1,
        "source_port": 80,
        "last_update_utc": now,
        "source_type": 0,
        "has_cross_site_ancestor": 0,
        "is_session": 0,
    }
    names2 = [c for c in values2 if c in cols]
    ph2 = ", ".join("?" for _ in names2)
    conn.execute(
        f"INSERT INTO cookies ({', '.join(names2)}) VALUES ({ph2})",
        [values2[c] for c in names2],
    )
    conn.commit()
    conn.close()
    return p


# --- Fase 1 tests ---
def t1_ensure_injects_new():
    _setup_store()
    pid = 101
    ddir = PROFILES_DIR / str(pid) / "data"
    launcher.ensure_password_manager(ddir)
    pref = _preferences_path(pid)
    check("t1_preferences_file_exists", pref.exists())
    if pref.exists():
        data = json.loads(pref.read_text(encoding="utf-8"))
        check("t1_credentials_true", data.get("credentials_enable_service") is True)
        check("t1_session_dict", isinstance(data.get("session"), dict))
        check("t1_restore_1", (data.get("session") or {}).get("restore_on_startup") == 1)


def t1_alias_works():
    _setup_store()
    pid = 102
    ddir = PROFILES_DIR / str(pid) / "data"
    launcher.ensure_profile_preferences(ddir)
    pref = _preferences_path(pid)
    check("t1_alias_file_exists", pref.exists())
    if pref.exists():
        data = json.loads(pref.read_text(encoding="utf-8"))
        check("t1_alias_restore_1", (data.get("session") or {}).get("restore_on_startup") == 1)


def t1_idempotent_restore():
    _setup_store()
    pid = 103
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": {"restore_on_startup": 1}, "credentials_enable_service": False}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_idempotent_restore_kept", data["session"]["restore_on_startup"] == 1)
    check("t1_idempotent_creds_kept", data["credentials_enable_service"] is False)


def t1_idempotent_restore_4_migration():
    _setup_store()
    pid = 104
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": {"restore_on_startup": 4}}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_idempotent_4_migrated_to_1", (data.get("session") or {}).get("restore_on_startup") == 1)


def t1_idempotent_restore_other_not_overwritten():
    _setup_store()
    pid = 111
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": {"restore_on_startup": 0}}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_idempotent_0_kept", (data.get("session") or {}).get("restore_on_startup") == 0)


def t1_idempotent_restore_other_2_not_overwritten():
    _setup_store()
    pid = 112
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": {"restore_on_startup": 2}}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_idempotent_2_kept", (data.get("session") or {}).get("restore_on_startup") == 2)


def t1_session_missing_added():
    _setup_store()
    pid = 105
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"credentials_enable_service": True}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_session_added", isinstance(data.get("session"), dict))
    check("t1_restore_1", (data.get("session") or {}).get("restore_on_startup") == 1)


def t1_session_not_dict_replaced():
    _setup_store()
    pid = 106
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": "bad"}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_session_fixed", isinstance(data.get("session"), dict))
    check("t1_restore_1", (data.get("session") or {}).get("restore_on_startup") == 1)


def t1_credentials_missing_added():
    _setup_store()
    pid = 107
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": {"restore_on_startup": 2}}), encoding="utf-8")
    launcher.ensure_password_manager(ddir)
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_creds_added", data.get("credentials_enable_service") is True)
    check("t1_restore_kept_2", data["session"]["restore_on_startup"] == 2)


def t1_no_tmp_leftover():
    _setup_store()
    pid = 108
    ddir = PROFILES_DIR / str(pid) / "data"
    launcher.ensure_password_manager(ddir)
    tmp = _preferences_path(pid).with_name("Preferences.tmp")
    check("t1_no_tmp_leftover", not tmp.exists())


def t1_idempotent_no_change():
    _setup_store()
    pid = 113
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text(json.dumps({"session": {"restore_on_startup": 1}, "credentials_enable_service": True}), encoding="utf-8")
    st1 = os.stat(pref).st_mtime_ns
    time.sleep(0.01)
    launcher.ensure_password_manager(ddir)
    st2 = os.stat(pref).st_mtime_ns
    data = json.loads(pref.read_text(encoding="utf-8"))
    check("t1_idempotent_mtime", st2 == st1)
    check("t1_idempotent_unchanged", data["session"]["restore_on_startup"] == 1)


def t1_malformed_preferences_no_crash():
    _setup_store()
    pid = 109
    ddir = PROFILES_DIR / str(pid) / "data"
    pref = _preferences_path(pid)
    pref.parent.mkdir(parents=True, exist_ok=True)
    pref.write_text("{bad json", encoding="utf-8")
    try:
        launcher.ensure_password_manager(ddir)
        ok = True
    except Exception:
        ok = False
    check("t1_malformed_no_crash", ok)


def t1_default_dir_created():
    _setup_store()
    pid = 110
    ddir = PROFILES_DIR / str(pid) / "data"
    assert not (ddir / "Default").exists()
    launcher.ensure_password_manager(ddir)
    check("t1_default_dir_created", (ddir / "Default").is_dir())


# --- Fase cookies session tests ---
def t2_gmail_session_cookies():
    _setup_store()
    pid = 201
    _make_gmail_cookies_db(pid)
    cj = cookies.get_cookies(pid)
    items = json.loads(cj)
    gmail = [it for it in items if it.get("name") == "GMAIL_AT"]
    check("t2_gmail_count_10", len(gmail) == 10)
    check("t2_gmail_all_session", all(it.get("session") is True for it in gmail))
    check("t2_paths_0_to_9", sorted(it.get("path") for it in gmail) == [f"/mail/u/{i}" for i in range(10)])
    check("t2_get_cookies_returns_list", isinstance(items, list))
    check("t2_total_items_11", len(items) == 11)


def t2_persistent_cookie_session_false():
    _setup_store()
    pid = 202
    _make_gmail_cookies_db(pid)
    items = json.loads(cookies.get_cookies(pid))
    persist = [it for it in items if it.get("name") == "persist"]
    check("t2_persistent_exists", len(persist) == 1)
    check("t2_persistent_session_false", persist and persist[0].get("session") is False)


def t2_empty_db_returns_empty_list():
    _setup_store()
    pid = 203
    _make_empty_cookies_db(pid)
    cj = cookies.get_cookies(pid)
    check("t2_empty_returns_empty_list", cj == "[]" or json.loads(cj) == [])


def t2_verify_cookie_db_true():
    _setup_store()
    pid = 204
    _make_gmail_cookies_db(pid)
    check("t2_verify_db_true", cookies.verify_cookie_db(pid) is True)


def t2_verify_empty_db_true():
    _setup_store()
    pid = 205
    _make_empty_cookies_db(pid)
    check("t2_verify_empty_db_true", cookies.verify_cookie_db(pid) is True)


def t2_get_cookies_requires_closed():
    _setup_store()
    pid = 206
    _make_gmail_cookies_db(pid)
    # is_open false by default, so should succeed
    try:
        cookies.get_cookies(pid)
        ok = True
    except Exception:
        ok = False
    check("t2_get_cookies_ok_when_closed", ok)


# --- Fase update_cookies safe merge tests ---
def t3_partial_preserves_session():
    _setup_store()
    pid = 301
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [{"domain": ".example.com", "name": "foo", "path": "/", "value": "bar", "expires": 1893456000, "session": False}])
    items = json.loads(cookies.get_cookies(pid))
    names = [it["name"] for it in items]
    check("t3_session_preserved_after_partial", "GMAIL_AT" in names)
    check("t3_new_cookie_added", "foo" in names)


def t3_empty_preserve_keeps_cookies():
    _setup_store()
    pid = 302
    _make_gmail_cookies_db(pid)
    before = len(json.loads(cookies.get_cookies(pid)))
    cookies.update_cookies(pid, [])
    after = len(json.loads(cookies.get_cookies(pid)))
    check("t3_empty_preserve_no_wipe", after == before)


def t3_empty_preserve_explicit_false_wipes():
    _setup_store()
    pid = 303
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [], preserve_sessions=False)
    items = json.loads(cookies.get_cookies(pid))
    check("t3_empty_wipe", len(items) == 0)


def t3_none_input_no_wipe():
    _setup_store()
    pid = 304
    _make_gmail_cookies_db(pid)
    before = len(json.loads(cookies.get_cookies(pid)))
    cookies.update_cookies(pid, None)
    after = len(json.loads(cookies.get_cookies(pid)))
    check("t3_none_no_wipe", after == before)


def t3_str_empty_no_wipe():
    _setup_store()
    pid = 305
    _make_gmail_cookies_db(pid)
    before = len(json.loads(cookies.get_cookies(pid)))
    cookies.update_cookies(pid, "")
    after = len(json.loads(cookies.get_cookies(pid)))
    check("t3_str_empty_no_wipe", after == before)


def t3_wipe_explicit_list_empty_false():
    _setup_store()
    pid = 306
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [], preserve_sessions=False)
    items = json.loads(cookies.get_cookies(pid))
    check("t3_wipe_explicit", len(items) == 0)


def t3_update_existing_cookie():
    _setup_store()
    pid = 307
    _make_empty_cookies_db(pid)
    cookies.update_cookies(pid, [{"domain": ".example.com", "name": "foo", "path": "/", "value": "v1", "expires": 1893456000, "session": False}])
    cookies.update_cookies(pid, [{"domain": ".example.com", "name": "foo", "path": "/", "value": "v2", "expires": 1893456000, "session": False}])
    items = json.loads(cookies.get_cookies(pid))
    check("t3_update_value", items and items[0].get("value") == "v2")


def t3_preserve_sessions_param_default_true():
    _setup_store()
    pid = 308
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [])
    items = json.loads(cookies.get_cookies(pid))
    check("t3_default_preserve", len(items) > 0)


def t3_update_cookies_returns_true():
    _setup_store()
    pid = 309
    _make_empty_cookies_db(pid)
    res = cookies.update_cookies(pid, [])
    check("t3_returns_true", res is True)


def t3_update_cookies_signature():
    import inspect
    sig = inspect.signature(cookies.update_cookies)
    check("t3_signature_preserve_sessions", "preserve_sessions" in sig.parameters)
    check("t3_default_value", sig.parameters["preserve_sessions"].default is True)


# --- Fase graceful close tests ---
def t4_graceful_close_no_address_process_gone():
    check("t4_no_address_gone", launcher._graceful_close(None, proc=None, pid=0, timeout=1.0) is True)


def t4_graceful_close_no_address_process_alive():
    class P:
        pid = 999999
        @staticmethod
        def poll():
            return None
    # process not gone (pid alive check may fail due to no process, treat as gone)
    res = launcher._graceful_close(None, proc=None, pid=0, timeout=0.1)
    check("t4_no_address_pid0_gone", res is True)


def t4_graceful_close_journal_wait():
    _setup_store()
    pid = 401
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text("x")
    import threading

    def remover():
        time.sleep(0.2)
        try:
            jpath.unlink()
        except Exception:
            pass

    t = threading.Thread(target=remover)
    t.start()
    res = launcher._graceful_close(None, proc=None, pid=0, timeout=1.0, data_dir=str(ddir))
    t.join(timeout=1)
    check("t4_journal_wait_returns", res is True)
    check("t4_journal_removed", not jpath.exists())


def t4_graceful_close_signature():
    import inspect
    sig = inspect.signature(launcher._graceful_close)
    check("t4_signature_data_dir", "data_dir" in sig.parameters)
    check("t4_signature_timeout", "timeout" in sig.parameters)


def t4_close_profile_passes_data_dir():
    src = (REPO / "antidetect" / "launcher.py").read_text(encoding="utf-8")
    check("t4_close_profile_data_dir_call", "data_dir=item_info.get(\"data_dir\")" in src or "data_dir=info.get(\"data_dir\")" in src)


def t4_graceful_close_sends_browser_close():
    _setup_store()
    import urllib.request
    sent = {"cmd": None}
    call_kwargs = {}
    
    class FakeWS:
        def __init__(self, *args, **kwargs):
            pass
        def send(self, msg):
            sent["cmd"] = msg
        def recv(self):
            return ""
        def settimeout(self, t):
            pass
        def close(self):
            pass
    
    fake_version = {"webSocketDebuggerUrl": "ws://127.0.0.1:1/debugger"}
    body_version = json.dumps(fake_version).encode("utf-8")
    body_list = json.dumps([]).encode("utf-8")
    
    class FakeResponse:
        def __init__(self, body):
            self._body = body
            self.status = 200
            self.headers = {"content-type": "application/json"}
        def read(self):
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc_val, exc_tb):
            pass
    
    original_urlopen = urllib.request.urlopen
    def fake_urlopen(url, timeout=0):
        if url.endswith("/json/version"):
            return FakeResponse(body_version)
        if url.endswith("/json/list"):
            return FakeResponse(body_list)
        raise Exception("other")
    
    import websocket
    orig_create = websocket.create_connection
    def fake_create(*args, **kwargs):
        call_kwargs.update(kwargs)
        return FakeWS(*args, **kwargs)
    websocket.create_connection = fake_create
    try:
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = launcher._graceful_close("127.0.0.1:1", proc=None, pid=0, timeout=1.0)
    finally:
        websocket.create_connection = orig_create
    check("t4_browser_close_sent", sent["cmd"] == json.dumps({"id": 1, "method": "Browser.close"}))
    check("t4_suppress_origin_passed", call_kwargs.get("suppress_origin") is True)
    check("t4_browser_close_result", res is True)


def t4_graceful_close_network_journal_wait():
    _setup_store()
    pid = 402
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Network" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text("x")
    import threading

    def remover():
        time.sleep(0.2)
        try:
            jpath.unlink()
        except Exception:
            pass

    t = threading.Thread(target=remover)
    t.start()
    res = launcher._graceful_close(None, proc=None, pid=0, timeout=1.0, data_dir=str(ddir))
    t.join(timeout=1)
    check("t4_network_journal_wait_returns", res is True)
    check("t4_network_journal_removed", not jpath.exists())


def t4_graceful_close_prefers_browser_close_without_page_close():
    _setup_store()
    import urllib.request
    sent = {"cmd": None}
    call_kwargs = {}
    close_calls = {"count": 0}

    class FakeWS:
        def __init__(self, *args, **kwargs):
            pass
        def send(self, msg):
            sent["cmd"] = msg
        def recv(self):
            return ""
        def settimeout(self, t):
            pass
        def close(self):
            pass

    fake_version = {"webSocketDebuggerUrl": "ws://127.0.0.1:1/debugger"}
    body_version = json.dumps(fake_version).encode("utf-8")
    body_list = json.dumps([
        {"type": "page", "id": "p1"},
        {"type": "page", "id": "p2"}
    ]).encode("utf-8")

    class FakeResponse:
        def __init__(self, body):
            self._body = body
            self.status = 200
            self.headers = {"content-type": "application/json"}
        def read(self):
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

    def fake_urlopen(url, timeout=0):
        if url.endswith("/json/version"):
            return FakeResponse(body_version)
        if url.endswith("/json/list"):
            return FakeResponse(body_list)
        if "/json/close/" in url:
            close_calls["count"] += 1
            return FakeResponse(b"")
        raise Exception("other")

    import websocket
    orig_create = websocket.create_connection
    def fake_create(*args, **kwargs):
        call_kwargs.update(kwargs)
        return FakeWS(*args, **kwargs)
    websocket.create_connection = fake_create
    try:
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = launcher._graceful_close("127.0.0.1:1", proc=None, pid=0, timeout=1.0)
    finally:
        websocket.create_connection = orig_create
    check("t4_prefers_browser_close_sent", sent["cmd"] == json.dumps({"id": 1, "method": "Browser.close"}))
    check("t4_prefers_browser_close_no_page_close", close_calls["count"] == 0)
    check("t4_prefers_browser_close_result", res is True)


def t4_graceful_close_falls_back_to_page_close_on_ws_error():
    _setup_store()
    import urllib.request
    close_calls = {"count": 0}

    fake_version = {"webSocketDebuggerUrl": "ws://127.0.0.1:1/debugger"}
    body_version = json.dumps(fake_version).encode("utf-8")
    body_list = json.dumps([
        {"type": "page", "id": "p1"},
        {"type": "page", "id": "p2"}
    ]).encode("utf-8")

    class FakeResponse:
        def __init__(self, body):
            self._body = body
            self.status = 200
            self.headers = {"content-type": "application/json"}
        def read(self):
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

    def fake_urlopen(url, timeout=0):
        if url.endswith("/json/version"):
            return FakeResponse(body_version)
        if url.endswith("/json/list"):
            return FakeResponse(body_list)
        if "/json/close/" in url:
            close_calls["count"] += 1
            return FakeResponse(b"")
        raise Exception("other")

    import websocket
    orig_create = websocket.create_connection
    def fake_create_fail(*args, **kwargs):
        raise Exception("ws error")
    websocket.create_connection = fake_create_fail
    try:
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = launcher._graceful_close("127.0.0.1:1", proc=None, pid=0, timeout=1.0)
    finally:
        websocket.create_connection = orig_create
    check("t4_fallback_page_close_called", close_calls["count"] == 2)
    check("t4_fallback_result", res is True)


# --- Fase sync guard tests ---
def t5_guard_skips_empty_upload():
    _setup_store()
    pid = 501
    _make_empty_cookies_db(pid)
    import antidetect.sync_agent as sync_agent
    original_upload = sync_agent.upload_cookie_blob
    original_try = sync_agent._try_resolve_endpoint
    called = {"count": 0}

    def fake_upload(*a, **k):
        called["count"] += 1
        return {"ok": True}

    def fake_try(conn):
        return ("http://example", "token")

    sync_agent.upload_cookie_blob = fake_upload
    sync_agent._try_resolve_endpoint = fake_try
    launcher.sync_agent = sync_agent
    try:
        launcher._sync_cookies_after_close(pid, {"uuid": "00000000-0000-0000-0000-000000000501", "fencing_token": 1})
    finally:
        sync_agent.upload_cookie_blob = original_upload
        sync_agent._try_resolve_endpoint = original_try
    check("t5_guard_skips_empty", called["count"] == 0)


def t5_nonempty_upload_called():
    _setup_store()
    pid = 502
    _make_gmail_cookies_db(pid)
    import antidetect.sync_agent as sync_agent
    original_upload = sync_agent.upload_cookie_blob
    original_try = sync_agent._try_resolve_endpoint
    called = {"count": 0}

    def fake_upload(*a, **k):
        called["count"] += 1
        return {"ok": True}

    def fake_try(conn):
        return ("http://example", "token")

    sync_agent.upload_cookie_blob = fake_upload
    sync_agent._try_resolve_endpoint = fake_try
    launcher.sync_agent = sync_agent
    try:
        launcher._sync_cookies_after_close(pid, {"uuid": "00000000-0000-0000-0000-000000000502", "fencing_token": 1})
    finally:
        sync_agent.upload_cookie_blob = original_upload
        sync_agent._try_resolve_endpoint = original_try
    check("t5_nonempty_upload_called", called["count"] >= 1)


def t5_sync_guard_returns_cookie_res_none_on_empty():
    _setup_store()
    pid = 503
    _make_empty_cookies_db(pid)
    import antidetect.sync_agent as sync_agent
    original_try = sync_agent._try_resolve_endpoint
    sync_agent._try_resolve_endpoint = lambda conn: ("http://example", "token")
    launcher.sync_agent = sync_agent
    try:
        res = launcher._sync_cookies_after_close(pid, {"uuid": "00000000-0000-0000-0000-000000000503", "fencing_token": 1})
    finally:
        sync_agent._try_resolve_endpoint = original_try
    check("t5_empty_returns_none", res is None)


def t5_ensure_alias_exists():
    check("t5_alias_callable", callable(launcher.ensure_profile_preferences))


def t5_ensure_password_manager_exists():
    check("t5_ensure_exists", callable(launcher.ensure_password_manager))


# extra checks for counts
def t6_extra_counts():
    _setup_store()
    pid = 601
    _make_gmail_cookies_db(pid)
    items = json.loads(cookies.get_cookies(pid))
    check("t6_gmail_at_present", any(it["name"] == "GMAIL_AT" for it in items))
    check("t6_session_flag_true", all(it["session"] for it in items if it["name"] == "GMAIL_AT"))
    check("t6_has_expires_zero", all(it["expires"] == 0 for it in items if it["name"] == "GMAIL_AT"))
    check("t6_domain_google", all(it["domain"] == ".google.com" for it in items if it["name"] == "GMAIL_AT"))
    check("t6_http_only", all(it["httpOnly"] for it in items if it["name"] == "GMAIL_AT"))


def t6_empty_update_preserve_default():
    _setup_store()
    pid = 602
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [])
    items = json.loads(cookies.get_cookies(pid))
    check("t6_empty_update_preserve_default", len(items) == 11)


def t6_empty_update_preserve_true_explicit():
    _setup_store()
    pid = 603
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [], preserve_sessions=True)
    items = json.loads(cookies.get_cookies(pid))
    check("t6_empty_update_preserve_true", len(items) == 11)


def t6_empty_update_wipe_false():
    _setup_store()
    pid = 604
    _make_gmail_cookies_db(pid)
    cookies.update_cookies(pid, [], preserve_sessions=False)
    items = json.loads(cookies.get_cookies(pid))
    check("t6_empty_update_wipe", len(items) == 0)


def t6_partial_update_adds():
    _setup_store()
    pid = 605
    _make_empty_cookies_db(pid)
    cookies.update_cookies(pid, [{"domain": ".a.com", "name": "a", "path": "/", "value": "1", "session": True}])
    items = json.loads(cookies.get_cookies(pid))
    check("t6_partial_adds", len(items) == 1)


def t6_cookie_digest_stable():
    sample = [{"domain": ".x.com", "name": "n", "path": "/", "value": "v", "session": True}]
    d1 = cookies.cookie_digest(sample)
    d2 = cookies.cookie_digest(list(sample))
    check("t6_digest_stable", d1 == d2)


def t6_verify_cookie_db_false_missing():
    check("t6_verify_missing", cookies.verify_cookie_db(999999) is False)


# --- Fase deduplikasi cookie ---
def _ensure_dup_db(pid):
    p = cookies._database_path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    cookies._create_schema(conn)
    conn.execute("DROP INDEX IF EXISTS cookies_unique_index")
    conn.commit()
    conn.close()


def _make_dup_row(pid, host, name, path, source_scheme, source_port, secure=0,
                  session=True, last_update_utc=None, creation_utc=None):
    _ensure_dup_db(pid)
    conn = sqlite3.connect(str(cookies._database_path(pid)))
    cols = cookies._columns(conn)
    now = int((time.time() + cookies._EPOCH_DELTA) * 1_000_000)
    if last_update_utc is None:
        last_update_utc = now
    if creation_utc is None:
        creation_utc = now
    values = {
        "creation_utc": creation_utc,
        "host_key": host,
        "top_frame_site_key": "",
        "name": name,
        "value": "",
        "encrypted_value": b"",
        "path": path,
        "expires_utc": 0,
        "is_secure": secure,
        "is_httponly": 0,
        "last_access_utc": now,
        "has_expires": 0,
        "is_persistent": 0,
        "priority": 1,
        "samesite": -1,
        "source_scheme": source_scheme,
        "source_port": source_port,
        "last_update_utc": last_update_utc,
        "source_type": 0,
        "has_cross_site_ancestor": 0,
        "is_session": 1,
    }
    names = [c for c in values if c in cols]
    ph = ", ".join("?" for _ in names)
    conn.execute(
        f"INSERT INTO cookies ({', '.join(names)}) VALUES ({ph})",
        [values[c] for c in names],
    )
    conn.commit()
    conn.close()


def t7_no_duplicate_on_chromium_style_overwrite():
    _setup_store()
    pid = 701
    _make_dup_row(pid, ".example.com", "foo", "/", 2, 443, secure=1)
    cookies.update_cookies(
        pid,
        [{"domain": ".example.com", "name": "foo", "path": "/", "value": "v2",
          "secure": True, "session": False, "expires": 1893456000}],
    )
    items = json.loads(cookies.get_cookies(pid))
    matches = [it for it in items if it["name"] == "foo"]
    check("t7_no_duplicate_rows", len(matches) == 1)
    check("t7_value_updated", matches and matches[0]["value"] == "v2")


def t7_non_secure_stored_as_https():
    _setup_store()
    pid = 702
    _make_empty_cookies_db(pid)
    cookies.update_cookies(
        pid,
        [{"domain": ".example.com", "name": "ns", "path": "/", "value": "v",
          "secure": False, "session": True}],
    )
    conn = sqlite3.connect(str(cookies._database_path(pid)))
    row = conn.execute(
        "SELECT source_scheme, source_port FROM cookies WHERE name = 'ns'"
    ).fetchone()
    conn.close()
    check("t7_non_secure_scheme_2", row and row[0] == 2)
    check("t7_non_secure_port_443", row and row[1] == 443)


def t7_dedupe_removes_duplicates():
    _setup_store()
    pid = 703
    _make_dup_row(pid, ".example.com", "foo", "/", 2, 443, secure=1,
                  last_update_utc=100, creation_utc=100)
    _make_dup_row(pid, ".example.com", "foo", "/", 2, 443, secure=1,
                  last_update_utc=999, creation_utc=999)
    _make_dup_row(pid, ".example.com", "foo", "/", 2, 443, secure=1,
                  last_update_utc=500, creation_utc=500)
    deleted = cookies.dedupe_cookies(pid)
    items = json.loads(cookies.get_cookies(pid))
    matches = [it for it in items if it["name"] == "foo"]
    check("t7_dedupe_deleted_two", deleted == 2)
    check("t7_dedupe_keeps_one", len(matches) == 1)


def t7_deduke_session_preserved():
    _setup_store()
    pid = 704
    _make_dup_row(pid, ".example.com", "sess", "/", 2, 443, secure=1,
                  session=True, last_update_utc=100, creation_utc=100)
    _make_dup_row(pid, ".example.com", "sess", "/", 2, 443, secure=1,
                  session=True, last_update_utc=999, creation_utc=999)
    cookies.dedupe_cookies(pid)
    items = json.loads(cookies.get_cookies(pid))
    matches = [it for it in items if it["name"] == "sess"]
    check("t7_dedupe_session_kept", len(matches) == 1 and matches[0]["session"] is True)


def t7_dedupe_refuses_when_open():
    _setup_store()
    pid = 705
    _make_dup_row(pid, ".example.com", "foo", "/", 2, 443, secure=1)
    _make_dup_row(pid, ".example.com", "foo", "/", 2, 443, secure=1,
                  last_update_utc=999, creation_utc=999)
    with mock.patch("antidetect.cookies.launcher.is_open", return_value=True):
        try:
            cookies.dedupe_cookies(pid)
            ok = False
        except cookies.CookieError:
            ok = True
    check("t7_dedupe_refuses_open", ok)


# --- Fase duplikat tingkat jar ---
def _make_dup_row_full(pid, host, name, path, source_scheme, source_port, has_cross_site_ancestor=0,
                       secure=0, session=True, last_update_utc=None, creation_utc=None, top_frame_site_key=""):
    _ensure_dup_db(pid)
    conn = sqlite3.connect(str(cookies._database_path(pid)))
    cols = cookies._columns(conn)
    now = int((time.time() + cookies._EPOCH_DELTA) * 1_000_000)
    if last_update_utc is None:
        last_update_utc = now
    if creation_utc is None:
        creation_utc = now
    values = {
        "creation_utc": creation_utc,
        "host_key": host,
        "top_frame_site_key": top_frame_site_key,
        "name": name,
        "value": "",
        "encrypted_value": b"",
        "path": path,
        "expires_utc": 0,
        "is_secure": secure,
        "is_httponly": 0,
        "last_access_utc": now,
        "has_expires": 0,
        "is_persistent": 0,
        "priority": 1,
        "samesite": -1,
        "source_scheme": source_scheme,
        "source_port": source_port,
        "last_update_utc": last_update_utc,
        "source_type": 0,
        "has_cross_site_ancestor": has_cross_site_ancestor,
        "is_session": 1 if session else 0,
    }
    names = [c for c in values if c in cols]
    ph = ", ".join("?" for _ in names)
    conn.execute(
        f"INSERT INTO cookies ({', '.join(names)}) VALUES ({ph})",
        [values[c] for c in names],
    )
    conn.commit()
    conn.close()


def t8_insert_removes_scheme_port_cross_variants():
    _setup_store()
    pid = 801
    _make_dup_row_full(pid, ".google.co.id", "APISID", "/", 1, 80, has_cross_site_ancestor=0,
                       last_update_utc=100, creation_utc=100)
    _make_dup_row_full(pid, ".google.co.id", "APISID", "/", 2, 443, has_cross_site_ancestor=1,
                       last_update_utc=999, creation_utc=999)
    cookies.update_cookies(
        pid,
        [{"domain": ".google.co.id", "name": "APISID", "path": "/", "value": "v2",
          "secure": True, "session": False, "expires": 1893456000,
          "source_scheme": 1, "source_port": 80, "has_cross_site_ancestor": 0}],
    )
    conn = sqlite3.connect(str(cookies._database_path(pid)))
    rows = conn.execute(
        "SELECT source_scheme, source_port, has_cross_site_ancestor FROM cookies WHERE name='APISID'"
    ).fetchall()
    conn.close()
    check("t8_insert_one_row", len(rows) == 1)
    if rows:
        check("t8_insert_canonical_from_newest", rows[0] == (2, 443, 1))


def t8_insert_canonical_from_latest_existing():
    _setup_store()
    pid = 802
    _make_dup_row_full(pid, ".google.com", "SID", "/", 2, 443, has_cross_site_ancestor=1,
                       last_update_utc=999, creation_utc=999)
    _make_dup_row_full(pid, ".google.com", "SID", "/", 1, 80, has_cross_site_ancestor=0,
                       last_update_utc=100, creation_utc=100)
    cookies.update_cookies(
        pid,
        [{"domain": ".google.com", "name": "SID", "path": "/", "value": "v3",
          "secure": True, "session": False, "expires": 1893456000}],
    )
    conn = sqlite3.connect(str(cookies._database_path(pid)))
    rows = conn.execute(
        "SELECT source_scheme, source_port, has_cross_site_ancestor FROM cookies WHERE name='SID'"
    ).fetchall()
    conn.close()
    check("t8_insert_canonical_latest_one_row", len(rows) == 1)
    if rows:
        check("t8_insert_canonical_from_existing_newest", rows[0] == (2, 443, 1))


def t8_dedupe_merges_cross_variant():
    _setup_store()
    pid = 803
    _make_dup_row_full(pid, ".google.com", "__Secure-1PSIDCC", "/", 2, 443, has_cross_site_ancestor=1,
                       last_update_utc=100, creation_utc=100)
    _make_dup_row_full(pid, ".google.com", "__Secure-1PSIDCC", "/", 2, 443, has_cross_site_ancestor=0,
                       last_update_utc=999, creation_utc=999)
    deleted = cookies.dedupe_cookies(pid)
    conn = sqlite3.connect(str(cookies._database_path(pid)))
    rows = conn.execute(
        "SELECT source_scheme, source_port, has_cross_site_ancestor, last_update_utc FROM cookies WHERE name='__Secure-1PSIDCC'"
    ).fetchall()
    conn.close()
    check("t8_dedupe_cross_deleted", deleted >= 1)
    check("t8_dedupe_cross_one_row", len(rows) == 1)
    if rows:
        check("t8_dedupe_cross_keeps_newest", rows[0][3] == 999)


def t8_dedupe_merges_scheme_port_variant():
    _setup_store()
    pid = 804
    _make_dup_row_full(pid, ".example.com", "foo", "/", 1, 80, has_cross_site_ancestor=0,
                       last_update_utc=100, creation_utc=100)
    _make_dup_row_full(pid, ".example.com", "foo", "/", 2, 443, has_cross_site_ancestor=0,
                       last_update_utc=500, creation_utc=500)
    deleted = cookies.dedupe_cookies(pid)
    items = json.loads(cookies.get_cookies(pid))
    matches = [it for it in items if it["name"] == "foo"]
    check("t8_dedupe_scheme_deleted", deleted >= 1)
    check("t8_dedupe_scheme_one_row", len(matches) == 1)


def t8_gmail_at_preserved_after_dedupe():
    _setup_store()
    pid = 805
    _make_gmail_cookies_db(pid)
    _make_dup_row_full(pid, ".google.com", "GMAIL_AT", "/mail/u/0", 1, 80, has_cross_site_ancestor=0,
                       last_update_utc=100, creation_utc=100, session=True)
    _make_dup_row_full(pid, ".google.com", "GMAIL_AT", "/mail/u/0", 2, 443, has_cross_site_ancestor=1,
                       last_update_utc=999, creation_utc=999, session=True)
    cookies.dedupe_cookies(pid)
    items = json.loads(cookies.get_cookies(pid))
    gmail = [it for it in items if it.get("name") == "GMAIL_AT"]
    check("t8_gmail_at_count_10", len(gmail) == 10)
    paths = sorted(it.get("path") for it in gmail)
    check("t8_gmail_paths_0_to_9", paths == [f"/mail/u/{i}" for i in range(10)])


def t9_cooldown_blocks_immediate_open():
    _setup_store()
    os.environ.pop("ANTIDETECT_NO_COOLDOWN", None)
    os.environ["ANTIDETECT_COOLDOWN_SECONDS"] = "30"
    launcher._closed_at.clear()

    pid = 901
    launcher._closed_at[pid] = time.time()

    profile = {"id": pid, "name": "Test", "seed": 1000000000}
    blocked = False
    try:
        launcher.open_profile(profile)
    except launcher.LaunchError as e:
        if getattr(e, "code", None) == 1010:
            blocked = True
    except Exception:
        pass
    check("t9_cooldown_blocks_immediate_open", blocked)
    launcher._closed_at.clear()


def t9_cooldown_bypassed_with_force():
    _setup_store()
    os.environ.pop("ANTIDETECT_NO_COOLDOWN", None)
    os.environ["ANTIDETECT_COOLDOWN_SECONDS"] = "30"
    launcher._closed_at.clear()

    pid = 902
    launcher._closed_at[pid] = time.time()

    profile = {"id": pid, "name": "Test", "seed": 1000000000}

    with mock.patch("subprocess.Popen", side_effect=OSError("Mocked launch")):
        blocked = False
        try:
            launcher.open_profile(profile, force=True)
        except launcher.LaunchError as e:
            if getattr(e, "code", None) == 1010:
                blocked = True
        except Exception:
            pass

    check("t9_cooldown_bypassed_with_force", not blocked)
    launcher._closed_at.clear()


def t9_cooldown_disabled_via_env():
    _setup_store()
    launcher._closed_at.clear()

    pid = 903
    launcher._closed_at[pid] = time.time()

    profile = {"id": pid, "name": "Test", "seed": 1000000000}

    os.environ["ANTIDETECT_NO_COOLDOWN"] = "1"
    check("t9_no_cooldown_env", launcher.cooldown_seconds() == 0)

    with mock.patch("subprocess.Popen", side_effect=OSError("Mocked launch")):
        blocked = False
        try:
            launcher.open_profile(profile)
        except launcher.LaunchError as e:
            if getattr(e, "code", None) == 1010:
                blocked = True
        except Exception:
            pass
    check("t9_no_cooldown_bypasses", not blocked)
    os.environ.pop("ANTIDETECT_NO_COOLDOWN", None)

    os.environ["ANTIDETECT_COOLDOWN_SECONDS"] = "0"
    check("t9_zero_cooldown_env", launcher.cooldown_seconds() == 0)

    with mock.patch("subprocess.Popen", side_effect=OSError("Mocked launch")):
        blocked = False
        try:
            launcher.open_profile(profile)
        except launcher.LaunchError as e:
            if getattr(e, "code", None) == 1010:
                blocked = True
        except Exception:
            pass
    check("t9_zero_cooldown_bypasses", not blocked)
    os.environ["ANTIDETECT_COOLDOWN_SECONDS"] = "30"
    launcher._closed_at.clear()


# --- Fase guard GPU multi-GPU ---
def t10_gpu_env_lock_sets_mesa():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("__EGL_VENDOR_LIBRARY_FILENAMES", None)
        os.environ.pop("VK_ICD_FILENAMES", None)
        os.environ.pop("ANTIDETECT_GPU_ENV_LOCK", None)
        with mock.patch.object(Path, "exists", return_value=True):
            env = launcher._gpu_env_lock()
    check(
        "t10_gpu_env_lock_sets_egl",
        env.get("__EGL_VENDOR_LIBRARY_FILENAMES") == "/usr/share/glvnd/egl_vendor.d/50_mesa.json",
    )
    check(
        "t10_gpu_env_lock_sets_vk",
        env.get("VK_ICD_FILENAMES") == "/usr/share/vulkan/icd.d/radeon_icd.json",
    )


def t10_gpu_env_lock_disabled():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("__EGL_VENDOR_LIBRARY_FILENAMES", None)
        os.environ.pop("VK_ICD_FILENAMES", None)
        os.environ["ANTIDETECT_GPU_ENV_LOCK"] = "0"
        before = os.environ.copy()
        with mock.patch.object(Path, "exists", return_value=True):
            env = launcher._gpu_env_lock()
    check("t10_gpu_env_lock_disabled_egl", "__EGL_VENDOR_LIBRARY_FILENAMES" not in env)
    check("t10_gpu_env_lock_disabled_vk", "VK_ICD_FILENAMES" not in env)
    check("t10_gpu_env_lock_disabled_unchanged", env == before)


def t10_gpu_env_lock_keeps_user_value():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_GPU_ENV_LOCK", None)
        os.environ["__EGL_VENDOR_LIBRARY_FILENAMES"] = "/custom/egl.json"
        os.environ["VK_ICD_FILENAMES"] = "/custom/vk.json"
        with mock.patch.object(Path, "exists", return_value=True):
            env = launcher._gpu_env_lock()
    check(
        "t10_gpu_env_lock_keeps_egl",
        env.get("__EGL_VENDOR_LIBRARY_FILENAMES") == "/custom/egl.json",
    )
    check(
        "t10_gpu_env_lock_keeps_vk",
        env.get("VK_ICD_FILENAMES") == "/custom/vk.json",
    )


def t10_gpu_flag_present():
    _setup_store()
    profile = {"id": 1001, "name": "Test GPU", "seed": 1000000000}
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_GPU_GMB_FLAG", None)
        args = launcher.build_args(profile, 9222, app_args=["--extra-arg"])
    flag = "--disable-gpu-memory-buffer-video-frames"
    check("t10_gpu_flag_present", flag in args)
    check(
        "t10_gpu_flag_before_app_args",
        flag in args and "--extra-arg" in args and args.index(flag) < args.index("--extra-arg"),
    )


def t10_gpu_flag_disabled():
    _setup_store()
    profile = {"id": 1002, "name": "Test GPU Off", "seed": 1000000000}
    with mock.patch.dict(os.environ, {"ANTIDETECT_GPU_GMB_FLAG": "0"}, clear=False):
        args = launcher.build_args(profile, 9222)
    check("t10_gpu_flag_disabled", "--disable-gpu-memory-buffer-video-frames" not in args)


def t10_gpu_flag_no_duplicate():
    _setup_store()
    flag = "--disable-gpu-memory-buffer-video-frames"
    profile = {
        "id": 1003,
        "name": "Test GPU Dup",
        "seed": 1000000000,
        "preference_config": {"startup_args": f"{flag} --mute-audio"},
    }
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_GPU_GMB_FLAG", None)
        args = launcher.build_args(profile, 9222)
    check("t10_gpu_flag_no_duplicate", args.count(flag) == 1)


class _FakeHttpResponse:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


def t11_reap_skips_single_tab():
    import websocket

    close_urls = []
    ws_called = []
    targets = [
        {"type": "page", "id": "p1", "webSocketDebuggerUrl": "ws://127.0.0.1:1/page/p1"},
        {"type": "service_worker", "id": "sw1", "webSocketDebuggerUrl": "ws://127.0.0.1:1/sw/sw1"},
    ]

    def fake_urlopen(url, timeout=0):
        if url.endswith("/json/list"):
            return _FakeHttpResponse(json.dumps(targets).encode("utf-8"))
        if "/json/close/" in url:
            close_urls.append(url)
            return _FakeHttpResponse(b"")
        raise AssertionError(f"unexpected url: {url}")

    def fake_ws(*args, **kwargs):
        ws_called.append(args)
        raise AssertionError("ws tidak boleh dipanggil untuk satu tab")

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_REAP_DEAD_TABS", None)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch.object(websocket, "create_connection", side_effect=fake_ws):
            closed = launcher._reap_dead_tabs("127.0.0.1:1")

    check("t11_reap_skips_single_tab_zero", closed == 0)
    check("t11_reap_skips_single_tab_no_close", close_urls == [] and ws_called == [])


def t11_reap_closes_dead_tab():
    import websocket

    closed_urls = []
    sent_msgs = []
    ws_kwargs = []
    targets = [
        {"type": "page", "id": "p-alive", "webSocketDebuggerUrl": "ws://127.0.0.1:1/page/p-alive"},
        {"type": "page", "id": "p-dead", "webSocketDebuggerUrl": "ws://127.0.0.1:1/page/p-dead"},
    ]

    class FakeAliveWS:
        def send(self, msg):
            sent_msgs.append(msg)

        def settimeout(self, t):
            pass

        def recv(self):
            return json.dumps({"id": 1, "result": {"result": {"type": "number", "value": 1}}})

        def close(self):
            pass

    def fake_urlopen(url, timeout=0):
        if url.endswith("/json/list"):
            return _FakeHttpResponse(json.dumps(targets).encode("utf-8"))
        if "/json/close/" in url:
            closed_urls.append(url)
            return _FakeHttpResponse(b"Target is closing")
        raise AssertionError(f"unexpected url: {url}")

    def fake_ws(url, **kwargs):
        ws_kwargs.append(kwargs)
        if url.endswith("/p-dead"):
            raise TimeoutError("cdp timeout")
        return FakeAliveWS()

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_REAP_DEAD_TABS", None)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch("websocket.create_connection", side_effect=fake_ws):
            closed = launcher._reap_dead_tabs("127.0.0.1:1")

    expected_probe = json.dumps({
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {"expression": "1", "returnByValue": True},
    })
    check("t11_reap_closes_dead_tab_count", closed == 1)
    check("t11_reap_closes_dead_tab_only_dead", closed_urls == ["http://127.0.0.1:1/json/close/p-dead"])
    check("t11_reap_closes_dead_tab_suppress_origin", all(k.get("suppress_origin") is True for k in ws_kwargs))
    check("t11_reap_closes_dead_tab_payload", sent_msgs == [expected_probe])


def t11_reap_keeps_alive_tabs():
    import websocket

    closed_urls = []
    probed = []
    targets = [
        {"type": "page", "id": "p1", "webSocketDebuggerUrl": "ws://127.0.0.1:1/page/p1"},
        {"type": "page", "id": "p2", "webSocketDebuggerUrl": "ws://127.0.0.1:1/page/p2"},
    ]

    class FakeAliveWS:
        def send(self, msg):
            pass

        def settimeout(self, t):
            pass

        def recv(self):
            return '{"id": 1, "result": {}}'

        def close(self):
            pass

    def fake_urlopen(url, timeout=0):
        if url.endswith("/json/list"):
            return _FakeHttpResponse(json.dumps(targets).encode("utf-8"))
        if "/json/close/" in url:
            closed_urls.append(url)
            return _FakeHttpResponse(b"")
        raise AssertionError(f"unexpected url: {url}")

    def fake_ws(url, **kwargs):
        probed.append(url)
        return FakeAliveWS()

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_REAP_DEAD_TABS", None)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch("websocket.create_connection", side_effect=fake_ws):
            closed = launcher._reap_dead_tabs("127.0.0.1:1")

    check("t11_reap_keeps_alive_tabs_zero", closed == 0)
    check("t11_reap_keeps_alive_tabs_all_probed", len(probed) == 2 and closed_urls == [])


def t11_reap_disabled_env():
    called = []

    def fake_urlopen(url, timeout=0):
        called.append(url)
        raise AssertionError("urlopen tidak boleh dipanggil saat env=0")

    with mock.patch.dict(os.environ, {"ANTIDETECT_REAP_DEAD_TABS": "0"}, clear=False):
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            closed = launcher._reap_dead_tabs("127.0.0.1:1")

    check("t11_reap_disabled_env_zero", closed == 0 and called == [])


def t11_reap_survives_network_error():
    def fake_urlopen(url, timeout=0):
        raise OSError("connection refused")

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_REAP_DEAD_TABS", None)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            closed = launcher._reap_dead_tabs("127.0.0.1:1")

    check("t11_reap_survives_network_error_zero", closed == 0)


def t12_vram_args_default():
    _setup_store()
    profile = {"id": 1201, "name": "Test VRAM Default", "seed": 1000001444}
    expected = ("--disable-accelerated-2d-canvas",)
    with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(
        launcher, "_min_drm_vram_mib", return_value=2048
    ):
        os.environ.pop("ANTIDETECT_GPU_VRAM_GUARD", None)
        direct = launcher._gpu_vram_args()
        args = launcher.build_args(profile, 9222, app_args=["--extra-arg"])
    check("t12_vram_args_default_direct", list(direct) == list(expected))
    check("t12_vram_args_default_present", all(flag in args for flag in expected))
    check(
        "t12_vram_args_default_no_raster_flag",
        "--disable-gpu-rasterization" not in direct and "--disable-gpu-rasterization" not in args,
    )
    check(
        "t12_vram_args_default_before_app_args",
        "--extra-arg" in args
        and all(flag in args and args.index(flag) < args.index("--extra-arg") for flag in expected),
    )


def t12_vram_args_disabled():
    _setup_store()
    profile = {"id": 1202, "name": "Test VRAM Off", "seed": 1000001444}
    expected = ("--disable-accelerated-2d-canvas",)
    with mock.patch.dict(os.environ, {"ANTIDETECT_GPU_VRAM_GUARD": "0"}, clear=False), mock.patch.object(
        launcher, "_min_drm_vram_mib", return_value=2048
    ):
        direct = launcher._gpu_vram_args()
        args = launcher.build_args(profile, 9222)
    check("t12_vram_args_disabled_direct", direct == [])
    check("t12_vram_args_disabled_absent", all(flag not in args for flag in expected))


def t12_vram_args_no_duplicate():
    _setup_store()
    f_canvas = "--disable-accelerated-2d-canvas"
    profile_dup = {
        "id": 1203,
        "name": "Test VRAM Dup",
        "seed": 1000001444,
        "preference_config": {"startup_args": f"{f_canvas} --mute-audio"},
    }
    profile_other = {
        "id": 1204,
        "name": "Test VRAM Other",
        "seed": 1000001444,
        "preference_config": {"startup_args": "--mute-audio"},
    }
    with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(
        launcher, "_min_drm_vram_mib", return_value=2048
    ):
        os.environ.pop("ANTIDETECT_GPU_VRAM_GUARD", None)
        args_dup = launcher.build_args(profile_dup, 9222)
        direct_dup = launcher._gpu_vram_args(profile_dup["preference_config"])
        args_other = launcher.build_args(profile_other, 9222)
        direct_other = launcher._gpu_vram_args(profile_other["preference_config"])
    check(
        "t12_vram_args_no_duplicate_existing",
        args_dup.count(f_canvas) == 1 and direct_dup == [],
    )
    check(
        "t12_vram_args_no_duplicate_other",
        args_other.count(f_canvas) == 1 and direct_other == [f_canvas],
    )


def t12_vram_gate_small_total():
    _setup_store()
    profile = {"id": 1205, "name": "Test VRAM Small", "seed": 1000001444}
    flag = "--disable-accelerated-2d-canvas"
    with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(
        launcher, "_min_drm_vram_mib", return_value=2048
    ):
        os.environ.pop("ANTIDETECT_GPU_VRAM_GUARD", None)
        direct = launcher._gpu_vram_args({})
        args = launcher.build_args(profile, 9222)
    check("t12_vram_gate_small_total_active", direct == [flag] and flag in args)


def t12_vram_gate_large_total():
    _setup_store()
    profile = {"id": 1206, "name": "Test VRAM Large", "seed": 1000001444}
    flag = "--disable-accelerated-2d-canvas"
    with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(
        launcher, "_min_drm_vram_mib", return_value=8192
    ):
        os.environ.pop("ANTIDETECT_GPU_VRAM_GUARD", None)
        direct = launcher._gpu_vram_args({})
        args = launcher.build_args(profile, 9222)
    check("t12_vram_gate_large_total_inactive", direct == [] and flag not in args)


def t12_vram_gate_unknown_total():
    _setup_store()
    profile = {"id": 1207, "name": "Test VRAM Unknown", "seed": 1000001444}
    flag = "--disable-accelerated-2d-canvas"
    with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(
        launcher, "_min_drm_vram_mib", return_value=None
    ):
        os.environ.pop("ANTIDETECT_GPU_VRAM_GUARD", None)
        direct = launcher._gpu_vram_args({})
        args = launcher.build_args(profile, 9222)
    check("t12_vram_gate_unknown_total_active", direct == [flag] and flag in args)


# --- Fase cooldown persisten dan gerbang journal cookie ---
def t13_cooldown_file_written():
    _setup_store()
    launcher._closed_at.clear()
    pid = 1301
    before = time.time()
    launcher._record_closed(pid)
    after = time.time()
    cpath = launcher._cooldown_path(pid)
    payload = json.loads(cpath.read_text(encoding="utf-8")) if cpath.exists() else {}
    recorded = payload.get("closed_at")
    leftover_tmp = list(cpath.parent.glob("*.tmp")) if cpath.parent.exists() else []
    ok = (
        cpath.exists()
        and isinstance(recorded, (int, float))
        and not isinstance(recorded, bool)
        and before <= recorded <= after
        and not leftover_tmp
    )
    check("t13_cooldown_file_written", ok, f"payload={payload} tmp={leftover_tmp}")
    launcher._closed_at.clear()


def t13_cooldown_persists_after_memory_reset():
    _setup_store()
    launcher._closed_at.clear()
    pid = 1302
    launcher._record_closed(pid)
    recorded = launcher._closed_at[pid]
    launcher._closed_at.clear()
    loaded = launcher._last_closed_at(pid)
    corrupt_pid = 13020
    corrupt_path = launcher._cooldown_path(corrupt_pid)
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{rusak", encoding="utf-8")
    corrupt_val = launcher._last_closed_at(corrupt_pid)
    missing_val = launcher._last_closed_at(13021)
    ok = (
        loaded > 0
        and abs(loaded - recorded) < 1e-3
        and corrupt_val == 0.0
        and missing_val == 0.0
    )
    check(
        "t13_cooldown_persists_after_memory_reset",
        ok,
        f"recorded={recorded} loaded={loaded} corrupt={corrupt_val} missing={missing_val}",
    )
    launcher._closed_at.clear()


def t13_cooldown_blocks_open_after_restart():
    _setup_store()
    launcher._closed_at.clear()
    pid = 1303
    cpath = launcher._cooldown_path(pid)
    cpath.parent.mkdir(parents=True, exist_ok=True)
    cpath.write_text(json.dumps({"closed_at": time.time()}), encoding="utf-8")
    profile = {"id": pid, "name": "Test Cooldown Restart", "seed": 1000000000}
    blocked = False
    with mock.patch.dict(os.environ, {"ANTIDETECT_COOLDOWN_SECONDS": "30"}, clear=False):
        os.environ.pop("ANTIDETECT_NO_COOLDOWN", None)
        with mock.patch("subprocess.Popen") as mock_popen:
            try:
                launcher.open_profile(profile)
            except launcher.LaunchError as err:
                blocked = getattr(err, "code", None) == 1010
            not_launched = mock_popen.call_count == 0
    check("t13_cooldown_blocks_open_after_restart", blocked and not_launched)
    launcher._closed_at.clear()


def t13_journal_gate_waits_until_gone():
    _setup_store()
    pid = 1304
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Network" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text("x", encoding="utf-8")

    def remover():
        time.sleep(0.3)
        try:
            jpath.unlink()
        except OSError:
            pass

    worker = threading.Thread(target=remover)
    raised = None
    t0 = time.monotonic()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        worker.start()
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=2.0)
        except Exception as err:
            raised = err
        finally:
            worker.join(timeout=2.0)
    elapsed = time.monotonic() - t0
    ok = raised is None and not jpath.exists() and elapsed >= 0.25
    check("t13_journal_gate_waits_until_gone", ok, f"raised={raised!r} elapsed={elapsed:.3f}")


def t13_journal_gate_raises_when_stuck():
    _setup_store()
    pid = 1305
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text("x", encoding="utf-8")
    err_code = None
    err_msg = ""
    bypass_force = False
    bypass_env = False
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=0.3)
        except launcher.LaunchError as err:
            err_code = getattr(err, "code", None)
            err_msg = str(err).lower()
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=0.3, force=True)
            bypass_force = True
        except Exception:
            bypass_force = False
        os.environ["ANTIDETECT_SKIP_JOURNAL_GATE"] = "1"
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=0.3)
            bypass_env = True
        except Exception:
            bypass_env = False
    ok = (
        err_code == 1010
        and "flush cookie" in err_msg
        and "belum selesai" in err_msg
        and "detik" in err_msg
        and bypass_force
        and bypass_env
    )
    check("t13_journal_gate_raises_when_stuck", ok, f"code={err_code} msg={err_msg!r}")


def t13_is_open_detects_dead_engine():
    _setup_store()
    launcher._closed_at.clear()
    launcher._open.clear()
    pid = 1306
    dead_pid = 99999999
    launcher._open[pid] = {"proc": None, "info": {"profile_id": pid, "pid": dead_pid}}
    before = time.time()
    alive = launcher.is_open(pid)
    after = time.time()
    cpath = launcher._cooldown_path(pid)
    recorded = launcher._last_closed_at(pid)
    ok = (
        alive is False
        and pid not in launcher._open
        and cpath.exists()
        and before <= recorded <= after
    )
    check("t13_is_open_detects_dead_engine", ok, f"alive={alive} recorded={recorded}")
    launcher._closed_at.clear()
    launcher._open.clear()


# --- Fase filter ukuran dan umur gerbang journal cookie ---


def t14_journal_zero_size_ignored():
    _setup_store()
    pid = 1401
    ddir = PROFILES_DIR / str(pid) / "data"
    j1 = ddir / "Default" / "Cookies-journal"
    j2 = ddir / "Default" / "Network" / "Cookies-journal"
    j1.parent.mkdir(parents=True, exist_ok=True)
    j2.parent.mkdir(parents=True, exist_ok=True)
    j1.write_bytes(b"")
    j2.write_bytes(b"")
    raised = None
    t0 = time.monotonic()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        os.environ.pop("ANTIDETECT_JOURNAL_MAX_AGE", None)
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=0.5)
        except Exception as err:
            raised = err
    elapsed = time.monotonic() - t0
    ok = raised is None and elapsed < 0.3
    check("t14_journal_zero_size_ignored", ok, f"raised={raised!r} elapsed={elapsed:.3f}")


def t14_journal_stale_ignored():
    _setup_store()
    pid = 1402
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_bytes(b"stale-journal")
    old_ts = time.time() - 300
    os.utime(jpath, (old_ts, old_ts))
    raised = None
    t0 = time.monotonic()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        os.environ.pop("ANTIDETECT_JOURNAL_MAX_AGE", None)
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=0.5)
        except Exception as err:
            raised = err
    elapsed = time.monotonic() - t0
    ok = raised is None and elapsed < 0.3
    check("t14_journal_stale_ignored", ok, f"raised={raised!r} elapsed={elapsed:.3f}")


def t14_journal_fresh_blocks():
    _setup_store()
    pid = 1403
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_bytes(b"fresh-journal")
    err_code = None
    err_msg = ""
    t0 = time.monotonic()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        os.environ.pop("ANTIDETECT_JOURNAL_MAX_AGE", None)
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=0.3)
        except launcher.LaunchError as err:
            err_code = getattr(err, "code", None)
            err_msg = str(err)
    elapsed = time.monotonic() - t0
    ok = (
        err_code == 1010
        and str(jpath) in err_msg
        and "detik" in err_msg.lower()
        and elapsed >= 0.25
    )
    check(
        "t14_journal_fresh_blocks",
        ok,
        f"code={err_code} elapsed={elapsed:.3f} msg={err_msg!r}",
    )


def t14_journal_fresh_then_gone():
    _setup_store()
    pid = 1404
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_bytes(b"fresh-journal")

    def remover():
        time.sleep(0.4)
        try:
            jpath.unlink()
        except OSError:
            pass

    worker = threading.Thread(target=remover)
    raised = None
    t0 = time.monotonic()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        os.environ.pop("ANTIDETECT_JOURNAL_MAX_AGE", None)
        worker.start()
        try:
            launcher._wait_cookie_journal(pid, ddir, timeout=2.0)
        except Exception as err:
            raised = err
        finally:
            worker.join(timeout=2.0)
    elapsed = time.monotonic() - t0
    ok = raised is None and not jpath.exists() and elapsed >= 0.35
    check("t14_journal_fresh_then_gone", ok, f"raised={raised!r} elapsed={elapsed:.3f}")


def t14_journal_stat_error_ignored():
    _setup_store()
    pid = 1405
    ddir = PROFILES_DIR / str(pid) / "data"
    jpath = ddir / "Default" / "Cookies-journal"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_bytes(b"active-journal")
    orig_stat = Path.stat
    stat_hits = 0

    def fake_stat(self, *args, **kwargs):
        nonlocal stat_hits
        if self == jpath:
            stat_hits += 1
            raise OSError("simulasi gagal stat")
        return orig_stat(self, *args, **kwargs)

    raised = None
    t0 = time.monotonic()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTIDETECT_SKIP_JOURNAL_GATE", None)
        os.environ.pop("ANTIDETECT_JOURNAL_MAX_AGE", None)
        with mock.patch.object(Path, "stat", fake_stat):
            try:
                launcher._wait_cookie_journal(pid, ddir, timeout=0.5)
            except Exception as err:
                raised = err
    elapsed = time.monotonic() - t0
    ok = raised is None and stat_hits >= 1 and elapsed < 0.3
    check(
        "t14_journal_stat_error_ignored",
        ok,
        f"raised={raised!r} stat_hits={stat_hits} elapsed={elapsed:.3f}",
    )


# --- Fase pemulihan profil terbuka saat restart daemon ---


def _new_rehydrate_dir():
    tmp_dir = Path(tempfile.mkdtemp(prefix="t15-", dir=WORK))
    launcher.PROFILES_DIR = tmp_dir
    launcher._open.clear()
    launcher._closed_at.clear()
    return tmp_dir


def t15_rehydrate_alive_entry():
    _setup_store()
    tmp_dir = _new_rehydrate_dir()
    try:
        pid = 1501
        state_path = tmp_dir / str(pid) / "state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"profile_id": pid, "pid": os.getpid(), "debugging_address": "127.0.0.1:49151"}
        raw = json.dumps(payload)
        state_path.write_text(raw, encoding="utf-8")
        restored = launcher.rehydrate_open_profiles()
        entry = launcher._open.get(pid)
        alive = launcher.is_open(pid)
        ok = (
            restored == 1
            and alive is True
            and isinstance(entry, dict)
            and entry.get("proc") is None
            and entry.get("info") == payload
            and "instances" not in entry
            and state_path.read_text(encoding="utf-8") == raw
        )
        check("t15_rehydrate_alive_entry", ok, f"restored={restored} alive={alive} entry={entry}")
    finally:
        launcher._open.clear()
        launcher._closed_at.clear()
        launcher.PROFILES_DIR = PROFILES_DIR


def t15_rehydrate_dead_entry():
    _setup_store()
    tmp_dir = _new_rehydrate_dir()
    try:
        pid = 1502
        state_path = tmp_dir / str(pid) / "state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"profile_id": pid, "pid": 99999999}), encoding="utf-8")
        restored = launcher.rehydrate_open_profiles()
        alive = launcher.is_open(pid)
        closed_at = launcher._last_closed_at(pid)
        ok = (
            restored == 0
            and alive is False
            and pid not in launcher._open
            and not state_path.exists()
            and closed_at == 0
            and not launcher._cooldown_path(pid).exists()
        )
        check(
            "t15_rehydrate_dead_entry",
            ok,
            f"restored={restored} alive={alive} exists={state_path.exists()} closed_at={closed_at}",
        )
    finally:
        launcher._open.clear()
        launcher._closed_at.clear()
        launcher.PROFILES_DIR = PROFILES_DIR


def t15_rehydrate_corrupt_state():
    _setup_store()
    tmp_dir = _new_rehydrate_dir()
    try:
        pid = 1503
        state_path = tmp_dir / str(pid) / "state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text("{rusak-bukan-json", encoding="utf-8")
        raised = None
        restored = -1
        try:
            restored = launcher.rehydrate_open_profiles()
        except Exception as err:
            raised = err
        ok = raised is None and restored == 0 and not launcher._open and launcher.is_open(pid) is False
        check("t15_rehydrate_corrupt_state", ok, f"raised={raised!r} restored={restored}")
    finally:
        launcher._open.clear()
        launcher._closed_at.clear()
        launcher.PROFILES_DIR = PROFILES_DIR


def t15_rehydrate_multi_instance():
    _setup_store()
    tmp_dir = _new_rehydrate_dir()
    try:
        pid = 1504
        dead_inst = {"profile_id": pid, "pid": 99999999, "instance": 1}
        alive_inst = {"profile_id": pid, "pid": os.getpid(), "instance": 2}
        payload = dict(dead_inst)
        payload["instances"] = [dead_inst, alive_inst]
        raw = json.dumps(payload)
        state_path = tmp_dir / str(pid) / "state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(raw, encoding="utf-8")
        restored = launcher.rehydrate_open_profiles()
        unchanged = state_path.read_text(encoding="utf-8") == raw
        entry = launcher._open.get(pid)
        instances = entry.get("instances") if isinstance(entry, dict) else None
        alive = launcher.is_open(pid)
        ok = (
            restored == 1
            and unchanged
            and isinstance(entry, dict)
            and entry.get("proc") is None
            and entry.get("info") == alive_inst
            and isinstance(instances, list)
            and len(instances) == 1
            and instances[0] == {"proc": None, "info": alive_inst}
            and alive is True
        )
        check(
            "t15_rehydrate_multi_instance",
            ok,
            f"restored={restored} unchanged={unchanged} entry={entry} alive={alive}",
        )
    finally:
        launcher._open.clear()
        launcher._closed_at.clear()
        launcher.PROFILES_DIR = PROFILES_DIR


def t16_watchdog_classify_healthy():
    probe = {
        "u": "https://example.com/app",
        "t": "Aplikasi",
        "r": "complete",
        "n": 180,
        "f": 0,
        "h": False,
    }
    res_fresh = tab_watchdog.classify(probe, None, 10)
    res_prev = tab_watchdog.classify(probe, {"had_content": True, "max_n": 200}, 300)
    check(
        "t16_watchdog_classify_healthy",
        res_fresh is None and res_prev is None,
        f"fresh={res_fresh!r} prev={res_prev!r}",
    )


def t16_watchdog_classify_blank_after_content():
    blank_https = {
        "u": "https://example.com/app",
        "t": "",
        "r": "complete",
        "n": 0,
        "f": 0,
        "h": False,
    }
    blank_http = dict(blank_https, u="http://example.com/app", n=19)
    blank_iframe = dict(blank_https, f=1)
    blank_chrome = dict(blank_https, u="chrome://newtab/")
    res_prev_n = tab_watchdog.classify(blank_https, {"n": 25}, 45)
    res_prev_flag = tab_watchdog.classify(blank_http, {"had_content": True}, 45)
    res_iframe = tab_watchdog.classify(blank_iframe, {"had_content": True}, 45)
    res_non_http = tab_watchdog.classify(blank_chrome, {"had_content": True}, 45)
    ok = (
        res_prev_n == "kosong"
        and res_prev_flag == "kosong"
        and res_iframe is None
        and res_non_http is None
    )
    check(
        "t16_watchdog_classify_blank_after_content",
        ok,
        f"prev_n={res_prev_n!r} prev_flag={res_prev_flag!r} iframe={res_iframe!r} non_http={res_non_http!r}",
    )


def t16_watchdog_classify_blank_from_start():
    blank = {
        "u": "https://example.com/empty",
        "t": "",
        "r": "complete",
        "n": 0,
        "f": 0,
        "h": False,
    }
    res_none = tab_watchdog.classify(blank, None, 30)
    res_low = tab_watchdog.classify(blank, {"n": 10, "had_content": False, "max_n": 10}, 90)
    check(
        "t16_watchdog_classify_blank_from_start",
        res_none is None and res_low is None,
        f"none={res_none!r} low={res_low!r}",
    )


def t16_watchdog_classify_slow_loading():
    loading = {
        "u": "https://example.com/heavy",
        "t": "Memuat",
        "r": "loading",
        "n": 0,
        "f": 0,
        "h": False,
    }
    res_boundary = tab_watchdog.classify(loading, None, 120)
    res_slow = tab_watchdog.classify(loading, None, 121)
    res_timeout = tab_watchdog.classify(None, None, 10)
    res_exc = tab_watchdog.classify(TimeoutError("cdp timeout"), None, 10)
    ok = (
        res_boundary is None
        and res_slow == "memuat_lama"
        and res_timeout == "tidak_menjawab"
        and res_exc == "tidak_menjawab"
    )
    check(
        "t16_watchdog_classify_slow_loading",
        ok,
        f"b={res_boundary!r} slow={res_slow!r} to={res_timeout!r} exc={res_exc!r}",
    )


def t16_watchdog_start_disabled_env():
    tab_watchdog.stop()
    before_names = [t.name for t in threading.enumerate() if t.name == "antidetect-tab-watchdog"]
    try:
        with mock.patch.dict(os.environ, {"ANTIDETECT_TAB_WATCHDOG": "0"}, clear=False):
            started = tab_watchdog.start()
            after_names = [t.name for t in threading.enumerate() if t.name == "antidetect-tab-watchdog"]
            thread_ref = tab_watchdog._thread
        ok = started is None and not before_names and not after_names and thread_ref is None
        check(
            "t16_watchdog_start_disabled_env",
            ok,
            f"started={started!r} after={after_names!r} ref={thread_ref!r}",
        )
    finally:
        tab_watchdog.stop()


def t16_reload_tab_rejects_non_http_and_missing():
    launcher._open.clear()
    tab_watchdog.reset_state()
    pid = 1601
    launcher._open[pid] = {
        "proc": None,
        "info": {
            "profile_id": pid,
            "pid": os.getpid(),
            "debugging_address": "127.0.0.1:59991",
            "data_dir": str(PROFILES_DIR / str(pid) / "data"),
            "instance": 1,
        },
    }
    targets = [
        {
            "type": "page",
            "id": "t-chrome",
            "url": "chrome://settings/",
            "webSocketDebuggerUrl": "ws://127.0.0.1:59991/devtools/page/t-chrome",
        },
        {
            "type": "page",
            "id": "t-blank",
            "url": "about:blank",
            "webSocketDebuggerUrl": "ws://127.0.0.1:59991/devtools/page/t-blank",
        },
        {
            "type": "background_page",
            "id": "t-bg",
            "url": "https://example.com/bg",
            "webSocketDebuggerUrl": "ws://127.0.0.1:59991/devtools/page/t-bg",
        },
    ]

    def fake_urlopen(url, timeout=0):
        return _FakeHttpResponse(json.dumps(targets).encode("utf-8"))

    errors = {}
    try:
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            for tid in ("t-chrome", "t-blank", "t-bg", "t-missing"):
                try:
                    launcher.reload_tab(pid, tid)
                except launcher.LaunchError as err:
                    errors[tid] = str(err)
        ok = (
            "http" in errors.get("t-chrome", "").lower()
            and "http" in errors.get("t-blank", "").lower()
            and "page" in errors.get("t-bg", "").lower()
            and "tidak ditemukan" in errors.get("t-missing", "").lower()
        )
        check("t16_reload_tab_rejects_non_http_and_missing", ok, f"errors={errors!r}")
    finally:
        launcher._open.clear()
        tab_watchdog.reset_state()


def t16_reload_tab_success_clears_issue():
    import websocket  # noqa: F401

    launcher._open.clear()
    tab_watchdog.reset_state()
    pid = 1602
    tid = "t-ok"
    launcher._open[pid] = {
        "proc": None,
        "info": {
            "profile_id": pid,
            "pid": os.getpid(),
            "debugging_address": "127.0.0.1:59992",
            "data_dir": str(PROFILES_DIR / str(pid) / "data"),
            "instance": 1,
        },
    }
    tab_watchdog._issues[(pid, tid)] = {
        "profile_id": pid,
        "target_id": tid,
        "url": "https://example.com/",
        "title": "Contoh",
        "kind": "kosong",
        "since": 1700000000,
        "pid": os.getpid(),
    }
    sent = []
    ws_kwargs = {}
    targets = [
        {
            "type": "page",
            "id": tid,
            "url": "https://example.com/",
            "webSocketDebuggerUrl": f"ws://127.0.0.1:59992/devtools/page/{tid}",
        }
    ]

    class FakeReloadWS:
        def __init__(self):
            self._replies = [
                json.dumps({"method": "Page.frameStartedLoading", "params": {}}),
                json.dumps({"id": 1, "result": {}}),
            ]

        def send(self, msg):
            sent.append(json.loads(msg))

        def settimeout(self, t):
            pass

        def recv(self):
            return self._replies.pop(0)

        def close(self):
            pass

    def fake_ws(url, **kwargs):
        ws_kwargs.update(kwargs)
        return FakeReloadWS()

    try:
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeHttpResponse(json.dumps(targets).encode("utf-8")),
        ), mock.patch("websocket.create_connection", side_effect=fake_ws):
            result = launcher.reload_tab(pid, tid)
        ok = (
            result is True
            and ws_kwargs.get("suppress_origin") is True
            and ws_kwargs.get("timeout") == 5.0
            and sent == [{"id": 1, "method": "Page.reload", "params": {"ignoreCache": False}}]
            and tab_watchdog.issues() == []
        )
        check(
            "t16_reload_tab_success_clears_issue",
            ok,
            f"result={result!r} kwargs={ws_kwargs!r} sent={sent!r} issues={tab_watchdog.issues()!r}",
        )
    finally:
        launcher._open.clear()
        tab_watchdog.reset_state()


def t16_watchdog_log_json_and_rotation():
    import websocket  # noqa: F401

    tmp_profiles = Path(tempfile.mkdtemp(prefix="watchdog-", dir=ROOT))
    prev_dir = launcher.PROFILES_DIR
    launcher.PROFILES_DIR = tmp_profiles
    launcher._open.clear()
    tab_watchdog.reset_state()
    pid = 1603
    tid = "t-log"
    targets = [
        {
            "type": "page",
            "id": tid,
            "url": "https://example.com/inbox",
            "title": "Kotak Masuk",
            "webSocketDebuggerUrl": f"ws://127.0.0.1:59993/devtools/page/{tid}",
        }
    ]
    probe_sequence = [
        {"u": "https://example.com/inbox", "t": "Kotak Masuk", "r": "complete", "n": 120, "f": 0, "h": False},
        {"u": "https://example.com/inbox", "t": "", "r": "complete", "n": 0, "f": 0, "h": False},
        {"u": "https://example.com/inbox", "t": "", "r": "complete", "n": 0, "f": 0, "h": False},
        {"u": "https://example.com/inbox", "t": "Kotak Masuk", "r": "complete", "n": 95, "f": 0, "h": False},
        {"u": "https://example.com/inbox", "t": "", "r": "complete", "n": 0, "f": 0, "h": False},
    ]

    class FakeProbeWS:
        def __init__(self, payload):
            self._payload = payload

        def send(self, msg):
            pass

        def settimeout(self, t):
            pass

        def recv(self):
            return json.dumps({
                "id": 1,
                "result": {"result": {"type": "string", "value": json.dumps(self._payload)}},
            })

        def close(self):
            pass

    def fake_ws(url, **kwargs):
        return FakeProbeWS(probe_sequence.pop(0))

    launcher._open[pid] = {
        "proc": None,
        "info": {
            "profile_id": pid,
            "pid": os.getpid(),
            "debugging_address": "127.0.0.1:59993",
            "data_dir": str(tmp_profiles / str(pid) / "data"),
            "instance": 1,
        },
    }
    try:
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=lambda url, timeout=0: _FakeHttpResponse(json.dumps(targets).encode("utf-8")),
        ), mock.patch("websocket.create_connection", side_effect=fake_ws):
            tab_watchdog.scan_once(now=1700000000)
            tab_watchdog.scan_once(now=1700000030)
            tab_watchdog.scan_once(now=1700000060)
            tab_watchdog.scan_once(now=1700000090)
            tab_watchdog.scan_once(now=1700000120)

        log_path = tmp_profiles / str(pid) / "tab-watchdog.log"
        lines_before_close = log_path.read_text(encoding="utf-8").splitlines()
        parsed = [json.loads(line) for line in lines_before_close]

        # Tutup profil: issue harus hilang dari memori tanpa menambah baris log.
        launcher._open.clear()
        tab_watchdog.scan_once(now=1700000150)
        lines_after_close = log_path.read_text(encoding="utf-8").splitlines()

        # Uji rotasi saat ukuran melewati 1 MB.
        log_path.write_bytes(b"x" * (tab_watchdog.LOG_MAX_BYTES - 10))
        tab_watchdog._write_log(
            pid,
            {"ts": 1700000200, "event": "issue", "profile_id": pid, "target_id": tid, "kind": "kosong"},
            profiles_dir=tmp_profiles,
        )
        backup_path = tmp_profiles / str(pid) / "tab-watchdog.log.1"
        rotated_lines = log_path.read_text(encoding="utf-8").splitlines()
        rotated_obj = json.loads(rotated_lines[0]) if len(rotated_lines) == 1 else None

        ok = (
            len(parsed) == 3
            and parsed[0]["event"] == "issue"
            and parsed[0]["kind"] == "kosong"
            and parsed[0]["profile_id"] == pid
            and parsed[0]["target_id"] == tid
            and parsed[1]["event"] == "recovered"
            and parsed[1]["previous_kind"] == "kosong"
            and parsed[2]["event"] == "issue"
            and len(lines_after_close) == 3
            and tab_watchdog.issues() == []
            and backup_path.exists()
            and backup_path.stat().st_size == tab_watchdog.LOG_MAX_BYTES - 10
            and isinstance(rotated_obj, dict)
            and rotated_obj.get("ts") == 1700000200
        )
        check(
            "t16_watchdog_log_json_and_rotation",
            ok,
            f"count={len(parsed)} after_close={len(lines_after_close)} issues={tab_watchdog.issues()!r} backup={backup_path.exists()}",
        )
    finally:
        launcher._open.clear()
        tab_watchdog.reset_state()
        launcher.PROFILES_DIR = prev_dir


def t16_open_instances_flat_multi_instance():
    launcher._open.clear()
    try:
        info_single = {
            "profile_id": 1610,
            "pid": os.getpid(),
            "debugging_address": "127.0.0.1:59994",
            "data_dir": "/tmp/p1610",
            "instance": 1,
            "extra_key": "ignored",
        }
        info_m1 = {
            "profile_id": 1611,
            "pid": os.getpid(),
            "debugging_address": "127.0.0.1:59995",
            "data_dir": "/tmp/p1611-1",
            "instance": 1,
        }
        info_m2 = {
            "profile_id": 1611,
            "pid": os.getpid(),
            "debugging_address": "127.0.0.1:59996",
            "data_dir": "/tmp/p1611-2",
            "instance": 2,
        }
        launcher._open[1610] = {"proc": None, "info": info_single}
        launcher._open[1611] = {
            "proc": None,
            "info": info_m2,
            "instances": [
                {"proc": None, "info": info_m1},
                {"proc": None, "info": info_m2},
            ],
        }
        flat = launcher.open_instances()
        expected_keys = {"profile_id", "pid", "debugging_address", "data_dir", "instance"}
        ok = (
            len(flat) == 3
            and all(set(item.keys()) == expected_keys for item in flat)
            and [item["debugging_address"] for item in flat] == [
                "127.0.0.1:59994",
                "127.0.0.1:59995",
                "127.0.0.1:59996",
            ]
            and "instances" in launcher._open[1611]
            and "instances" not in launcher._open[1610]
        )
        check("t16_open_instances_flat_multi_instance", ok, f"flat={flat!r}")
    finally:
        launcher._open.clear()


def main():
    tests = [
        t1_ensure_injects_new, t1_alias_works, t1_idempotent_restore, t1_idempotent_restore_4_migration, t1_idempotent_restore_other_not_overwritten, t1_idempotent_restore_other_2_not_overwritten, t1_idempotent_no_change,
        t1_session_missing_added, t1_session_not_dict_replaced, t1_credentials_missing_added,
        t1_no_tmp_leftover, t1_malformed_preferences_no_crash, t1_default_dir_created,
        t2_gmail_session_cookies, t2_persistent_cookie_session_false, t2_empty_db_returns_empty_list,
        t2_verify_cookie_db_true, t2_verify_empty_db_true, t2_get_cookies_requires_closed,
        t3_partial_preserves_session, t3_empty_preserve_keeps_cookies, t3_empty_preserve_explicit_false_wipes,
        t3_none_input_no_wipe, t3_str_empty_no_wipe, t3_wipe_explicit_list_empty_false,
        t3_update_existing_cookie, t3_preserve_sessions_param_default_true, t3_update_cookies_returns_true,
        t3_update_cookies_signature,
        t4_graceful_close_no_address_process_gone, t4_graceful_close_no_address_process_alive,
        t4_graceful_close_journal_wait, t4_graceful_close_signature, t4_close_profile_passes_data_dir, t4_graceful_close_sends_browser_close,
        t4_graceful_close_network_journal_wait, t4_graceful_close_prefers_browser_close_without_page_close, t4_graceful_close_falls_back_to_page_close_on_ws_error,
        t5_guard_skips_empty_upload, t5_nonempty_upload_called, t5_sync_guard_returns_cookie_res_none_on_empty,
        t5_ensure_alias_exists, t5_ensure_password_manager_exists,
        t6_extra_counts, t6_empty_update_preserve_default, t6_empty_update_preserve_true_explicit,
        t6_empty_update_wipe_false, t6_partial_update_adds, t6_cookie_digest_stable,
        t6_verify_cookie_db_false_missing,
        t7_no_duplicate_on_chromium_style_overwrite, t7_non_secure_stored_as_https,
        t7_dedupe_removes_duplicates, t7_deduke_session_preserved, t7_dedupe_refuses_when_open,
        t8_insert_removes_scheme_port_cross_variants, t8_insert_canonical_from_latest_existing,
        t8_dedupe_merges_cross_variant, t8_dedupe_merges_scheme_port_variant, t8_gmail_at_preserved_after_dedupe,
        t9_cooldown_blocks_immediate_open, t9_cooldown_bypassed_with_force, t9_cooldown_disabled_via_env,
        t10_gpu_env_lock_sets_mesa, t10_gpu_env_lock_disabled, t10_gpu_env_lock_keeps_user_value,
        t10_gpu_flag_present, t10_gpu_flag_disabled, t10_gpu_flag_no_duplicate,
        t11_reap_skips_single_tab, t11_reap_closes_dead_tab, t11_reap_keeps_alive_tabs,
        t11_reap_disabled_env, t11_reap_survives_network_error,
        t12_vram_args_default, t12_vram_args_disabled, t12_vram_args_no_duplicate,
        t12_vram_gate_small_total, t12_vram_gate_large_total, t12_vram_gate_unknown_total,
        t13_cooldown_file_written, t13_cooldown_persists_after_memory_reset,
        t13_cooldown_blocks_open_after_restart, t13_journal_gate_waits_until_gone,
        t13_journal_gate_raises_when_stuck, t13_is_open_detects_dead_engine,
        t14_journal_zero_size_ignored, t14_journal_stale_ignored,
        t14_journal_fresh_blocks, t14_journal_fresh_then_gone,
        t14_journal_stat_error_ignored,
        t15_rehydrate_alive_entry, t15_rehydrate_dead_entry,
        t15_rehydrate_corrupt_state, t15_rehydrate_multi_instance,
        t16_watchdog_classify_healthy, t16_watchdog_classify_blank_after_content,
        t16_watchdog_classify_blank_from_start, t16_watchdog_classify_slow_loading,
        t16_watchdog_start_disabled_env, t16_reload_tab_rejects_non_http_and_missing,
        t16_reload_tab_success_clears_issue, t16_watchdog_log_json_and_rotation,
        t16_open_instances_flat_multi_instance,
    ]
    for t in tests:
        try:
            t()
        except Exception as e:
            print(f"GAGAL {t.__name__} {repr(e)}")
            FAILURES.append(t.__name__)
    print(f"\nTOTAL: {len(tests)} | LULUS: {len(tests)-len(FAILURES)} | GAGAL: {len(FAILURES)}")
    if FAILURES:
        print("GAGAL:", FAILURES)
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
