"""PIN code validation. Never guesses: a PIN is only "verified" when the owner's data maps it to the area the
caller gave. A 636 prefix proves nothing (Salem District also has 637xxx PINs, and other districts use 636)."""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.data import salem
from app.models import Locality

PIN_RE = re.compile(r"^[1-9][0-9]{5}$")


def normalise(pin) -> str:
    return re.sub(r"\D", "", str(pin or ""))


def known_pins(db: Session) -> dict[str, set[str]]:
    """PIN -> lower-case area names, from the owner's tables (localities, towns, landmarks' areas)."""
    table: dict[str, set[str]] = {pin: {n.lower() for n in names} for pin, names in salem.CITY_PINCODES.items()}
    for loc in db.scalars(select(Locality).where(Locality.pincode != "")):
        table.setdefault(loc.pincode, set()).add(loc.name.lower())
    return table


def is_city_pin(pin: str) -> bool:
    return pin in salem.CITY_PINCODES


def validate(db: Session, pin, area: str | None = None, town: str | None = None) -> dict:
    """Check a PIN the caller said against the area/town they gave.
    status: verified | pin_mismatch | unverified_pin | invalid_pin."""
    value = normalise(pin)
    if not PIN_RE.match(value):
        return {"status": "invalid_pin", "pincode": value,
                "message": "A PIN code has 6 digits. Ask the caller to say it again."}
    table = known_pins(db)
    names = table.get(value)
    wanted = {n.lower() for n in (area, town) if n}
    if names is None:
        return {"status": "unverified_pin", "pincode": value,
                "message": "This PIN isn't in our Salem list, so it can't be verified. Read it back and ask the "
                           "caller to confirm it; never say it is correct."}
    if wanted and not (wanted & names):
        return {"status": "pin_mismatch", "pincode": value, "pin_areas": sorted(n.title() for n in names),
                "message": f"PIN {value} belongs to {', '.join(sorted(n.title() for n in names))}, not "
                           f"{' / '.join(sorted(w.title() for w in wanted))}. Ask the caller which is right."}
    return {"status": "verified", "pincode": value, "salem_city": is_city_pin(value)}
