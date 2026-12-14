"""CLI: python -m courier_tracker.cli track <AWB> [--courier X] [--captcha-id .. --captcha-text ..]
python -m courier_tracker.cli batch <file-or-text> [--courier X]
python -m courier_tracker.cli captcha dtdc|bluedart    (writes captcha.png, prints id)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .service import track, track_batch, refresh_active
from .captcha_providers import CAPTCHA_STARTERS


def main(argv=None):
    ap = argparse.ArgumentParser(prog="couriertracker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("track")
    t.add_argument("awb")
    t.add_argument("--courier")
    t.add_argument("--captcha-id")
    t.add_argument("--captcha-text", default="")
    t.add_argument("--force", action="store_true")
    b = sub.add_parser("batch")
    b.add_argument("source", help="file path, or '-' for stdin, or literal text")
    b.add_argument("--force", action="store_true")
    sub.add_parser("refresh")
    c = sub.add_parser("captcha")
    c.add_argument("courier", choices=sorted(CAPTCHA_STARTERS))
    c.add_argument("--out", default="captcha.png")
    a = ap.parse_args(argv)
    if a.cmd == "track":
        ship = track(
            a.awb,
            courier=a.courier,
            captcha_id=a.captcha_id,
            captcha_text=a.captcha_text,
            force=a.force,
        )
        print(json.dumps(ship.to_dict(), indent=2, ensure_ascii=False))
        return 0
    if a.cmd == "batch":
        text = (
            Path(a.source).read_text(encoding="utf-8")
            if Path(a.source).exists()
            else (sys.stdin.read() if a.source == "-" else a.source)
        )
        print(
            json.dumps(track_batch(text, force=a.force), indent=2, ensure_ascii=False)
        )
        return 0
    if a.cmd == "refresh":
        print(json.dumps(refresh_active(), indent=2))
        return 0
    if a.cmd == "captcha":
        cid, png = CAPTCHA_STARTERS[a.courier]()
        Path(a.out).write_bytes(png)
        print(f"captcha_id={cid}\nimage={a.out} ({len(png)} bytes)")
        print(
            "now: python -m courier_tracker.cli track <AWB> --courier %s --captcha-id %s --captcha-text <TEXT>"
            % (a.courier, cid)
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
