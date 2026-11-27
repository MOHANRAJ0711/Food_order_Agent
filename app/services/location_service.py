"""Delivery areas: resolve what the customer said to a known locality, route it to
the nearest branch and enforce the delivery radius. Distances are straight-line
(haversine); travel time applies a road factor. A maps API could replace this
module later without changing its callers."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.data import salem, tamil_nadu
from app.models import Branch, Locality
from app.services.errors import NotFoundError, ValidationError

PINCODE_RE = re.compile(r"\b(\d{6})\b")
# Words that only name a city (or are address filler); they never identify an area on their own.
CITY_WORDS = {"chennai", "madras", "coimbatore", "covai", "kovai", "cbe", "salem", "tamil", "nadu", "tamilnadu", "tn",
              "india"}
FILLER_WORDS = {"road", "rd", "street", "st", "main", "cross", "near", "opp", "opposite", "flat", "no", "door",
                "house", "apartment", "apartments", "block", "floor", "colony", "layout", "extension",
                "the", "at", "in", "my", "area", "deliver", "to", "please", "is", "address", "east", "west",
                "north", "south", "new", "old"}


@dataclass
class Route:
    branch: Branch
    locality: Locality
    distance_km: float
    travel_minutes: int

    def to_dict(self) -> dict:
        return {
            "area": self.locality.name,
            "city": self.locality.city,
            "pincode": self.locality.pincode,
            "branch_id": self.branch.branch_id,
            "branch": self.branch.name,
            "branch_city": self.branch.city,
            "distance_km": round(self.distance_km, 1),
            "travel_minutes": self.travel_minutes,
            "radius_km": self.branch.radius_km,
        }


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _phrases(loc: Locality) -> list[list[str]]:
    names = [loc.name] + [a for a in (loc.aliases or "").split(",") if a.strip()]
    return [toks for toks in (_tokens(n) for n in names) if toks]


def _skeleton(word: str) -> str:
    """Sound-alike key: consonants only, doubles collapsed, common transcription swaps folded.
    "Velachery", "Villachery" and "Villa Cherry" all become "vlchry"."""
    w = word.lower().replace("th", "t").replace("dh", "d").replace("zh", "l").replace("w", "v").replace("ph", "f")
    w = re.sub(r"[aeiou0-9]", "", w)
    return re.sub(r"(.)\1+", r"\1", w)


EXACT, CLOSE, SOUND_ALIKE = 0, 1, 2  # matching strictness, tried in this order


def _similar(a: str, b: str, level: int = CLOSE) -> bool:
    if a == b:
        return True
    if level == EXACT:
        return False
    if level == SOUND_ALIKE and len(a) >= 6 and len(b) >= 6 and a[0] == b[0] and len(_skeleton(b)) >= 4             and _skeleton(a) == _skeleton(b):
        return True
    # Spelling variants ("thambaram"/"tambaram") start alike; "nagar" vs "tnagar" must not match.
    return len(a) >= 5 and len(b) >= 5 and a[0] == b[0] and SequenceMatcher(None, a, b).ratio() >= 0.85


def _contains(text_tokens: list[str], phrase: list[str], level: int = CLOSE) -> bool:
    """True if every token of `phrase` appears (fuzzily) in the text, or the phrase
    written without spaces appears as one text token ("tnagar", "kovaipudur")."""
    if len(phrase) > 1 and "".join(phrase) in text_tokens:  # exact only: "tnagar" must not match "nagar"
        return True
    return all(any(_similar(t, p, level) for t in text_tokens) for p in phrase)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    s = get_settings()
    minutes = math.ceil(distance_km * s.road_factor / s.avg_delivery_speed_kmph * 60)
    return max(s.min_travel_minutes, minutes)


def served_cities(db: Session) -> list[str]:
    return sorted({b.city for b in db.scalars(select(Branch).where(Branch.active.is_(True)))})


def _sample_areas(db: Session, city: str | None = None, limit: int = 6) -> list[str]:
    stmt = select(Locality).order_by(Locality.locality_id)
    if city:
        stmt = stmt.where(Locality.city == city)
    places = [loc.name for loc in db.scalars(stmt) if loc.kind in (None, "city_locality", "town")]
    return places[:limit]


@dataclass
class AreaMatch:
    """Where to deliver, plus what else the caller mentioned."""
    locality: Locality               # a city locality or town (a landmark is replaced by the place it stands in)
    landmark: str | None = None      # "Sona College of Technology"
    village: str | None = None       # village named alongside the town
    block: str | None = None


PLACE_KINDS = (None, "city_locality", "town")  # None = the older sample data (no kind)


def _strong_matches(localities: list[Locality], tokens: list[str]) -> dict[int, tuple[int, Locality]]:
    """Every locality whose full name / alias is in the text, with its phrase length. Exact spellings first,
    then close spellings ("Thambaram"), then sound-alikes ("Villachery"); a looser pass only runs if the
    stricter one found nothing, so "Sholinganallur" is never confused with "Singanallur"."""
    found: dict[int, tuple[int, Locality]] = {}
    for level in (EXACT, CLOSE, SOUND_ALIKE):
        for loc in localities:
            for phrase in _phrases(loc):
                if _contains(tokens, phrase, level):  # city words kept: "kovai pudur" is an area name
                    best = found.get(loc.locality_id, (0, loc))[0]
                    found[loc.locality_id] = (max(best, len(phrase)), loc)
        if found:
            break
    return found


def _top(matches: list[tuple[int, Locality]]) -> list[Locality]:
    if not matches:
        return []
    top = max(score for score, _ in matches)
    seen, out = set(), []
    for score, loc in matches:
        key = (loc.name, loc.block)  # same village name in two blocks = two different villages
        if score == top and key not in seen:
            seen.add(key)
            out.append(loc)
    return out


def resolve_area(db: Session, text: str) -> AreaMatch:
    """Understand an area / address / landmark / village the caller said."""
    raw = (text or "").strip()
    if not raw:
        raise ValidationError("Tell me the delivery area or pincode.", code="area_missing")
    localities = list(db.scalars(select(Locality)))
    by_name = {loc.name.lower(): loc for loc in localities if loc.kind in PLACE_KINDS}

    pin = PINCODE_RE.search(raw)
    if pin:
        match = next((loc for loc in localities if loc.pincode == pin.group(1) and loc.kind in PLACE_KINDS), None)
        if match:
            return AreaMatch(match)

    all_tokens = _tokens(raw)
    # Speech-to-text sometimes splits a place name in two ("Villa Cherry"): also try adjacent pairs joined.
    all_tokens += [a + b for a, b in zip(all_tokens, all_tokens[1:]) if len(a) >= 3 and len(b) >= 3]
    tokens = [t for t in all_tokens if t not in CITY_WORDS]
    mentioned_city = next((c for c in ("chennai", "coimbatore") if c in raw.lower()), None)
    if any(w in raw.lower() for w in ("covai", "kovai", "cbe")) and not mentioned_city:
        mentioned_city = "coimbatore"

    district = _named_other_district(all_tokens, explicit_only=True)
    if district:
        raise _outside_district(district)
    found = list(_strong_matches(localities, all_tokens).values())
    if not found:
        # Weak: the customer said part of an area name ("pudur").
        meaningful = [t for t in tokens if t not in FILLER_WORDS and not t.isdigit() and len(t) >= 3]
        if meaningful:
            found = [(1, loc) for loc in localities
                     if any(all(any(_similar(m, p) for p in phrase) for m in meaningful) for phrase in _phrases(loc))]
    if not found:
        district = _named_other_district(all_tokens)
        if district:
            raise _outside_district(district)
        raise ValidationError(
            "I couldn't find that area. Ask for a nearby well-known area, the nearest town or the pincode.",
            code="area_not_recognised", served_cities=served_cities(db), sample_areas=_sample_areas(db),
        )

    places = _top([m for m in found if m[1].kind in PLACE_KINDS])
    landmarks = _top([m for m in found if m[1].kind == "landmark"])
    villages = _top([m for m in found if m[1].kind == "village"])
    if mentioned_city and len(places) > 1:
        places = [p for p in places if p.city.lower() == mentioned_city] or places
    landmark = landmarks[0].name if len(landmarks) == 1 else None

    if len(places) > 1 and landmark and landmarks[0].parent:
        places = [p for p in places if p.name == landmarks[0].parent] or places
    if len(places) > 1:
        raise ValidationError("That could be more than one area. Ask which one they mean.", code="ambiguous_area",
                              candidates=[f"{p.name}, {p.city}" for p in places])
    village = next((v for v in villages if not places or v.name.lower() != places[0].name.lower()), None)
    if places:
        return AreaMatch(places[0], landmark=landmark, village=village.name if village else None,
                         block=village.block if village else None)
    if len(landmarks) == 1 and landmarks[0].parent and landmarks[0].parent.lower() in by_name:
        return AreaMatch(by_name[landmarks[0].parent.lower()], landmark=landmark)
    if len(landmarks) > 1:
        raise ValidationError("That could be more than one place. Ask which one they mean.", code="ambiguous_area",
                              candidates=[lm.name for lm in landmarks])
    if villages:
        names = sorted({v.name for v in villages})
        blocks = sorted({v.block for v in villages if v.block})
        towns = sorted({v.parent for v in villages if v.parent})
        raise ValidationError(
            f"{' / '.join(names)} is a village ({', '.join(blocks)} block). Ask which town it is nearest to "
            f"(for example {', '.join(towns)}), to check delivery and the time.",
            code="village_needs_town", village=names[0], blocks=blocks, suggested_towns=towns,
        )
    raise ValidationError("I couldn't find that area. Ask for a nearby well-known area or the pincode.",
                          code="area_not_recognised", served_cities=served_cities(db), sample_areas=_sample_areas(db))


def _other_district_index() -> dict[str, list[list[str]]]:
    index = {district: [_tokens(name) for name in names + [district]]
             for district, names in tamil_nadu.OTHER_DISTRICTS.items()}
    index["outside Tamil Nadu"] = [_tokens(name) for name in tamil_nadu.OUTSIDE_TAMIL_NADU]
    return index


_OTHER_DISTRICTS = None


def _named_other_district(tokens: list[str], explicit_only: bool = False) -> str | None:
    """The district (other than Salem) a place in the text belongs to. explicit_only: only when the district /
    big city itself is named ("Kolathur, Chennai"), so Salem's own Kolathur still wins on its own."""
    global _OTHER_DISTRICTS
    if _OTHER_DISTRICTS is None:
        _OTHER_DISTRICTS = _other_district_index()
    if "salem" in tokens or get_settings().delivery_area_rule != "district":
        return None  # only the Salem hotel limits delivery to its own district
    for district, phrases in _OTHER_DISTRICTS.items():
        candidates = [_tokens(district)] + ([_tokens(n) for n in tamil_nadu.OUTSIDE_TAMIL_NADU]
                                            if district == "outside Tamil Nadu" else [])
        for phrase in (candidates if explicit_only else phrases):
            if phrase and any(_contains(tokens, phrase, level) for level in (EXACT, CLOSE)):
                return district
    return None


def _outside_district(district: str) -> ValidationError:
    where = "outside Tamil Nadu" if district == "outside Tamil Nadu" else f"in {district} district"
    return ValidationError(
        f"That place is {where}. We deliver only within Salem district, so delivery is not available there. "
        "Apologise kindly; they can still collect a takeaway from our Five Roads, Salem shop.",
        code="outside_salem_district", district=district)


def resolve_locality(db: Session, text: str) -> Locality:
    """Find exactly one known delivery place in free text (an area, a pincode, a landmark or a full address)."""
    return resolve_area(db, text).locality


def nearest_branch(db: Session, lat: float, lng: float) -> tuple[Branch, float]:
    branches = list(db.scalars(select(Branch).where(Branch.active.is_(True))))
    if not branches:
        raise NotFoundError("No branch is currently active.", code="no_active_branch")
    return min(((b, haversine_km(b.lat, b.lng, lat, lng)) for b in branches), key=lambda pair: pair[1])


def route(db: Session, locality: Locality) -> Route:
    branch, distance = nearest_branch(db, locality.lat, locality.lng)
    radius = branch.radius_km or get_settings().delivery_radius_km
    in_district = get_settings().delivery_area_rule == "district" and locality.city == salem.DISTRICT
    if distance > radius and not in_district:
        raise ValidationError(
            f"{locality.name} is about {distance:.0f} km from our nearest kitchen ({branch.name}, {branch.city}); "
            f"we only deliver within {radius:.0f} km.",
            code="out_of_service_area",
            area=locality.name,
            nearest_branch=branch.name,
            nearest_branch_city=branch.city,
            distance_km=round(distance, 1),
            radius_km=radius,
        )
    return Route(branch=branch, locality=locality, distance_km=distance, travel_minutes=travel_minutes(distance))


def resolve_and_route(db: Session, text: str) -> Route:
    return route(db, resolve_locality(db, text))


def resolve_area_and_route(db: Session, text: str) -> tuple[AreaMatch, Route]:
    match = resolve_area(db, text)
    return match, route(db, match.locality)


def list_areas(db: Session, city: str | None = None) -> dict:
    stmt = select(Locality).order_by(Locality.city, Locality.name)
    if city:
        stmt = stmt.where(Locality.city.ilike(city.strip()))
    areas = []
    for loc in db.scalars(stmt):
        branch, distance = nearest_branch(db, loc.lat, loc.lng)
        areas.append({
            "area": loc.name, "city": loc.city, "pincode": loc.pincode,
            "branch": branch.name, "distance_km": round(distance, 1),
            "deliverable": distance <= (branch.radius_km or get_settings().delivery_radius_km),
        })
    return {"ok": True, "areas": areas, "count": len(areas)}
