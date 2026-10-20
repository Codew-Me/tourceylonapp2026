"""Hosted TourCeylon SOS API for Vercel — runs the incident RF model + tourist desk APIs."""

from __future__ import annotations

import base64
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from flask import Flask, jsonify, make_response, request

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "tour-ceylon-sos" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.classifier import model_available, resolve_incident_type  # noqa: E402
from app.services.guidance import GUIDANCE, HOTLINES, guidance_key  # noqa: E402

PLACES_PATH = Path(__file__).resolve().parent / "data" / "places.json"
COOKIE = "tc_sos_bag"
MAX_CONTACTS = 5

app = Flask(__name__)

_places = None
_memory: dict[str, dict] = {}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_places():
    global _places
    if _places is None:
        _places = json.loads(PLACES_PATH.read_text(encoding="utf-8"))
    return _places


def _haversine(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _nearest(lat, lng, items):
    best, best_d = None, None
    for it in items:
        d = _haversine(lat, lng, it["latitude"], it["longitude"])
        if best_d is None or d < best_d:
            best, best_d = it, d
    return best, best_d


def _entry(kind, name, number, distance_km, lat=None, lng=None):
    return {
        "kind": kind,
        "name": name,
        "number": number,
        "distance_km": round(float(distance_km), 2) if distance_km is not None else None,
        "latitude": lat,
        "longitude": lng,
    }


def _build_guidance(incident_type, lat, lng, station, dist, classification):
    places = _load_places()
    key = guidance_key(incident_type)
    g = GUIDANCE[key]
    police = _entry(
        "nearest_police",
        station["name"],
        station.get("telephone") or "119",
        dist,
        station["latitude"],
        station["longitude"],
    ) if station else None
    nearby = [police] if police else []
    if "tourism_police" in g["needs"]:
        tp, d = _nearest(lat, lng, [s for s in places["stations"] if s["kind"] == "tourism_police"])
        if tp and (not station or tp["id"] != station["id"]) and d <= 75:
            nearby.append(_entry("tourism_police", tp["name"], tp.get("telephone"), d, tp["latitude"], tp["longitude"]))
    if "hospital" in g["needs"]:
        h, d = _nearest(lat, lng, places["hospitals"])
        if h:
            nearby.append(_entry("nearest_hospital", h["name"], h.get("phone"), d, h["latitude"], h["longitude"]))
    return {
        "incident_type": key,
        "label": g["label"],
        "severity": g["severity"],
        "tip": g["tip"],
        "steps": g["steps"],
        "alert_sent_to": g["alert_to"],
        "nearest_police": police,
        "nearby_contacts": nearby,
        "hotlines": [{"kind": k, **HOTLINES[k]} for k in g["hotlines"]],
        "classification": classification,
    }


def _b64url_decode(raw: str) -> bytes:
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + pad)


def _tourist_from_auth():
    auth = request.headers.get("Authorization") or ""
    if not auth.startswith("Bearer "):
        return None
    token = auth[7:].strip()
    if token.startswith("hosted."):
        try:
            body = json.loads(_b64url_decode(token[7:]).decode("utf-8"))
        except Exception:
            return None
        email = (body.get("email") or "").strip().lower()
        if not email:
            return None
        return {
            "id": abs(hash(email)) % 10_000_000 or 1,
            "name": body.get("name") or "Traveller",
            "email": email,
            "phone": body.get("phone") or "",
            "nationality": body.get("nationality") or "",
            "passport": body.get("passport") or "",
            "language": body.get("language") or "en",
            "visa_type": body.get("visa_type"),
            "arrival_date": body.get("arrival_date"),
            "visa_expiry": body.get("visa_expiry"),
        }
    # Opaque local JWT tokens are not validated on Vercel; require hosted profile token.
    return None


def _empty_bag(email: str):
    return {
        "email": email,
        "incident": None,
        "contacts": [],
        "messages": {},
        "contact_seq": 1,
        "msg_seq": 1,
        "incident_seq": int(time.time()) % 1_000_000,
    }


def _read_bag(email: str):
    if email in _memory:
        return _memory[email]
    raw = request.cookies.get(COOKIE)
    if raw:
        try:
            data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
            if data.get("email") == email:
                _memory[email] = data
                return data
        except Exception:
            pass
    bag = _empty_bag(email)
    _memory[email] = bag
    return bag


def _write_bag(resp, bag):
    email = bag["email"]
    _memory[email] = bag
    # Keep cookie lean: drop long chat bodies beyond last 40 messages
    slim = {
        "email": email,
        "incident": bag.get("incident"),
        "contacts": bag.get("contacts") or [],
        "messages": {},
        "contact_seq": bag.get("contact_seq", 1),
        "msg_seq": bag.get("msg_seq", 1),
        "incident_seq": bag.get("incident_seq", 1),
    }
    for iid, msgs in (bag.get("messages") or {}).items():
        slim["messages"][str(iid)] = (msgs or [])[-40:]
    payload = base64.urlsafe_b64encode(json.dumps(slim, separators=(",", ":")).encode("utf-8")).decode("ascii")
    if len(payload) < 3500:
        resp.set_cookie(COOKIE, payload, max_age=60 * 60 * 24 * 7, path="/", samesite="Lax")
    return resp


def _json(data, status=200, bag=None):
    resp = make_response(jsonify(data), status)
    if bag is not None:
        _write_bag(resp, bag)
    return resp


def _require_tourist():
    t = _tourist_from_auth()
    if not t:
        return None, _json({"error": "Sign in from TourCeylon Home, then open SOS again."}, 401)
    return t, None


def _payload():
    if request.form:
        return request.form
    return request.get_json(silent=True) or {}


def _coords(data):
    try:
        lat, lng = float(data.get("latitude")), float(data.get("longitude"))
    except (TypeError, ValueError):
        return None, None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None, None
    return lat, lng


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _coarse(data):
    acc = _float((data or {}).get("accuracy"))
    return acc is not None and acc > 1000


def _normalize_phone(phone):
    if not phone:
        return None
    digits = "".join(ch for ch in str(phone) if ch.isdigit() or ch == "+")
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    elif digits.startswith("0") or not digits:
        return None
    if not digits.startswith("+"):
        digits = "+" + digits
    return digits if 9 <= len(digits) <= 16 else None


def _add_system_msg(bag, incident_id, body):
    bag.setdefault("messages", {})
    key = str(incident_id)
    bag["messages"].setdefault(key, [])
    bag["msg_seq"] = int(bag.get("msg_seq") or 1) + 1
    msg = {
        "id": bag["msg_seq"],
        "incident_id": incident_id,
        "sender_role": "system",
        "kind": "text",
        "body": body,
        "body_english": None,
        "media_url": None,
        "created_at": _now(),
    }
    bag["messages"][key].append(msg)
    return msg


def _add_tourist_msg(bag, incident_id, body, english=None):
    bag.setdefault("messages", {})
    key = str(incident_id)
    bag["messages"].setdefault(key, [])
    bag["msg_seq"] = int(bag.get("msg_seq") or 1) + 1
    msg = {
        "id": bag["msg_seq"],
        "incident_id": incident_id,
        "sender_role": "tourist",
        "kind": "text",
        "body": body,
        "body_english": english if english and english != body else None,
        "media_url": None,
        "created_at": _now(),
    }
    bag["messages"][key].append(msg)
    return msg


def _family_wa(incident, tourist, contacts, lat, lng):
    station = incident.get("station") or {}
    label = (incident.get("guidance") or {}).get("label", "Emergency")
    police = f"{station.get('name')} ({station.get('telephone') or '119'})" if station else "Sri Lanka Police (119)"
    link = f"https://maps.google.com/?q={lat:.6f},{lng:.6f}"
    words = (incident.get("message_original") or incident.get("message_english") or "").strip() or "SOS pressed. No written message."
    body = (
        f"SOS from {tourist['name']} in Sri Lanka\n"
        f"Message: {words}\n"
        f"Location: {link}\n"
        f"Emergency: {label}\n"
        f"Police alerted: {police}\n"
        f"Sri Lanka Police: 119."
    )
    recipients = []
    for c in contacts:
        recipients.append({
            "id": c["id"],
            "name": c["name"],
            "phone": c["phone"],
            "delivered": False,
            "error": "hosted-link",
            "whatsapp_link": f"https://wa.me/{c['phone'].lstrip('+')}?text={quote(body)}",
        })
    return {"recipients": recipients, "delivered": False, "message": body}


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "model_loaded": model_available(), "host": "vercel"})


@app.post("/api/auth/handoff")
def handoff():
    """Accept travel handoff when present; otherwise tell the UI to use the hosted profile token."""
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()
    if not token:
        return _json({"error": "Missing handoff token"}, 400)
    # Hosted travel app does not mint SOS JWTs; client falls back to hosted.* from tc-me.
    return _json({"error": "Use your TourCeylon profile on this site"}, 501)


@app.get("/api/auth/tourist/me")
def tourist_me():
    tourist, err = _require_tourist()
    if err:
        return err
    return _json({"tourist": tourist})


@app.patch("/api/auth/tourist/me")
def tourist_me_patch():
    tourist, err = _require_tourist()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    for key in ("visa_type", "arrival_date", "visa_expiry", "phone", "nationality", "passport", "language", "name"):
        if key in data and data[key] is not None:
            tourist[key] = data[key]
    return _json({"tourist": tourist})


@app.get("/api/family-contacts")
def list_contacts():
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    return _json({"contacts": bag.get("contacts") or [], "max": MAX_CONTACTS}, bag=bag)


@app.post("/api/family-contacts")
def add_contact():
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()[:120]
    phone = _normalize_phone(d.get("phone"))
    if not name:
        return _json({"error": "Name is required"}, 400)
    if not phone:
        return _json({"error": "Enter the WhatsApp number with country code, e.g. +44 7700 900123"}, 400)
    contacts = bag.get("contacts") or []
    if any(c["phone"] == phone for c in contacts):
        return _json({"error": "This number is already saved"}, 409)
    if len(contacts) >= MAX_CONTACTS:
        return _json({"error": f"You can save up to {MAX_CONTACTS} numbers"}, 400)
    bag["contact_seq"] = int(bag.get("contact_seq") or 1) + 1
    contact = {"id": bag["contact_seq"], "name": name, "phone": phone}
    contacts.append(contact)
    bag["contacts"] = contacts
    return _json({"contact": contact}, 201, bag=bag)


@app.delete("/api/family-contacts/<int:contact_id>")
def delete_contact(contact_id):
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    before = len(bag.get("contacts") or [])
    bag["contacts"] = [c for c in (bag.get("contacts") or []) if c["id"] != contact_id]
    if len(bag["contacts"]) == before:
        return _json({"error": "Not found"}, 404)
    return _json({"deleted": True}, bag=bag)


@app.post("/api/family-contacts/<int:contact_id>/send")
def send_contact(contact_id):
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    contact = next((c for c in (bag.get("contacts") or []) if c["id"] == contact_id), None)
    if not contact:
        return _json({"error": "Not found"}, 404)
    incident = bag.get("incident")
    if not incident or incident.get("status") not in ("open", "acknowledged", "responding"):
        return _json({"error": "Send SOS first. Then press Send and your message and location go to this family member."}, 400)
    data = request.get_json(silent=True) or {}
    lat, lng = _coords(data)
    if lat is None:
        lat = (incident.get("latest_location") or {}).get("latitude") or incident["start"]["latitude"]
        lng = (incident.get("latest_location") or {}).get("longitude") or incident["start"]["longitude"]
    elif _coarse(data):
        return _json({"error": "This location is only a city guess. Turn on precise location and press Send again."}, 400)
    result = _family_wa(incident, tourist, [contact], lat, lng)
    previous = {row["phone"]: row for row in (incident.get("family_alerts") or {}).get("recipients") or []}
    for row in result["recipients"]:
        previous[row["phone"]] = row
    incident["family_alerts"] = {
        "recipients": list(previous.values()),
        "delivered": False,
        "message": result["message"],
    }
    bag["incident"] = incident
    one = result["recipients"][0]
    return _json({"delivered": False, "whatsapp_link": one["whatsapp_link"], "family_alerts": incident["family_alerts"]}, bag=bag)


@app.get("/api/sos/current")
def sos_current():
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    inc = bag.get("incident")
    if inc and inc.get("status") not in ("open", "acknowledged", "responding"):
        inc = None
    return _json({"incident": inc}, bag=bag)


@app.post("/api/sos")
def create_sos():
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    data = _payload()
    lat, lng = _coords(data)
    if lat is None:
        return _json({"error": "Your location is needed to send SOS. Turn on location (GPS) and try again."}, 400)
    if _coarse(data):
        return _json({"error": "This location is only a city guess. Turn on precise location and try again."}, 400)

    message = (data.get("message") or "").strip()
    speech_original = (data.get("speech_original") or "").strip()
    english = message
    original = speech_original or message
    lang = (data.get("speech_language") or data.get("language") or tourist.get("language") or "en").lower()

    open_inc = bag.get("incident")
    if open_inc and open_inc.get("status") in ("open", "acknowledged", "responding"):
        if english:
            open_inc["message_original"] = " ".join(filter(None, [open_inc.get("message_original"), original])).strip()
            open_inc["message_english"] = " ".join(filter(None, [open_inc.get("message_english"), english])).strip()
            open_inc["original_language"] = lang[:8] or open_inc.get("original_language")
            decided, details = resolve_incident_type(english, open_inc.get("incident_type") or "other", english=True)
            if decided:
                places = _load_places()
                station, dist = _nearest(lat, lng, places["stations"])
                open_inc["incident_type"] = decided
                open_inc["classification"] = details
                open_inc["guidance"] = _build_guidance(decided, lat, lng, station, dist, details)
                open_inc["label"] = open_inc["guidance"]["label"]
            _add_tourist_msg(bag, open_inc["id"], original or english, english)
        if open_inc.get("tracking_active"):
            open_inc["latest_location"] = {
                "id": int(time.time()),
                "incident_id": open_inc["id"],
                "latitude": lat,
                "longitude": lng,
                "accuracy": _float(data.get("accuracy")),
                "recorded_at": _now(),
            }
        open_inc["updated_at"] = _now()
        bag["incident"] = open_inc
        return _json({"incident": open_inc, "created": False}, bag=bag)

    places = _load_places()
    station, dist = _nearest(lat, lng, places["stations"])
    if not station:
        return _json({"error": "No police stations configured"}, 503)

    decided, details = resolve_incident_type(english, "other", english=True)
    incident_type = decided or "other"
    guidance = _build_guidance(incident_type, lat, lng, station, dist, details)
    bag["incident_seq"] = int(bag.get("incident_seq") or int(time.time()) % 1_000_000) + 1
    iid = bag["incident_seq"]
    incident = {
        "id": iid,
        "incident_type": incident_type,
        "label": guidance["label"],
        "status": "open",
        "message_original": original or None,
        "message_english": english or None,
        "original_language": lang[:8] or "en",
        "classification": details,
        "guidance": guidance,
        "start": {"latitude": lat, "longitude": lng},
        "latest_location": {
            "id": 1,
            "incident_id": iid,
            "latitude": lat,
            "longitude": lng,
            "accuracy": _float(data.get("accuracy")),
            "recorded_at": _now(),
        },
        "distance_km": round(dist, 2),
        "tracking_active": True,
        "tracking_events": [{"active": True, "at": _now(), "by": "sos"}],
        "station": {
            "id": station["id"],
            "name": station["name"],
            "kind": station["kind"],
            "telephone": station.get("telephone"),
            "latitude": station["latitude"],
            "longitude": station["longitude"],
        },
        "created_at": _now(),
        "updated_at": _now(),
        "family_alerts": {"recipients": [], "delivered": False},
    }
    contacts = bag.get("contacts") or []
    if contacts:
        incident["family_alerts"] = _family_wa(incident, tourist, contacts, lat, lng)
    bag["incident"] = incident
    bag["messages"][str(iid)] = []
    _add_system_msg(bag, iid, f"🚨 SOS — {guidance['label']}. Nearest station: {station['name']}.")
    if original or english:
        _add_tourist_msg(bag, iid, original or english, english)
    _add_system_msg(
        bag,
        iid,
        "Hosted SOS desk: the Random Forest model classified this case and showed your tip. "
        "Live police chat needs the full SOS server; emergency numbers still work.",
    )
    return _json({"incident": incident, "created": True}, 201, bag=bag)


@app.post("/api/sos/<int:incident_id>/location")
def sos_location(incident_id):
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    inc = bag.get("incident")
    if not inc or inc.get("id") != incident_id:
        return _json({"error": "Not found"}, 404)
    if not inc.get("tracking_active") or inc.get("status") not in ("open", "acknowledged", "responding"):
        return _json({"error": "Live location sharing is off for this case", "tracking_active": False}, 409)
    data = request.get_json(silent=True) or {}
    lat, lng = _coords(data)
    if lat is None:
        return _json({"error": "latitude and longitude required"}, 400)
    if _coarse(data):
        return _json({"ignored": "coarse"}, 202)
    ping = {
        "id": int(time.time()),
        "incident_id": incident_id,
        "latitude": lat,
        "longitude": lng,
        "accuracy": _float(data.get("accuracy")),
        "recorded_at": _now(),
    }
    inc["latest_location"] = ping
    bag["incident"] = inc
    return _json({"ping": ping}, 201, bag=bag)


@app.post("/api/sos/<int:incident_id>/tracking")
def sos_tracking(incident_id):
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    inc = bag.get("incident")
    if not inc or inc.get("id") != incident_id:
        return _json({"error": "Not found"}, 404)
    if inc.get("status") not in ("open", "acknowledged", "responding"):
        return _json({"error": "This case is closed", "tracking_active": False}, 409)
    active = bool((request.get_json(silent=True) or {}).get("active"))
    if active != bool(inc.get("tracking_active")):
        inc["tracking_active"] = active
        inc["tracking_events"] = (inc.get("tracking_events") or []) + [
            {"active": active, "at": _now(), "by": "tourist"}
        ]
        _add_system_msg(
            bag,
            incident_id,
            "📍 Tourist turned live location ON again." if active
            else "📍 Tourist turned OFF live location. The map shows the last known position.",
        )
        bag["incident"] = inc
    return _json({"tracking_active": inc["tracking_active"]}, bag=bag)


@app.get("/api/incidents/<int:incident_id>/messages")
def list_messages(incident_id):
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    since = request.args.get("since_id")
    msgs = list((bag.get("messages") or {}).get(str(incident_id)) or [])
    if since:
        try:
            sid = int(since)
            msgs = [m for m in msgs if m["id"] > sid]
        except ValueError:
            pass
    return _json({"messages": msgs}, bag=bag)


@app.post("/api/incidents/<int:incident_id>/messages")
def post_message(incident_id):
    tourist, err = _require_tourist()
    if err:
        return err
    bag = _read_bag(tourist["email"])
    inc = bag.get("incident")
    if not inc or inc.get("id") != incident_id:
        return _json({"error": "Not found"}, 404)
    data = _payload()
    kind = (data.get("kind") or "text").strip()
    body = (data.get("body") or "").strip()
    if kind != "text":
        return _json({"error": "Photos and voice notes need the full SOS server. Type your update instead."}, 400)
    if not body:
        return _json({"error": "Empty message"}, 400)
    msg = _add_tourist_msg(bag, incident_id, body)
    decided, details = resolve_incident_type(body, inc.get("incident_type") or "other", english=True)
    if decided and details and details.get("is_confident"):
        places = _load_places()
        station = inc.get("station")
        lat = inc["start"]["latitude"]
        lng = inc["start"]["longitude"]
        dist = inc.get("distance_km")
        if station:
            station_row = next((s for s in places["stations"] if s["id"] == station.get("id")), station)
            dist = dist if dist is not None else _haversine(lat, lng, station_row["latitude"], station_row["longitude"])
            inc["incident_type"] = decided
            inc["classification"] = details
            inc["guidance"] = _build_guidance(decided, lat, lng, station_row, dist, details)
            inc["label"] = inc["guidance"]["label"]
            bag["incident"] = inc
    return _json({"message": msg, "incident": bag.get("incident")}, 201, bag=bag)


@app.post("/api/speech/to-english")
def speech_to_english():
    tourist, err = _require_tourist()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return _json({"error": "Nothing to transcribe"}, 400)
    text = text[:2000]
    lang = (data.get("language") or "auto").lower()[:12]
    if lang.startswith("en") or sum(c.isascii() for c in text) / max(len(text), 1) > 0.9:
        return _json({"english": text, "original": text, "language": "en", "translated": True})
    return _json({"error": "Could not write that in English. Try again, or type in English."}, 503)


# Vercel Python looks for `app` (WSGI).
