"""Gen bản ElevenLabs CHUẨN qua API (để bench so sánh) — có cache, không gen lại cùng nội dung.

  ./rv elgen samples/test_bangdo.txt            → samples/el_test_bangdo.mp3

Giọng: Adam mặc định (premade, pNInz6obpgDQGcFmaJgB). Gói Free không gọi được giọng thư viện
"Adam - Dominant, Firm" qua API, nhưng đo speaker-embedding thì 2 giọng không phân biệt được
(0.73-0.81, trong khi Dominant vs Dominant 0.70). Cài đặt khớp bản user gen trên web:
eleven_v3, stability 0.5, similarity 0.75.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import eleven as E

ROOT = Path(__file__).resolve().parent
VOICE_ID = "pNInz6obpgDQGcFmaJgB"
SETTINGS = {"stability": 0.5, "similarity_boost": 0.75}
MODEL = "eleven_v3"


def generate(script_path: str, out: str | None = None) -> Path:
    text = Path(script_path).read_text(encoding="utf-8").strip()
    out_p = Path(out) if out else ROOT / "samples" / f"el_{Path(script_path).stem}.mp3"
    sig = hashlib.sha1(json.dumps([text, VOICE_ID, MODEL, SETTINGS]).encode()).hexdigest()[:12]
    meta = out_p.with_suffix(".json")
    if out_p.exists() and meta.exists() and json.loads(meta.read_text(encoding="utf-8")).get("sig") == sig:
        print(f"= đã có {out_p.name} (cache)")
        return out_p
    try:                                         # nhiều key, hết ký tự thì tự chuyển (eleven.py)
        audio, info = E.tts(text, VOICE_ID, MODEL, SETTINGS)
    except E.ElevenError as e:
        sys.exit(f"ElevenLabs lỗi: {e}")
    cost = info["cost"]
    out_p.write_bytes(audio)
    meta.write_text(json.dumps({"sig": sig, "cost": cost, "voice": VOICE_ID, "model": MODEL}), encoding="utf-8")
    print(f"✓ {out_p.name} · tốn {cost} credit · key “{info['label']}”" + (" (đã tự chuyển key)" if info["switched"] else ""))
    return out_p


if __name__ == "__main__":
    for p in sys.argv[1:]:
        generate(p)
