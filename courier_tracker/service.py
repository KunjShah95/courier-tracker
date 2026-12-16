"""Tracking service: routing an AWB to the right provider(s), caching,
try-all fallback and captcha-required hand-off."""

from __future__ import annotations

from .captcha_providers import CAPTCHA_TRACKERS, PROVIDERS_CAPTCHA
from .core import Shipment, Store, clean_awb, detect_couriers, parse_batch_text
from .providers import PROVIDERS as UNLOCKED

ALL_PROVIDERS = {**UNLOCKED, **CAPTCHA_TRACKERS, **PROVIDERS_CAPTCHA}
CAPTCHA_COURIERS = set(CAPTCHA_TRACKERS)

store = Store()


def _track_one(awb, courier, captcha_id=None, captcha_text="", force=False, label=""):
    fn = ALL_PROVIDERS.get(courier)
    if not fn:
        return Shipment(
            awb=awb,
            courier=courier or "",
            status_category="error",
            error=f"unknown courier {courier!r}",
        )
    if not force and not captcha_id:
        cached = store.get(awb, courier, max_age_s=1800)
        if cached:
            return Shipment(
                **{k: v for k, v in cached.items() if k != "raw"}, raw=cached.get("raw")
            )
    if courier in CAPTCHA_TRACKERS:
        ship = CAPTCHA_TRACKERS[courier](awb, captcha_id, captcha_text)
    else:
        ship = fn(awb)
    if (
        ship.status_category
        in (
            "delivered",
            "out_for_delivery",
            "in_transit",
            "booked",
            "exception",
            "not_found",
        )
        and not ship.error
    ):
        try:
            store.put_entry(ship, label=label)
        except Exception:
            pass
    return ship


def track(
    awb: str,
    courier: str | None = None,
    captcha_id=None,
    captcha_text="",
    force=False,
    label="",
) -> Shipment:
    awb = clean_awb(awb)
    if courier:
        return _track_one(awb, courier, captcha_id, captcha_text, force, label)
    # auto: unlocked candidates first (by AWB shape), then captcha couriers
    candidates = detect_couriers(awb)
    unlocked = [c for c in candidates if c in UNLOCKED or c == "tirupati"]
    captcha_c = [c for c in candidates if c in CAPTCHA_COURIERS]
    attempts = []
    for c in unlocked:
        ship = _track_one(awb, c, force=force, label=label)
        attempts.append(ship)
        if ship.found:
            ship.raw = {"attempts": [a.courier for a in attempts]}
            return ship
    if captcha_c and not captcha_id:
        return CAPTCHA_TRACKERS[captcha_c[0]](awb, None, "")
    if captcha_id and captcha_c:
        return _track_one(
            awb, captcha_c[0], captcha_id, captcha_text, force=True, label=label
        )
    # nothing found anywhere: return first not_found (most likely courier)
    base = (
        attempts[0]
        if attempts
        else _track_one(awb, candidates[0] if candidates else "merchants")
    )
    return base


def track_batch(text: str, force=False) -> list[dict]:
    out = []
    for e in parse_batch_text(text):
        ship = track(e.awb, courier=e.courier_hint, force=force, label=e.label)
        d = ship.to_dict()
        d["label"] = e.label
        d["courier_hint"] = e.courier_hint
        out.append(d)
    return out


ACTIVE_CATEGORIES = ("in_transit", "out_for_delivery", "booked", "exception")


def refresh_active() -> dict:
    """Re-track stored non-terminal shipments (captcha couriers skipped).
    Returns checked count + the ones whose status/category changed."""
    checked, changed = 0, []
    for old in store.list_shipments(limit=500):
        if old.get("status_category") not in ACTIVE_CATEGORIES:
            continue
        if old.get("courier") in CAPTCHA_COURIERS:
            continue
        checked += 1
        ship = _track_one(
            old["awb"], old["courier"], force=True, label=old.get("label", "")
        )
        if (ship.status, ship.status_category) != (
            old.get("status"),
            old.get("status_category"),
        ):
            changed.append(
                {
                    "awb": ship.awb,
                    "courier": ship.courier,
                    "from_status": old.get("status"),
                    "to_status": ship.status,
                    "from_category": old.get("status_category"),
                    "to_category": ship.status_category,
                }
            )
    return {"checked": checked, "changed": changed}
