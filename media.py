"""Kho media dùng chung — mọi thiết bị (điện thoại, laptop) tải lên máy chủ, lưu 1 nơi, dùng lại khi dựng video.

Tải nhanh:
  • File chia khúc CHUNK (4 MB); trình duyệt gửi vài khúc song song, máy chủ ghi thẳng vào đúng vị trí
    trong file (không phải ghép lại sau).
  • Rớt mạng / đóng tab → chọn lại file là tải tiếp từ khúc còn thiếu.
  • File đã có (cùng cỡ + cùng mã nhanh lấy mẫu đầu/giữa/cuối) → xong ngay, không tải lại.
  • Ảnh nhỏ tạo ở luồng nền sau khi tải xong; dựng video dùng hardlink, không chép file.

  • Video có thêm bản xem trước nhẹ (≤ 960px, H.264, faststart) → bấm xem trên điện thoại phát ngay.

Dữ liệu: <thư mục kho>/{media.db, files/<id>.<ext>, parts/<id>.part, thumbs/<id>.jpg, previews/<id>.mp4}
Thư mục kho mặc định work/media, đổi được trong giao diện (lưu ở config.json) — chuyển máy thì trỏ sang ổ mới.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.json"             # cài đặt riêng từng máy (không đưa lên git)
DEFAULT_DIR = ROOT / "work" / "media"
CHUNK = 4 << 20                 # khúc nhỏ + nhiều luồng: Wi-Fi điện thoại nhanh hơn, tiến độ mượt hơn
STALE_PART_DAYS = 3
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
KINDS = {
    "video": {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"},
    "image": {".jpg", ".jpeg", ".png", ".webp", ".heic"},
    "audio": {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"},
}
EXT_KIND = {e: k for k, exts in KINDS.items() for e in exts}
COLS = "id,name,ext,kind,size,qhash,folder,device,created_at,status,w,h,dur,thumb,chunk"
SUBDIRS = ("files", "parts", "thumbs", "previews")
DB_FILES = ("media.db", "media.db-wal", "media.db-shm")
SCHEMA = """
CREATE TABLE IF NOT EXISTS media(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, ext TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL,
  qhash TEXT NOT NULL, folder TEXT NOT NULL DEFAULT '', device TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, status TEXT NOT NULL, w INTEGER, h INTEGER, dur REAL, thumb INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS media_dup ON media(size, qhash);
CREATE INDEX IF NOT EXISTS media_folder ON media(folder, created_at);
CREATE TABLE IF NOT EXISTS chunks(id TEXT NOT NULL, idx INTEGER NOT NULL, PRIMARY KEY(id, idx));
CREATE TABLE IF NOT EXISTS folders(name TEXT PRIMARY KEY, created_at TEXT NOT NULL);
"""


class MediaError(Exception):
    pass


def _cfg() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cfg(**kw) -> None:
    c = {**_cfg(), **kw}
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(CONFIG)


DIR = FILES = PARTS = THUMBS = PREVIEWS = DB_PATH = None
_db: sqlite3.Connection | None = None
_lock = threading.Lock()
_busy: str | None = None                  # đang chuyển kho → tạm khoá đọc/ghi
_thumbs = ThreadPoolExecutor(max_workers=2, thread_name_prefix="thumb")


def _open(d: Path) -> None:
    """Mở (tạo nếu chưa có) kho ở thư mục d."""
    global DIR, FILES, PARTS, THUMBS, PREVIEWS, DB_PATH, _db
    d = Path(d).expanduser().resolve()
    for sub in SUBDIRS:
        (d / sub).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(d / "media.db", check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    if "chunk" not in {r[1] for r in db.execute("PRAGMA table_info(media)")}:   # lượt tải dở cũ dùng khúc 8 MB
        db.execute("ALTER TABLE media ADD COLUMN chunk INTEGER NOT NULL DEFAULT 8388608")
    DIR, DB_PATH, _db = d, d / "media.db", db
    FILES, PARTS, THUMBS, PREVIEWS = (d / sub for sub in SUBDIRS)


_open(Path(_cfg().get("media_dir") or DEFAULT_DIR))


def _q(sql: str, args=()) -> list[dict]:
    with _lock:
        if _busy:
            raise MediaError(_busy)
        return [dict(r) for r in _db.execute(sql, args).fetchall()]


def _x(sql: str, args=()) -> int:
    with _lock:
        if _busy:
            raise MediaError(_busy)
        return _db.execute(sql, args).rowcount


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _n_chunks(size: int, chunk: int) -> int:
    return max(1, -(-size // chunk))


def get(mid: str) -> dict:
    r = _q(f"SELECT {COLS} FROM media WHERE id=?", (mid,))
    if not r:
        raise MediaError("Không có file này trong kho.")
    return r[0]


def path(mid: str) -> Path:
    m = get(mid)
    if m["status"] != "ready":
        raise MediaError(f"{m['name']}: chưa tải lên xong.")
    return FILES / f"{m['id']}{m['ext']}"


def thumb_path(mid: str) -> Path:
    return THUMBS / f"{mid}.jpg"


def preview_path(mid: str) -> Path:
    return PREVIEWS / f"{mid}.mp4"


# ───────────────────────── tải lên ─────────────────────────

def init_upload(name: str, size: int, qhash: str, folder: str = "", device: str = "") -> dict:
    """→ {id, dup: True} nếu đã có; hoặc {id, chunk, have: [khúc đã nhận]} để tải (tiếp)."""
    ext = Path(name).suffix.lower()
    if ext not in EXT_KIND:
        raise MediaError(f"{name}: chưa hỗ trợ loại file này.")
    if size <= 0:
        raise MediaError(f"{name}: file rỗng.")
    if shutil.disk_usage(DIR).free < size + (1 << 30):
        raise MediaError("Ổ đĩa máy chủ sắp đầy (cần chừa ≥ 1 GB).")
    qhash = qhash[:64]
    same = _q(f"SELECT {COLS} FROM media WHERE size=? AND qhash=? ORDER BY status='ready' DESC", (size, qhash))
    for m in same:
        if m["status"] == "ready" and (FILES / f"{m['id']}{m['ext']}").exists():
            return {"id": m["id"], "dup": True, "item": m}
        if m["status"] == "uploading" and (PARTS / f"{m['id']}.part").exists():
            have = [r["idx"] for r in _q("SELECT idx FROM chunks WHERE id=?", (m["id"],))]
            return {"id": m["id"], "chunk": m["chunk"], "have": have}
    folder = create_folder(folder) if folder.strip() else ""
    mid = uuid.uuid4().hex[:12]
    with open(PARTS / f"{mid}.part", "wb") as f:
        f.truncate(size)                         # cấp sẵn dung lượng → các khúc ghi song song vào đúng chỗ
    _x("INSERT INTO media(id,name,ext,kind,size,qhash,folder,device,created_at,status,chunk) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
       (mid, Path(name).name[:200], ext, EXT_KIND[ext], size, qhash, folder, device[:60], _now(),
        "uploading", CHUNK))
    return {"id": mid, "chunk": CHUNK, "have": []}


def write_chunk(mid: str, idx: int, data: bytes) -> None:
    m = get(mid)
    if m["status"] != "uploading":
        return                                   # đã xong (gửi lặp) → bỏ qua
    off = idx * m["chunk"]
    want = min(m["chunk"], m["size"] - off)
    if idx < 0 or want <= 0:
        raise MediaError(f"Khúc {idx} nằm ngoài file.")
    if len(data) != want:
        raise MediaError(f"Khúc {idx} thiếu dữ liệu ({len(data)}/{want} byte) — gửi lại.")
    with open(PARTS / f"{mid}.part", "r+b") as f:
        f.seek(off)
        f.write(data)
    _x("INSERT OR IGNORE INTO chunks(id, idx) VALUES(?, ?)", (mid, idx))


def finish(mid: str) -> dict:
    m = get(mid)
    if m["status"] == "ready":
        return m
    have = {r["idx"] for r in _q("SELECT idx FROM chunks WHERE id=?", (mid,))}
    missing = [i for i in range(_n_chunks(m["size"], m["chunk"])) if i not in have]
    if missing:
        raise MediaError(f"Còn thiếu {len(missing)} khúc: {missing[:10]}")
    part, dst = PARTS / f"{mid}.part", FILES / f"{mid}{m['ext']}"
    os.replace(part, dst)
    meta = probe(dst, m["kind"])
    _x("UPDATE media SET status='ready', w=?, h=?, dur=? WHERE id=?", (meta["w"], meta["h"], meta["dur"], mid))
    _x("DELETE FROM chunks WHERE id=?", (mid,))
    _thumbs.submit(make_thumb, mid)
    return get(mid)


def probe(p: Path, kind: str) -> dict:
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0" if kind != "audio" else "a:0",
                        "-show_entries", "stream=width,height:stream_side_data=rotation:format=duration",
                        "-of", "json", str(p)], capture_output=True, text=True, encoding="utf-8")
    try:
        j = json.loads(r.stdout or "{}")
    except ValueError:
        j = {}
    st = (j.get("streams") or [{}])[0]
    w, h = st.get("width"), st.get("height")
    if any(abs(int(sd.get("rotation", 0))) in (90, 270) for sd in st.get("side_data_list", [])):
        w, h = h, w
    dur = j.get("format", {}).get("duration")
    if kind == "video" and (not w or not dur):
        raise MediaError(f"{p.name}: không đọc được video (file hỏng hoặc tải lên chưa đủ).")
    return {"w": w, "h": h, "dur": round(float(dur), 2) if dur and kind != "image" else None}


def make_thumb(mid: str) -> None:
    try:
        m = get(mid)
        if m["kind"] == "audio":
            return
        src = FILES / f"{mid}{m['ext']}"
        args = [FFMPEG, "-y", "-v", "error"]
        if m["kind"] == "video":
            args += ["-ss", f"{min(0.5, (m['dur'] or 1) / 2):.2f}"]
        args += ["-i", str(src), "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(thumb_path(mid))]
        subprocess.run(args, capture_output=True, timeout=60)
        if thumb_path(mid).exists():
            _x("UPDATE media SET thumb=1 WHERE id=?", (mid,))
    except Exception:  # noqa: BLE001  ảnh nhỏ hỏng không được làm hỏng file gốc
        pass
    _thumbs.submit(make_preview, mid)                 # ảnh nhỏ trước (nhanh), bản xem trước sau


def make_preview(mid: str) -> None:
    """Bản xem trước nhẹ cho video: cạnh dài ≤ 960px, ~1.5 Mbps, moov ở đầu file → phát ngay qua Wi-Fi."""
    try:
        m = get(mid)
        out = preview_path(mid)
        if m["kind"] != "video" or out.exists():
            return
        tmp = out.with_suffix(".tmp.mp4")
        subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(FILES / f"{mid}{m['ext']}"),
                        "-vf", "scale='if(gt(iw,ih),min(960,iw),-2)':'if(gt(iw,ih),-2,min(960,ih))'",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-maxrate", "2M", "-bufsize", "4M",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, timeout=900)
        if tmp.exists() and tmp.stat().st_size:
            os.replace(tmp, out)
        else:
            tmp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


# ───────────────────────── quản lý ─────────────────────────

def items(folder: str | None = None, q: str = "", kind: str = "", limit: int = 500) -> list[dict]:
    sql, args = f"SELECT {COLS} FROM media WHERE status='ready'", []
    if folder is not None:
        sql += " AND folder=?"
        args.append(folder)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if q:
        sql += " AND (name LIKE ? OR folder LIKE ? OR device LIKE ?)"
        args += [f"%{q}%"] * 3
    return _q(sql + " ORDER BY created_at DESC LIMIT ?", (*args, limit))


def folders() -> list[dict]:
    """Thư mục đã tạo (kể cả rỗng) + thư mục đang có file. "" = Chưa phân loại."""
    return _q("""SELECT f.folder, COALESCE(n, 0) n, COALESCE(size, 0) size FROM
                   (SELECT name folder FROM folders UNION SELECT folder FROM media WHERE status='ready') f
                 LEFT JOIN (SELECT folder, COUNT(*) n, SUM(size) size FROM media WHERE status='ready' GROUP BY folder) m
                   ON m.folder = f.folder
                 ORDER BY f.folder = '' DESC, f.folder COLLATE NOCASE""")


def _folder_name(name: str) -> str:
    name = " ".join(name.replace("/", " ").replace("\\", " ").split())[:80]
    if not name:
        raise MediaError("Tên thư mục trống.")
    return name


def create_folder(name: str) -> str:
    name = _folder_name(name)
    _x("INSERT OR IGNORE INTO folders(name, created_at) VALUES(?, ?)", (name, _now()))
    return name


def rename_folder(old: str, new: str) -> str:
    new = _folder_name(new)
    if new == old:
        return new
    if any(f["folder"] == new for f in folders()):
        raise MediaError(f"Đã có thư mục “{new}”.")
    _x("INSERT OR IGNORE INTO folders(name, created_at) VALUES(?, ?)", (new, _now()))
    _x("UPDATE media SET folder=? WHERE folder=?", (new, old))
    _x("DELETE FROM folders WHERE name=?", (old,))
    return new


def delete_folder(name: str) -> int:
    """Xoá thư mục; file bên trong chuyển về Chưa phân loại (không xoá file). → số file đã chuyển."""
    n = _x("UPDATE media SET folder='' WHERE folder=?", (name,))
    _x("DELETE FROM folders WHERE name=?", (name,))
    return n


def stats() -> dict:
    r = _q("SELECT COUNT(*) n, COALESCE(SUM(size), 0) size FROM media WHERE status='ready'")[0]
    du = shutil.disk_usage(DIR)
    return {**r, "free": du.free, "disk": du.total}


def update(mid: str, name: str | None = None, folder: str | None = None) -> dict:
    m = get(mid)
    if name is not None and name.strip():
        stem = name.strip()[:200]
        _x("UPDATE media SET name=? WHERE id=?", (stem if stem.lower().endswith(m["ext"]) else stem + m["ext"], mid))
    if folder is not None:
        folder = create_folder(folder) if folder.strip() else ""
        _x("UPDATE media SET folder=? WHERE id=?", (folder, mid))
    return get(mid)


def delete(ids: list[str]) -> int:
    n = 0
    for mid in ids:
        try:
            m = get(mid)
        except MediaError:
            continue
        for p in (FILES / f"{mid}{m['ext']}", PARTS / f"{mid}.part", thumb_path(mid), preview_path(mid)):
            p.unlink(missing_ok=True)       # video đã dựng dùng hardlink → không mất khi xoá ở kho
        _x("DELETE FROM chunks WHERE id=?", (mid,))
        n += _x("DELETE FROM media WHERE id=?", (mid,))
    return n


def cleanup() -> None:
    """Bỏ các lượt tải dở quá STALE_PART_DAYS ngày; tạo lại ảnh nhỏ / bản xem trước còn thiếu."""
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - STALE_PART_DAYS * 86400))
    delete([r["id"] for r in _q("SELECT id FROM media WHERE status='uploading' AND created_at < ?", (cutoff,))])
    for r in _q("SELECT id FROM media WHERE status='ready' AND thumb=0 AND kind!='audio'"):
        _thumbs.submit(make_thumb, r["id"])
    for r in _q("SELECT id FROM media WHERE status='ready' AND thumb=1 AND kind='video'"):
        if not preview_path(r["id"]).exists():
            _thumbs.submit(make_preview, r["id"])


# ───────────────────────── nơi lưu kho ─────────────────────────

def storage_info() -> dict:
    du = shutil.disk_usage(DIR)
    r = {"n": 0, "size": 0} if _busy else _q("SELECT COUNT(*) n, COALESCE(SUM(size), 0) size FROM media")[0]
    return {"path": str(DIR), "default": str(DEFAULT_DIR.resolve()), "free": du.free, "disk": du.total,
            "busy": _busy, **r}


def _check_target(new: Path) -> Path:
    if not new.is_absolute():
        raise MediaError("Cần đường dẫn đầy đủ, VD: D:\\ReviewMedia hoặc /Volumes/Data/ReviewMedia")
    new = new.resolve()
    if new == DIR:
        raise MediaError("Kho đang ở đúng thư mục này rồi.")
    if DIR in new.parents or new in DIR.parents:
        raise MediaError("Không chọn thư mục nằm trong (hoặc chứa) kho hiện tại.")
    try:
        new.mkdir(parents=True, exist_ok=True)
        probe_f = new / f".rv_write_test_{uuid.uuid4().hex[:6]}"
        probe_f.write_bytes(b"ok")
        probe_f.unlink()
    except OSError as e:
        raise MediaError(f"Không ghi được vào {new}: {e.strerror or e}") from None
    return new


def set_storage(path: str, move: bool = True, on_progress=None) -> dict:
    """Đổi thư mục kho. move=True: chuyển toàn bộ file + CSDL sang (thư mục đích phải chưa có kho).
    move=False: dùng luôn kho có sẵn ở đích (VD ổ cứng chép từ máy cũ sang) hoặc tạo kho mới trống."""
    global _busy, _db
    new = _check_target(Path(path.strip().strip('"')).expanduser())
    has_lib = (new / "media.db").exists()
    if move and has_lib:
        raise MediaError("Thư mục đích đã có kho khác. Chọn thư mục trống, hoặc bỏ chọn “chuyển dữ liệu” để dùng kho đó.")
    if move:
        info = storage_info()
        same_disk = os.stat(new).st_dev == os.stat(DIR).st_dev
        if not same_disk and shutil.disk_usage(new).free < info["size"] + (1 << 30):
            raise MediaError("Ổ đích không đủ chỗ (cần ≥ dung lượng kho + 1 GB).")
    old = DIR
    with _lock:
        if _busy:
            raise MediaError(_busy)
        _busy = "Đang chuyển kho media sang nơi lưu mới — đợi chút rồi thử lại."
        _db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _db.close()
    try:
        if move:
            items = [p for sub in SUBDIRS for p in (old / sub).iterdir()] + \
                    [old / f for f in DB_FILES if (old / f).exists()]
            total, done = sum(p.stat().st_size for p in items) or 1, 0
            for sub in SUBDIRS:
                (new / sub).mkdir(exist_ok=True)
            for p in items:
                size = p.stat().st_size
                shutil.move(str(p), str(new / p.relative_to(old)))   # cùng ổ = đổi tên tức thì; khác ổ = chép rồi xoá
                done += size
                if on_progress:
                    on_progress(done, total)
            for sub in SUBDIRS:
                try:
                    (old / sub).rmdir()
                except OSError:
                    pass
        _open(new)
        _save_cfg(media_dir=str(new))
    except Exception:
        _open(old)                         # lỗi giữa chừng → mở lại kho cũ (file đã chuyển vẫn nằm ở đích)
        raise
    finally:
        _busy = None
    cleanup()
    return storage_info()
