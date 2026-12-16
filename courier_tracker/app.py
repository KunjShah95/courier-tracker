"""FastAPI app: JSON API + single-page UI (ui.html)."""

from __future__ import annotations

import base64
import csv
import io
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import __version__
from .captcha_providers import CAPTCHA_STARTERS, try_ocr
from .core import COURIERS
from .service import refresh_active, store, track, track_batch

app = FastAPI(title="Courier Tracker", version=__version__)
HERE = Path(__file__).parent


class TrackReq(BaseModel):
    awb: str
    courier: str | None = None
    captcha_id: str | None = None
    captcha_text: str = ""
    force: bool = False
    include_raw: bool = False


class BatchReq(BaseModel):
    text: str
    force: bool = False


@app.get("/")
def home():
    return FileResponse(HERE / "ui.html", media_type="text/html")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "couriers": {
            k: {
                "label": v["label"],
                "url": v["url"],
                "note": v["note"],
                "captcha": k in CAPTCHA_STARTERS,
            }
            for k, v in COURIERS.items()
        },
    }


@app.get("/api/couriers")
def couriers():
    return COURIERS


@app.post("/api/captcha/{courier}")
def captcha(courier: str):
    starter = CAPTCHA_STARTERS.get(courier)
    if not starter:
        raise HTTPException(404, f"no captcha flow for {courier!r}")
    try:
        cid, png = starter()
    except Exception as e:
        raise HTTPException(502, f"captcha fetch failed: {e}")
    return {
        "captcha_id": cid,
        "courier": courier,
        "image_base64": base64.b64encode(png).decode(),
        "image_mime": "image/png",
        "ocr_text": try_ocr(png),
        "expires_in_s": 600,
    }


@app.post("/api/track")
def api_track(req: TrackReq):
    if not req.awb.strip():
        raise HTTPException(422, "awb required")
    ship = track(
        req.awb,
        courier=req.courier,
        captcha_id=req.captcha_id,
        captcha_text=req.captcha_text,
        force=req.force,
    )
    return ship.to_dict(include_raw=req.include_raw)


@app.post("/api/batch")
def api_batch(req: BatchReq):
    return {"results": track_batch(req.text, force=req.force)}


@app.get("/api/shipments")
def shipments(limit: int = 500):
    return {"shipments": store.list_shipments(limit=max(1, min(limit, 5000)))}


@app.get("/api/stats")
def stats():
    rows = store.list_shipments(limit=5000)
    by_cat, by_courier = {}, {}
    for r in rows:
        by_cat[r.get("status_category", "unknown")] = (
            by_cat.get(r.get("status_category", "unknown"), 0) + 1
        )
        by_courier[r.get("courier", "?")] = by_courier.get(r.get("courier", "?"), 0) + 1
    from datetime import datetime, timezone

    return {
        "total": len(rows),
        "by_category": by_cat,
        "by_courier": by_courier,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.delete("/api/shipments/{awb}")
def delete_shipment(awb: str, courier: str | None = None):
    return {"deleted": store.delete(awb, courier)}


@app.get("/api/shipments/{awb}")
def shipment(awb: str, courier: str | None = None):
    ship = track(awb, courier=courier, force=True)
    return ship.to_dict()


@app.post("/api/refresh-active")
def api_refresh_active():
    return refresh_active()


@app.get("/api/export.csv")
def export_csv():
    rows = store.list_shipments(limit=1000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "awb",
            "courier",
            "label",
            "status",
            "category",
            "origin",
            "destination",
            "booked_at",
            "delivered_at",
            "consignee",
            "shipper",
            "scans",
            "official_url",
            "fetched_at",
        ]
    )
    for r in rows:
        w.writerow(
            [
                r.get("awb"),
                r.get("courier"),
                r.get("label", ""),
                r.get("status"),
                r.get("status_category"),
                r.get("origin"),
                r.get("destination"),
                r.get("booked_at"),
                r.get("delivered_at"),
                r.get("consignee"),
                r.get("shipper"),
                len(r.get("events") or []),
                r.get("official_url"),
                r.get("fetched_at"),
            ]
        )
    from fastapi.responses import Response

    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=courier-tracking.csv"},
    )


def _scheduler():
    hours = float(os.environ.get("REFRESH_INTERVAL_HOURS", "0") or 0)
    if hours <= 0:
        return
    while True:
        time.sleep(hours * 3600)
        try:
            refresh_active()
        except Exception:
            pass


threading.Thread(target=_scheduler, daemon=True, name="courier-refresh").start()
