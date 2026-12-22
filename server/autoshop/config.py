"""Shop configuration (JSON file in the data directory). Secrets stay in env vars."""

from __future__ import annotations

import json
import os
from datetime import date, time
from pathlib import Path
from typing import Any

from .util import ShopError

DEFAULTS: dict[str, Any] = {
    "shop_name": "My Auto Shop",
    "shop_phone": "",
    "timezone": "America/Chicago",
    "bays": 3,
    "slot_minutes": 30,
    # Monday=0 ... Sunday=6; null means closed.
    "hours": {"0": ["08:00", "17:00"], "1": ["08:00", "17:00"], "2": ["08:00", "17:00"],
              "3": ["08:00", "17:00"], "4": ["08:00", "17:00"], "5": None, "6": None},
    "closed_dates": [],
    "labor_rate": "125.00",
    "parts_markup_percent": "40",
    "tax_percent": "0",
    "tax_labor": False,
    "shop_supplies_percent": "0",
    "shop_supplies_cap": "0",
    "estimate_valid_days": 14,
    "quiet_hours": {"start": "20:00", "end": "09:00"},
    "sms_transport": "dry-run",
    "email_transport": "dry-run",
    "sms_from": "",
    "email_from": "",
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_user": "",
    "transfer_number": "",
    "public_url": "",
}


def data_dir() -> Path:
    raw = os.environ.get("AUTOSHOP_DATA_DIR", "").strip()
    path = Path(raw).expanduser() if raw else Path.home() / ".autoshop-office"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def load(directory: Path | None = None) -> dict[str, Any]:
    path = (directory or data_dir()) / "config.json"
    config = dict(DEFAULTS)
    if path.exists():
        try:
            config.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise ShopError(f"cannot read {path}: {exc}") from exc
    return config


def save(changes: dict[str, Any], directory: Path | None = None) -> dict[str, Any]:
    unknown = sorted(set(changes) - set(DEFAULTS))
    if unknown:
        raise ShopError(f"unknown settings: {', '.join(unknown)}")
    directory = directory or data_dir()
    config = load(directory)
    config.update(changes)
    _validate(config)
    target = directory / "config.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(config, indent=2), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, target)
    return config


def _validate(config: dict[str, Any]) -> None:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from .util import cents, normalize_phone

    try:
        ZoneInfo(config["timezone"])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ShopError(f"unknown timezone {config['timezone']!r}") from exc
    if not isinstance(config["bays"], int) or config["bays"] < 1:
        raise ShopError("bays must be a positive whole number")
    if config["slot_minutes"] not in (15, 30, 60):
        raise ShopError("slot_minutes must be 15, 30 or 60")
    try:
        for day, hours in config["hours"].items():
            if day not in "0123456" or len(day) != 1:
                raise ValueError(day)
            if hours and not time.fromisoformat(hours[0]) < time.fromisoformat(hours[1]):
                raise ValueError(hours)
        time.fromisoformat(config["quiet_hours"]["start"])
        time.fromisoformat(config["quiet_hours"]["end"])
        for closed in config["closed_dates"]:
            date.fromisoformat(closed)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ShopError("hours, quiet_hours or closed_dates are not in the expected format") from exc
    if config["transfer_number"]:
        config["transfer_number"] = normalize_phone(config["transfer_number"])
    for key in ("labor_rate", "tax_percent", "parts_markup_percent",
                "shop_supplies_percent", "shop_supplies_cap"):
        if cents(config[key], key) < 0:
            raise ShopError(f"{key} cannot be negative")
    if config["sms_transport"] not in ("dry-run", "twilio"):
        raise ShopError("sms_transport must be dry-run or twilio")
    if config["email_transport"] not in ("dry-run", "smtp"):
        raise ShopError("email_transport must be dry-run or smtp")
