"""Template video — ghép N cảnh quay thành video dọc 9:16 theo khuôn. Chưa có tiếng: lồng tiếng ghép sau.

  ./rv tpl list
  ./rv tpl make review_nhanh clip1.mp4 clip2.mp4 … --name kem_skin1004 --set product="Skin1004" price=199K
  ./rv tpl make unbox thu_muc_clip/ --name unbox_0910
  ./rv tpl redo kem_skin1004        → dựng lại từ manifest.json (sau khi sửa tay chữ / thời lượng / src_in)

Template = templates/<id>.json. Cảnh "each": true ăn hết số clip dư (mỗi clip 1 cảnh), thời lượng tự co giãn
để cả video ≈ "target" giây. Ít clip hơn số cảnh → clip được cắt nhiều đoạn khác nhau để dùng lại.
Đặt tên file theo id cảnh (hook.mp4, cta.mp4, truoc.mp4, sau.mp4…) để ghim clip vào cảnh đó.
Kết quả: videos/<name>/{manifest.json, scenes/*.mp4, subs.ass, draft.mp4, preview.jpg}.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TPL_DIR = ROOT / "templates"
OUT = ROOT / "videos"
FONTS = ROOT / "assets" / "fonts"
FONT = "Be Vietnam Pro ExtraBold"
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
W, H, FPS = 1080, 1920, 30
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
EDGE = (0.3, 0.2)                     # bỏ đầu/cuối clip (tay rung lúc bấm quay / dừng)
MIN_TOTAL, MAX_TOTAL = 25.0, 30.0    # mọi video 25–30 giây
MIN_SPEED = 0.8                       # clip ngắn hơn cảnh: làm chậm tối đa tới đây, còn thiếu thì đứng hình
AUTO_MOTION = ["zoom_in", "zoom_out", "pan_up", "zoom_in", "none"]

# Kiểu chữ dùng chung; màu "accent" lấy theo theme của template. Vùng an toàn TikTok: chừa ~480px đáy, ~140px phải.
STYLES = {
    #        size  chữ        viền/hộp     box  outline  align  margin_v
    "hook":    (88, "#FFFFFF", "#1A1A1A", 0, 9, 8, 300),
    "title":   (104, "#FFFFFF", "accent", 0, 8, 5, 0),
    "caption": (58, "#FFFFFF", "#1A1A1A", 0, 5, 2, 560),
    "label":   (60, "#FFFFFF", "accent", 1, 16, 2, 700),
    "tag":     (64, "#FFFFFF", "accent", 1, 14, 7, 230),
    "price":   (112, "accent", "#FFE14D", 1, 20, 2, 820),
    "old":     (56, "#FFFFFF", "#1A1A1A", 0, 4, 2, 1000),
    "cta":     (60, "accent", "#FFFFFF", 1, 16, 2, 560),
}


# ───────────────────────── tiện ích ─────────────────────────

class TplError(Exception):
    pass


def _run(args: list[str], cwd: Path | None = None) -> None:
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise RuntimeError(f"ffmpeg lỗi:\n{' '.join(args)}\n{r.stderr[-1500:]}")


def probe(path: Path) -> dict:
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:stream_side_data=rotation:format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise TplError(f"Không đọc được video {path.name}: {r.stderr.strip()[:200]}")
    j = json.loads(r.stdout)
    st = j["streams"][0]
    w, h = st["width"], st["height"]
    rot = next((abs(int(sd.get("rotation", 0))) for sd in st.get("side_data_list", [])), 0)
    if rot in (90, 270):              # video điện thoại quay dọc thường lưu ngang + cờ xoay
        w, h = h, w
    return {"w": w, "h": h, "dur": float(j["format"]["duration"])}


def _ass_color(hex_: str, accent: str) -> str:
    h = (accent if hex_ == "accent" else hex_).lstrip("#")
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(s: str) -> str:
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\r", "").replace("\n", r"\N")


def list_templates() -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(TPL_DIR.glob("*.json"))]


def load_template(tid: str) -> dict:
    p = TPL_DIR / f"{tid}.json"
    if not p.exists():
        raise TplError(f"Không có template '{tid}'. Có: {', '.join(t['id'] for t in list_templates())}")
    return json.loads(p.read_text(encoding="utf-8"))


def _slug(s: str) -> str:
    s = re.sub(r"[^\w-]+", "_", s.strip(), flags=re.UNICODE).strip("_")
    return s[:60] or "video"


# ───────────────────────── lập kế hoạch ─────────────────────────

def _fields(tpl: dict, given: dict) -> tuple[dict, dict]:
    """→ (giá trị đơn, giá trị danh sách). Trường "list": true nhập mỗi dòng 1 mục (hoặc ngăn bằng |)."""
    single, lists = {}, {}
    for k, spec in tpl.get("fields", {}).items():
        v = str(given.get(k, spec.get("default", ""))).strip()
        if spec.get("list"):
            lists[k] = [x.strip() for x in re.split(r"[\n|]", v) if x.strip()]
        else:
            single[k] = v
    return single, lists


def _fmt(t: str, single: dict, lists: dict, idx: int) -> str:
    def sub(m):
        k = m.group(1)
        if k in lists:
            return lists[k][idx] if idx < len(lists[k]) else ""
        return single.get(k, "")
    return re.sub(r"\{(\w+)\}", sub, t).strip()


def _assign(tpl: dict, clips: list[Path]) -> list[tuple[dict, list[Path], int]]:
    """Gán clip vào cảnh → [(cảnh, [clip], chỉ số trong cảnh each)]."""
    scenes = tpl["scenes"]
    ids = {s["id"] for s in scenes}
    pinned: dict[str, list[Path]] = {}
    queue = []
    for c in clips:
        stem = re.sub(r"^\d+_", "", c.stem.lower())          # bỏ tiền tố "01_" do make() thêm
        role = re.split(r"[_\-\s\d]", stem, maxsplit=1)[0]
        (pinned.setdefault(role, []) if role in ids else queue).append(c)
    uses = {c: 0 for c in clips}

    def reuse() -> Path:                  # thiếu clip → lấy clip đang dùng ít nhất
        return min(clips, key=lambda c: (uses[c], clips.index(c)))

    def need_clip(s):
        return s.get("layout") != "split" and s["id"] not in pinned and not s.get("from")

    plan, first_of = [], {}
    for i, s in enumerate(scenes):
        if s.get("layout") == "split":
            plan.append((s, [first_of[r] for r in s["refs"] if r in first_of], 0))
            continue
        if s.get("from") and s["id"] not in pinned:      # "from": "first"/"last" → dùng lại clip, không ăn clip mới
            plan.append((s, None, 0))
            continue
        if s["id"] in pinned:
            got = list(pinned[s["id"]]) if s.get("each") else pinned[s["id"]][:1]
        elif s.get("each"):
            after = sum(1 for x in scenes[i + 1:] if need_clip(x) and not x.get("each"))
            take = max(len(queue) - after, 0)
            got = [queue.pop(0) for _ in range(min(take, s.get("max_count", 99)))]
            while len(got) < s.get("min_count", 1):
                got.append(queue.pop(0) if queue else reuse())
        else:
            got = [queue.pop(0) if queue else reuse()]
        for k, c in enumerate(got):
            uses[c] += 1
            first_of.setdefault(s["id"], c)
            plan.append((s, [c], k))
    order = [c for c in clips if c in queue or uses[c]] or clips
    return [(s, [order[0] if s["from"] == "first" else order[-1]], 0) if cs is None else (s, cs, k)
            for s, cs, k in plan]


def _fit_plan(tpl: dict, plan: list, tr: dict, target: float, clips: list[Path], info: dict) -> tuple[list, float, list[str]]:
    """Thêm / bớt cảnh "each" cho tổng thời lượng nằm trong [MIN_TOTAL, MAX_TOTAL] → (plan, giây mỗi cảnh each, cảnh báo)."""
    warn: list[str] = []

    def measure(p):
        fixed = sum(s.get("dur", 3) for s, _, _ in p if not s.get("each"))
        overlap = sum(_in_tr(s, tr)[1] for s, _, _ in p[1:])
        return fixed - overlap, [n for n, (s, _, _) in enumerate(p) if s.get("each")]

    base, ev = measure(plan)
    sc = next((x for x in tpl["scenes"] if x.get("each")), None)
    if sc is None:
        return plan, 0.0, warn
    def least_used() -> Path:                     # clip còn "dư" nhiều nhất (ít lần dùng so với độ dài)
        uses = {c: 0 for c in clips}
        for _, cs, _ in plan:
            for c in cs:
                uses[c] += 1
        return min(clips, key=lambda x: (uses[x] / max(info[x]["dur"], 0.1), clips.index(x)))

    lo, hi = sc.get("min", 1.2), sc.get("max", 4.5)
    added = 0
    while (not ev or base + len(ev) * hi < target - 0.01) and added < 30:   # thiếu → dùng lại clip (đoạn khác, zoom khác)
        if ev:
            pos, k = ev[-1] + 1, plan[ev[-1]][2] + 1
        else:                                     # cảnh each trống (min_count 0) → chèn đúng vị trí trong khuôn
            order = [x["id"] for x in tpl["scenes"]]
            pos, k = sum(1 for x, _, _ in plan if order.index(x["id"]) < order.index(sc["id"])), 0
        plan.insert(pos, (sc, [least_used()], k))
        added += 1
        base, ev = measure(plan)
    if added:
        warn.append(f"Clip hơi ít/ngắn: đã dùng lại clip thêm {added} cảnh cho đủ {MIN_TOTAL:.0f}s — quay thêm clip sẽ đẹp hơn.")
    dropped = []
    while len(ev) > max(sc.get("min_count", 1), 1) and base + len(ev) * lo > MAX_TOTAL:   # thừa clip → bỏ bớt
        dropped += [c.name for c in plan[ev[-1]][1]]
        del plan[ev[-1]]
        base, ev = measure(plan)
    if dropped:
        warn.append(f"Quá nhiều clip cho {MAX_TOTAL:.0f}s — bỏ: {', '.join(dropped)}")
    return plan, min(max((target - base) / len(ev), lo), hi), warn


def _windows(shots: list[dict], info: dict, by_name: dict) -> None:
    """Chọn đoạn cắt cho từng lần dùng clip: đủ dài thì các đoạn không trùng nhau, thiếu thì rải đều (chồng lên nhau)."""
    uses: dict[str, list[tuple[dict, dict]]] = {}
    for sh in shots:
        for src in sh["src"]:
            uses.setdefault(src["clip"], []).append((sh, src))
    for name, lst in uses.items():
        meta = info[by_name[name]]
        a, b = EDGE if meta["dur"] > 1.5 else (0, 0)
        usable = max(meta["dur"] - a - b, 0.1)
        needs = [sh["dur"] * sh["speed"] for sh, _ in lst]
        if sum(needs) <= usable:
            gap, t = (usable - sum(needs)) / len(lst), a
            starts = []
            for nd in needs:
                starts.append(t + gap / 2)
                t += nd + gap
        else:
            starts = [a + max(usable - nd, 0) * (j / (len(lst) - 1) if len(lst) > 1 else 0.5) for j, nd in enumerate(needs)]
        for (sh, src), st in zip(lst, starts):
            src["src_in"] = round(st, 2)
            src["avail"] = round(meta["dur"] - st, 2)


def build_manifest(tpl: dict, clips: list[Path], given: dict, name: str, target: float | None = None) -> dict:
    if not clips:
        raise TplError("Chưa có clip nào.")
    info = {c: probe(c) for c in clips}
    by_name = {c.name: c for c in clips}
    single, lists = _fields(tpl, given)
    tr = tpl.get("transition", {"type": "cut", "dur": 0})
    target = min(max(target or tpl.get("target", 27), MIN_TOTAL), MAX_TOTAL)
    plan, each_dur, warn = _fit_plan(tpl, _assign(tpl, clips), tr, target, clips, info)

    shots, auto_i = [], 0
    for n, (s, cs, k) in enumerate(plan):
        motion = s.get("motion", "auto")
        if motion == "auto":
            motion = AUTO_MOTION[auto_i % len(AUTO_MOTION)]
            auto_i += 1
        texts = []
        for t in s.get("texts", []):
            if t.get("first_only") and k:
                continue
            txt = _fmt(t["t"], single, lists, k)
            if txt:
                texts.append({**{x: y for x, y in t.items() if x != "first_only"}, "t": txt})
        t_type, t_dur = _in_tr(s, tr) if n else ("cut", 0)
        shots.append({"scene": s["id"], "i": k, "dur": round(each_dur if s.get("each") else s.get("dur", 3), 2),
                      "speed": s.get("speed", 1.0), "motion": motion, "layout": s.get("layout", "single"),
                      "src": [{"clip": c.name, "landscape": info[c]["w"] > info[c]["h"] * 0.8} for c in cs],
                      "texts": texts, "in": {"type": t_type, "dur": t_dur}, "voice": None})
    _windows(shots, info, by_name)
    for w in warn:
        print("⚠", w)
    return {"name": name, "template": tpl["id"], "theme": tpl.get("theme", {}), "warn": warn, "fields": {
        **single, **{k: "\n".join(v) for k, v in lists.items()}}, "shots": shots}


def _in_tr(s: dict, tr: dict) -> tuple[str, float]:
    t = s.get("in", tr.get("type", "cut"))
    return (t, 0.0) if t == "cut" else (t, s.get("in_dur", tr.get("dur", 0.3)))


# ───────────────────────── dựng ─────────────────────────

def _cover(w: int, h: int, blur_fill: bool) -> str:
    if not blur_fill:
        return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},setsar=1"
    return (f"split[a][b];[a]scale={w // 4}:{h // 4}:force_original_aspect_ratio=increase,crop={w // 4}:{h // 4},"
            f"boxblur=12:2,eq=brightness=-0.06,scale={w}:{h}[bg];[b]scale={w}:{h}:force_original_aspect_ratio=decrease"
            f":flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")


def _motion(m: str, nf: int) -> str:
    z = {"zoom_in": f"1+0.08*on/{nf}", "zoom_out": f"1.08-0.08*on/{nf}", "pan_up": "1.1",
         "punch": f"if(lt(on,8),1.25-0.25*on/8,1+0.04*(on-8)/{nf})"}.get(m)
    if not z:
        return ""
    y = f"(ih-ih/zoom)*(1-on/{nf})" if m == "pan_up" else "ih/2-(ih/zoom/2)"
    # phóng to 1.5x trước để zoompan (làm tròn toạ độ nguyên) không bị giật
    return (f",scale={W * 3 // 2}:{H * 3 // 2}:flags=lanczos,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='{y}'"
            f":d=1:s={W}x{H}:fps={FPS}")


def render_shot(d: Path, n: int, shot: dict) -> Path:
    out = d / "scenes" / f"{n:02d}.mp4"
    out.parent.mkdir(exist_ok=True)
    dur, speed = shot["dur"], shot["speed"]
    args = [FFMPEG, "-y", "-v", "error"]
    for s in shot["src"]:
        avail = s["avail"]
        args += ["-ss", f"{s['src_in']:.3f}", "-t", f"{min(dur * speed, avail) + 0.1:.3f}", "-i", str(d / "clips" / s["clip"])]
    # clip thiếu: làm chậm tới MIN_SPEED, còn lại đứng hình khung cuối
    def timing(s):
        sp = max(min(speed, s["avail"] / dur), MIN_SPEED) if s["avail"] < dur * speed else speed
        return f"setpts=(PTS-STARTPTS)/{sp:.4f},fps={FPS},tpad=stop_mode=clone:stop_duration={dur:.2f}"

    nf = round(dur * FPS)
    if shot["layout"] == "split":
        hh = H // 2
        parts = [f"[{i}:v]{timing(s)},{_cover(W, hh, s['landscape'])}[p{i}]" for i, s in enumerate(shot["src"])]
        fc = ";".join(parts) + f";[p0][p1]vstack=2,drawbox=y={hh - 4}:w=iw:h=8:color=white:t=fill[v]"
    else:
        s = shot["src"][0]
        fc = f"[0:v]{timing(s)},{_cover(W, H, s['landscape'])}{_motion(shot['motion'], nf)}[v]"
    args += ["-filter_complex", fc, "-map", "[v]", "-frames:v", str(nf), "-an", "-c:v", "libx264", "-preset",
             "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-r", str(FPS), str(out)]
    _run(args)
    return out


def write_ass(d: Path, man: dict, starts: list[float]) -> Path:
    accent = man["theme"].get("accent", "#FF4D8D")
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
             "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
             "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV, Encoding"]
    for name, (size, fg, edge, box, outline, align, mv) in STYLES.items():
        shadow = 0 if box else 2
        lines.append(f"Style: {name},{FONT},{size},{_ass_color(fg, accent)},&H000000FF,{_ass_color(edge, accent)},"
                     f"&H64000000,0,0,0,0,100,100,0,0,{3 if box else 1},{outline},{shadow},{align},90,140,{mv},1")
    lines += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for shot, t0 in zip(man["shots"], starts):
        for t in shot["texts"]:
            a = t0 + t.get("start", 0)
            end = t.get("end")
            b = t0 + (shot["dur"] + end if end is not None and end < 0 else end if end is not None else shot["dur"])
            fx = r"{\fad(60,80)\fscx118\fscy118\t(0,160,\fscx100\fscy100)}" if t.get("pop", True) else ""
            if "pos" in t:
                fx += "{\\an5\\pos(%d,%d)}" % tuple(t["pos"])
            if t.get("style") == "old":
                fx += r"{\s1}"
            lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},{t.get('style', 'caption')},,0,0,0,,{fx}{_ass_text(t['t'])}")
    p = d / "subs.ass"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def render(d: Path, man: dict, on_step=None) -> Path:
    shots = man["shots"]
    files = []
    for n, s in enumerate(shots):
        files.append(render_shot(d, n, s))
        if on_step:
            on_step(n + 1, len(shots) + 1)
    # Nối: cắt thẳng = concat, chuyển cảnh = xfade. Ghi lại mốc bắt đầu từng cảnh cho phụ đề.
    parts = [f"[{n}:v]settb=1/{FPS * 1000},setpts=PTS-STARTPTS[s{n}]" for n in range(len(shots))]  # xfade đòi cùng timebase
    starts, t, acc = [], 0.0, "[s0]"
    for n, s in enumerate(shots):
        tr = s["in"] if n else {"type": "cut", "dur": 0}
        t -= tr["dur"]
        starts.append(t)
        if n:
            out = f"[x{n}]"
            if tr["type"] == "cut":
                parts.append(f"{acc}[s{n}]concat=n=2:v=1:a=0,settb=1/{FPS * 1000}{out}")
            else:
                parts.append(f"{acc}[s{n}]xfade=transition={tr['type']}:duration={tr['dur']}:offset={t:.3f}{out}")
            acc = out
        t += s["dur"]
    total = t
    ass = write_ass(d, man, starts)
    fonts = os.path.relpath(FONTS, d).replace("\\", "/")
    parts.append(f"{acc}ass={ass.name}:fontsdir={fonts}[v]")
    args = [FFMPEG, "-y", "-v", "error"]
    for f in files:
        args += ["-i", os.path.relpath(f, d)]
    args += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=44100:cl=stereo",
             "-filter_complex", ";".join(parts), "-map", "[v]", "-map", f"{len(files)}:a",
             "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-r", str(FPS),
             "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", "draft.mp4"]
    _run(args, cwd=d)            # cwd = thư mục dự án → đường dẫn tương đối, tránh lỗi "C:\" trong filter trên Windows
    _run([FFMPEG, "-y", "-v", "error", "-i", "draft.mp4", "-vf",
          f"fps={min(len(shots), 12) / total:.4f},scale=270:-2,tile={min(len(shots), 6)}x{(min(len(shots), 12) + 5) // 6}",
          "-frames:v", "1", "preview.jpg"], cwd=d)
    man["total"] = round(total, 2)
    (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    return d / "draft.mp4"


# ───────────────────────── lệnh ─────────────────────────

def collect_clips(items: list[str]) -> list[Path]:
    out = []
    for it in items:
        p = Path(it)
        if p.is_dir():
            out += sorted(x for x in p.iterdir() if x.suffix.lower() in VIDEO_EXT)
        elif p.suffix.lower() in VIDEO_EXT and p.exists():
            out.append(p)
        else:
            raise TplError(f"Không thấy video: {it}")
    return out


def make(tid: str, clips: list[Path], given: dict, name: str, target: float | None = None,
         roles: list[str | None] | None = None, on_step=None) -> Path:
    """roles[i] = id cảnh để ghim clip i (None = tự xếp). on_step(xong, tổng) báo tiến độ."""
    tpl = load_template(tid)
    d = OUT / _slug(name)
    for sub_dir in ("clips", "scenes"):                  # dựng lại cùng tên: bỏ clip/cảnh cũ
        shutil.rmtree(d / sub_dir, ignore_errors=True)
    (d / "clips").mkdir(parents=True, exist_ok=True)
    local = []
    for n, c in enumerate(clips, 1):
        role = (roles or [None] * len(clips))[n - 1]
        dst = d / "clips" / f"{n:02d}_{role + '_' if role else ''}{_slug(c.stem)}{c.suffix.lower()}"
        try:
            os.link(c, dst)
        except OSError:
            shutil.copy2(c, dst)
        local.append(dst)
    man = build_manifest(tpl, local, given, name, target)
    return render(d, man, on_step)


def main() -> int:
    ap = argparse.ArgumentParser(prog="rv tpl")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    m = sub.add_parser("make")
    m.add_argument("template")
    m.add_argument("clips", nargs="+", help="file video hoặc thư mục")
    m.add_argument("--name")
    m.add_argument("--set", nargs="*", default=[], metavar="KEY=VALUE")
    m.add_argument("--target", type=float)
    r = sub.add_parser("redo")
    r.add_argument("name")
    a = ap.parse_args()
    if a.cmd == "list":
        for t in list_templates():
            print(f"{t['id']:<14} {t['name']} (~{t.get('target')}s) — {t['desc']}")
            for k, f in t.get("fields", {}).items():
                print(f"    {k:<10} {f['label']}" + (" [nhiều dòng]" if f.get("list") else ""))
        return 0
    if a.cmd == "make":
        given = dict(kv.split("=", 1) for kv in a.set)
        out = make(a.template, collect_clips(a.clips), given, a.name or a.template, a.target)
    else:
        d = OUT / _slug(a.name)
        out = render(d, json.loads((d / "manifest.json").read_text(encoding="utf-8")))
    print(f"✓ {out}  ({json.loads((out.parent / 'manifest.json').read_text(encoding='utf-8'))['total']}s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except TplError as e:
        sys.exit(f"✗ {e}")
