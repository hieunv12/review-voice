"""Quản lý nhiều API key ElevenLabs + tự chuyển key khi hết ký tự.

  • Mỗi key: tên, key, giọng riêng (để trống = giọng mặc định), bật/tắt, thứ tự ưu tiên.
  • Kiểm tra quota qua /v1/user/subscription (key cần quyền "User → Read"; thiếu quyền vẫn đọc được,
    chỉ là không biết còn bao nhiêu ký tự cho tới khi hết).
  • tts(): dùng key ưu tiên còn đủ ký tự; gặp quota_exceeded / key hỏng / bị chặn → ghi sự kiện,
    chuyển sang key kế tiếp. Còn dưới LOW ký tự → cảnh báo "sắp hết".
  • Luồng nền kiểm tra lại tất cả key mỗi CHECK_EVERY giây.

Lưu: work/eleven/keys.json (chứa key thật — work/ không đưa lên git), work/eleven/events.json
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIR = ROOT / "work" / "eleven"
KEYS = DIR / "keys.json"
EVENTS = DIR / "events.json"
API = "https://api.elevenlabs.io"
DEFAULT_VOICE = "pNInz6obpgDQGcFmaJgB"          # Adam (premade — tài khoản nào cũng có)
MODEL = "eleven_v3"
SETTINGS = {"stability": 0.5, "similarity_boost": 0.75}
LOW = 1000                                       # còn dưới → "sắp hết"
CHECK_EVERY = 30 * 60
_lock = threading.Lock()


class ElevenError(Exception):
    pass


# ───────────────────────── lưu trữ ─────────────────────────

def _read(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(p: Path, data) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _keys() -> list[dict]:
    ks = _read(KEYS, None)
    if ks is None:                               # lần đầu: lấy key cũ trong .env (el_gen.py) làm key #1
        ks, env = [], ROOT / ".env"
        k = os.environ.get("ELEVENLABS_API_KEY", "")
        if not k and env.exists():
            for line in env.read_text(encoding="utf-8").splitlines():
                if line.startswith("ELEVENLABS_API_KEY="):
                    k = line.split("=", 1)[1].strip()
        if k:
            ks.append(_new(k, "Key từ .env"))
        _write(KEYS, ks)
    return ks


def _new(key: str, label: str, voice_id: str = "") -> dict:
    return {"id": uuid.uuid4().hex[:8], "label": label or "Key", "key": key.strip(), "voice_id": voice_id.strip(),
            "enabled": True, "status": "unknown", "tier": "", "used": None, "limit": None, "reset_unix": None,
            "note": "", "checked_at": None, "last_used_at": None, "added_at": _now()}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _event(level: str, msg: str, kid: str | None = None) -> None:
    ev = _read(EVENTS, [])
    ev.insert(0, {"t": _now(), "level": level, "msg": msg, "key": kid})
    _write(EVENTS, ev[:300])


def _mask(k: str) -> str:
    return f"{k[:5]}…{k[-4:]}" if len(k) > 12 else "…"


def remaining(k: dict) -> int | None:
    return None if k.get("limit") is None or k.get("used") is None else max(k["limit"] - k["used"], 0)


def public(k: dict) -> dict:
    return {**{x: y for x, y in k.items() if x != "key"}, "key": _mask(k["key"]), "remaining": remaining(k)}


def _status_from_quota(k: dict) -> str:
    rem = remaining(k)
    if rem is None:
        return k.get("status") if k.get("status") in ("ok", "unknown") else "unknown"
    return "exhausted" if rem <= 0 else "low" if rem < LOW else "ok"


# ───────────────────────── gọi API ─────────────────────────

def _call(method: str, path: str, key: str, body: dict | None = None, timeout: int = 60):
    req = urllib.request.Request(API + path, method=method, headers={"xi-api-key": key, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ElevenError(f"Không kết nối được ElevenLabs: {getattr(e, 'reason', e)}") from None


def _detail(raw: bytes) -> tuple[str, str]:
    """→ (mã lỗi, thông điệp) từ body lỗi của ElevenLabs."""
    try:
        d = json.loads(raw).get("detail")
    except (ValueError, AttributeError):
        return "", raw[:200].decode("utf-8", "replace")
    if isinstance(d, dict):
        return d.get("status") or d.get("code") or "", d.get("message") or ""
    return "", str(d or "")[:200]


def _apply_check(k: dict) -> None:
    """Hỏi quota 1 key, cập nhật tại chỗ (không lưu)."""
    code, _, raw = _call("GET", "/v1/user/subscription", k["key"], timeout=20)
    k["checked_at"] = _now()
    if code == 200:
        j = json.loads(raw)
        k.update(tier=j.get("tier", ""), used=j.get("character_count"), limit=j.get("character_limit"),
                 reset_unix=j.get("next_character_count_reset_unix"), note="")
        k["status"] = _status_from_quota(k)
        return
    st, msg = _detail(raw)
    if st == "invalid_api_key" or code == 401 and "invalid" in msg.lower():
        k.update(status="invalid", note="Key sai hoặc đã bị xoá")
    elif st == "missing_permissions":
        k.update(status="unknown", note="Key không có quyền xem quota (User → Read) — vẫn đọc được giọng")
    else:
        k.update(status="error", note=f"{code} {st} {msg}".strip()[:200])


def check(kid: str) -> dict:
    with _lock:
        ks = _keys()
        k = _find(ks, kid)
    before = k["status"]
    _apply_check(k)
    with _lock:
        ks = _keys()
        for i, x in enumerate(ks):
            if x["id"] == kid:
                ks[i] = {**x, **{f: k[f] for f in ("status", "tier", "used", "limit", "reset_unix", "note", "checked_at")}}
        _write(KEYS, ks)
    _alert_change(k, before)
    return public(k)


def check_all() -> list[dict]:
    return [check(k["id"]) for k in list_keys(raw=True)]


def _alert_change(k: dict, before: str) -> None:
    if k["status"] == before:
        return
    if k["status"] == "exhausted":
        _event("error", f"“{k['label']}” đã HẾT ký tự{_reset_txt(k)}.", k["id"])
    elif k["status"] == "low":
        _event("warn", f"“{k['label']}” sắp hết: còn {remaining(k):,} ký tự.", k["id"])
    elif k["status"] == "invalid":
        _event("error", f"“{k['label']}”: {k['note']}.", k["id"])
    elif k["status"] == "ok" and before in ("exhausted", "low"):
        _event("info", f"“{k['label']}” đã có lại ký tự ({remaining(k):,}).", k["id"])


def _reset_txt(k: dict) -> str:
    return f" — làm mới ngày {time.strftime('%d/%m', time.localtime(k['reset_unix']))}" if k.get("reset_unix") else ""


# ───────────────────────── quản lý key ─────────────────────────

def _find(ks: list[dict], kid: str) -> dict:
    for k in ks:
        if k["id"] == kid:
            return k
    raise ElevenError("Không tìm thấy key.")


def list_keys(raw: bool = False) -> list[dict]:
    with _lock:
        ks = _keys()
    return ks if raw else [public(k) for k in ks]


def add(key: str, label: str = "", voice_id: str = "") -> dict:
    key = key.strip()
    if len(key) < 20:
        raise ElevenError("Key không hợp lệ (quá ngắn).")
    with _lock:
        ks = _keys()
        if any(k["key"] == key for k in ks):
            raise ElevenError("Key này đã có trong danh sách.")
    k = _new(key, label.strip() or f"Key {len(ks) + 1}", voice_id)
    _apply_check(k)
    if k["status"] == "invalid":
        raise ElevenError("ElevenLabs báo key sai — kiểm tra lại (copy đủ, chưa bị xoá).")
    with _lock:
        ks = _keys()
        ks.append(k)
        _write(KEYS, ks)
    _event("info", f"Đã thêm “{k['label']}”" + (f" — còn {remaining(k):,} ký tự" if remaining(k) is not None else ""), k["id"])
    return public(k)


def update(kid: str, label: str | None = None, voice_id: str | None = None, enabled: bool | None = None) -> dict:
    with _lock:
        ks = _keys()
        k = _find(ks, kid)
        if label is not None and label.strip():
            k["label"] = label.strip()[:60]
        if voice_id is not None:
            k["voice_id"] = voice_id.strip()[:40]
        if enabled is not None:
            k["enabled"] = bool(enabled)
        _write(KEYS, ks)
    return public(k)


def remove(kid: str) -> None:
    with _lock:
        ks = _keys()
        k = _find(ks, kid)
        _write(KEYS, [x for x in ks if x["id"] != kid])
    _event("info", f"Đã xoá “{k['label']}”.")


def reorder(ids: list[str]) -> None:
    with _lock:
        ks = _keys()
        pos = {kid: i for i, kid in enumerate(ids)}
        ks.sort(key=lambda k: pos.get(k["id"], len(ids)))
        _write(KEYS, ks)


def voices(kid: str) -> list[dict]:
    with _lock:
        k = _find(_keys(), kid)
    code, _, raw = _call("GET", "/v1/voices", k["key"], timeout=30)
    if code != 200:
        raise ElevenError(f"Không lấy được danh sách giọng: {code} {_detail(raw)[1]}")
    return [{"id": v["voice_id"], "name": v.get("name", ""), "category": v.get("category", "")}
            for v in json.loads(raw).get("voices", [])]


def events(limit: int = 100) -> list[dict]:
    return _read(EVENTS, [])[:limit]


def summary() -> dict:
    ks = [k for k in list_keys(raw=True)]
    on = [k for k in ks if k["enabled"]]
    rems = [remaining(k) for k in on if remaining(k) is not None and k["status"] not in ("invalid", "blocked")]
    seen = _read(DIR / "seen.json", {}).get("t", "")
    ev = events(300)
    return {
        "total": len(ks), "enabled": len(on),
        "ok": sum(k["status"] == "ok" for k in on), "low": sum(k["status"] == "low" for k in on),
        "bad": sum(k["status"] in ("exhausted", "invalid", "blocked", "error") for k in on),
        "remaining": sum(rems), "active": next((public(k) for k in _candidates(ks, 1)), None),
        "unread": sum(1 for e in ev if e["t"] > seen and e["level"] in ("warn", "error")),
    }


def mark_seen() -> None:
    _write(DIR / "seen.json", {"t": _now()})


# ───────────────────────── đọc giọng (tự chuyển key) ─────────────────────────

def _candidates(ks: list[dict], need: int) -> list[dict]:
    now = time.time()
    out = []
    for k in ks:
        if not k["enabled"] or k["status"] in ("invalid", "blocked"):
            continue
        if k["status"] == "exhausted" and not (k.get("reset_unix") and now >= k["reset_unix"]):
            continue                              # hết mà chưa tới ngày làm mới
        rem = remaining(k)
        if rem is not None and rem < need and not (k.get("reset_unix") and now >= k["reset_unix"]):
            continue
        out.append(k)
    return out


def _patch(kid: str, **kw) -> dict:
    with _lock:
        ks = _keys()
        k = _find(ks, kid)
        k.update(kw)
        _write(KEYS, ks)
        return dict(k)


def tts(text: str, voice_id: str | None = None, model: str = MODEL, settings: dict | None = None,
        output_format: str = "mp3_44100_128") -> tuple[bytes, dict]:
    """Đọc text → (mp3, {key, label, cost, switched}). Hết ký tự / key hỏng → tự sang key kế tiếp."""
    text = text.strip()
    if not text:
        raise ElevenError("Không có chữ để đọc.")
    ks = list_keys(raw=True)
    if not ks:
        raise ElevenError("Chưa có API key ElevenLabs nào — thêm ở tab ElevenLabs.")
    tried = []
    for k in _candidates(ks, len(text)):
        vid = voice_id or k.get("voice_id") or DEFAULT_VOICE
        code, headers, raw = _call("POST", f"/v1/text-to-speech/{vid}?output_format={output_format}", k["key"],
                                   {"text": text, "model_id": model, "voice_settings": settings or SETTINGS}, timeout=180)
        if code == 200:
            cost = int(headers.get("character-cost") or headers.get("Character-Cost") or len(text))
            used = (k["used"] or 0) + cost if k.get("used") is not None else None
            before = k["status"]
            k = _patch(k["id"], used=used, last_used_at=_now())
            k["status"] = _status_from_quota(k)
            _patch(k["id"], status=k["status"])
            _alert_change(k, before)
            if tried:
                _event("warn", f"Đã tự chuyển sang “{k['label']}” (bỏ qua: {', '.join(tried)}).", k["id"])
            return raw, {"key": k["id"], "label": k["label"], "cost": cost, "switched": bool(tried),
                         "remaining": remaining(k)}
        st, msg = _detail(raw)
        tried.append(k["label"])
        if st == "quota_exceeded":
            before = k["status"]
            k = _patch(k["id"], status="exhausted", used=k.get("limit") or k.get("used"), note=msg[:200])
            _alert_change({**k, "status": "exhausted"}, before)
        elif st in ("invalid_api_key",) or (code == 401 and "invalid" in (st + msg).lower()):
            before = k["status"]
            k = _patch(k["id"], status="invalid", note="Key sai hoặc đã bị xoá")
            _alert_change(k, before)
        elif st in ("detected_unusual_activity", "account_suspended"):
            _patch(k["id"], status="blocked", note=msg[:200])
            _event("error", f"“{k['label']}” bị ElevenLabs chặn: {msg[:150]}", k["id"])
        elif code == 429 or st in ("too_many_concurrent_requests", "system_busy"):
            _event("warn", f"“{k['label']}” đang bận (429) — thử key khác.", k["id"])
        elif st == "voice_not_found" or code == 404:
            _event("warn", f"“{k['label']}” không có giọng {vid} (giọng clone chỉ nằm trong tài khoản đã tạo).", k["id"])
        else:
            raise ElevenError(f"ElevenLabs lỗi {code}: {st} {msg}".strip())
    left = [k for k in ks if k["enabled"] and k.get("reset_unix")]
    when = min((k["reset_unix"] for k in left), default=None)
    raise ElevenError("Tất cả key đều hết ký tự hoặc lỗi"
                      + (f" — key sớm nhất làm mới ngày {time.strftime('%d/%m', time.localtime(when))}" if when else "")
                      + ". Thêm key mới ở tab ElevenLabs.")


def start_monitor() -> None:
    """Kiểm tra định kỳ tất cả key (luồng nền)."""
    def loop():
        while True:
            try:
                if list_keys(raw=True):
                    check_all()
            except Exception:  # noqa: BLE001  mất mạng tạm thời → lần sau thử lại
                pass
            time.sleep(CHECK_EVERY)
    threading.Thread(target=loop, daemon=True, name="eleven-monitor").start()
