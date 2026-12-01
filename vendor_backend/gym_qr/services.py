"""QR check-in rules. The member's phone talks to the public endpoints in
views.py (no sign-in); the front desk uses the staff endpoints."""

import hashlib
import math
import re
from datetime import timedelta

from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from gym_accounts.api import ApiError, check_rate, note_attempt, require_active_licence
from gym_core import rules as R
from gym_core import services as CS
from gym_core.models import CheckIn, GymSettings, Member, ShortLink

from .models import MemberPhone, QrConfig, QrEvent

LINK_SALT = "fitdesk-qr-phone-link"
LINK_DAYS = 7
KIND_PHONE = "p"                     # ShortLink kind: /p/<code>
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{20,80}$")


# --- helpers -----------------------------------------------------------------------------------

def device_hash(device_id):
    d = str(device_id or "")
    if not DEVICE_RE.match(d):
        raise ApiError(400, "bad_device", "Please reload the page and scan again.")
    return hashlib.sha256(d.encode()).hexdigest()


def clean_label(label):
    return re.sub(r"[^\w .·()/+-]", "", str(label or ""))[:80] or "Phone"


def first_name(member):
    return (member.name or "").split(" ")[0].title() or "there"


def config_for_token(token):
    cfg = QrConfig.objects.select_related("client").filter(token=str(token or "")[:16]).first()
    if cfg is None:
        raise ApiError(404, "qr_unknown", "This QR code isn't in use any more. Please ask the front desk.")
    if not cfg.enabled:
        raise ApiError(403, "qr_off", "QR check-in is switched off at this gym. Please check in at the front desk.")
    try:
        require_active_licence(cfg.client)
    except ApiError:
        raise ApiError(403, "qr_unavailable", "QR check-in isn't available right now. Please check in at the front desk.")
    return cfg


def distance_m(lat1, lng1, lat2, lng2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def check_location(cfg, lat, lng):
    if not cfg.geo_required or cfg.geo_lat is None or cfg.geo_lng is None:
        return
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        raise ApiError(400, "need_location", "This gym checks you in only at the gym. Please allow location and scan again.")
    d = distance_m(lat, lng, float(cfg.geo_lat), float(cfg.geo_lng))
    if d > cfg.geo_radius_m + 50:                       # 50 m slack for phone GPS
        raise ApiError(403, "too_far", "You seem to be away from the gym. Scan the QR when you're at the gym.",
                       distance_m=round(d))


def event(cfg, member, kind, detail=""):
    QrEvent.objects.create(client=cfg.client, member=member, kind=kind, detail=detail[:160],
                           local_date=CS.today_for(cfg.client))


# --- what the member's phone sees ------------------------------------------------------------------

def member_card(member, on, checkin=None):
    st = CS.membership_state(member, on)
    m = st["membership"]
    dues = CS.dues_for(member)
    s = GymSettings.for_client(member.client)
    out = {"name": first_name(member), "full_name": member.name, "code": member.code, "state": st["state"],
           "plan": m.plan.name if m else None, "days_left": st["days_left"] if st["state"] == "active" else None,
           "end_date": m.end_date.isoformat() if m else None, "dues": str(dues),
           "visits_this_month": member.checkins.filter(local_date__gte=on.replace(day=1)).count(),
           "at": checkin.checked_in_at.isoformat() if checkin else None, "pay": None}
    if s.upi_id:
        if dues > 0:
            out["pay"] = {"label": f"Pay {R.rupees(dues)} due", "amount": str(dues),
                          "upi": R.upi_link(s.upi_id, s.upi_payee_name or s.gym_name, dues, f"{member.code} dues")}
        elif st["state"] in ("expired", "no_plan") and m:
            fee = R.money(m.plan.fee - m.plan.fee * m.plan.discount_percent / 100)
            out["pay"] = {"label": f"Renew {m.plan.name}", "amount": str(fee),
                          "upi": R.upi_link(s.upi_id, s.upi_payee_name or s.gym_name, fee, f"{member.code} renewal")}
    return out


def qr_check_in(cfg, member, at=None):
    """Check a member in from a QR scan. Returns (state, CheckIn|None)."""
    client = cfg.client
    on = CS.today_for(client)
    existing = CheckIn.objects.filter(client=client, member=member, local_date=on).first()
    if existing:
        event(cfg, member, QrEvent.ALREADY)
        return "already", existing
    st = CS.membership_state(member, on)
    reason = ""
    if st["state"] != "active":
        words = {"frozen": "membership frozen", "expired": "membership ended", "upcoming": "membership not started",
                 "no_plan": "no membership"}[st["state"]]
        if cfg.expired_policy == QrConfig.POLICY_BLOCK:
            event(cfg, member, QrEvent.BLOCKED, words)
            return "blocked", None
        reason = f"QR scan: {words}"
    try:
        with transaction.atomic():
            c = CheckIn.objects.create(client=client, member=member, membership=st["membership"], local_date=on,
                                       checked_in_at=at or timezone.now(), source="qr", override_reason=reason)
    except IntegrityError:
        return "already", CheckIn.objects.get(client=client, member=member, local_date=on)
    event(cfg, member, QrEvent.FLAGGED if reason else QrEvent.CHECKED_IN, reason)
    return ("flagged" if reason else "checked_in"), c


def _result(cfg, member, state, checkin=None):
    on = CS.today_for(cfg.client)
    if (state == "already" and checkin and checkin.source == "qr" and not checkin.override_reason
            and checkin.checked_in_at >= timezone.now() - timedelta(minutes=15)):
        state = "checked_in"            # e.g. the desk just approved this phone: show the welcome, not "already"
    return {"state": state, "member": member_card(member, on, checkin), "gym": cfg.client.gym_name}


def _phones(cfg, dh, status):
    return list(MemberPhone.objects.select_related("member").filter(client=cfg.client, device_hash=dh, status=status,
                                                                    member__is_archived=False))


def scan(token, data):
    """The phone opened the QR page: check in if this phone is known."""
    cfg = config_for_token(token)
    dh = device_hash(data.get("device"))
    approved = _phones(cfg, dh, MemberPhone.APPROVED)
    if not approved:
        pending = _phones(cfg, dh, MemberPhone.PENDING)
        if pending:
            p = pending[0]
            return {"state": "pending", "member": {"name": first_name(p.member), "code": p.member.code},
                    "gym": cfg.client.gym_name}
        return {"state": "need_phone", "gym": cfg.client.gym_name}
    if len(approved) > 1 and not data.get("member"):
        return {"state": "choose", "gym": cfg.client.gym_name,
                "people": [{"id": str(p.member_id), "name": p.member.name} for p in approved]}
    phone = next((p for p in approved if str(p.member_id) == str(data.get("member"))), approved[0])
    check_location(cfg, data.get("lat"), data.get("lng"))
    state, c = qr_check_in(cfg, phone.member)
    MemberPhone.objects.filter(pk=phone.pk).update(last_used_at=timezone.now())
    out = _result(cfg, phone.member, state, c)
    out["others"] = len(approved) > 1
    return out


def identify(token, data, ip):
    """First scan on a new phone: the member types their mobile number."""
    cfg = config_for_token(token)
    dh = device_hash(data.get("device"))
    key = f"{cfg.client_id}:{ip}"
    check_rate("qr_identify", key)
    digits = "".join(ch for ch in str(data.get("phone") or "") if ch.isdigit())
    if len(digits) < 10:
        raise ApiError(400, "bad_phone", "Type your 10-digit mobile number.")
    hits = list(Member.objects.filter(client=cfg.client, is_archived=False, phone__endswith=digits[-10:])[:2])
    if len(hits) != 1:
        note_attempt("qr_identify", key, False)
        raise ApiError(404, "member_not_found", "We couldn't find this number at the gym. Please check it, or ask the front desk.")
    member = hits[0]
    note_attempt("qr_identify", key, True)
    phone, created = MemberPhone.objects.get_or_create(
        client=cfg.client, device_hash=dh, member=member,
        defaults={"label": clean_label(data.get("label")), "status": MemberPhone.PENDING})
    if phone.status in (MemberPhone.REJECTED, MemberPhone.REMOVED):
        phone.status, phone.decided_at, phone.decided_by = MemberPhone.PENDING, None, None
    if phone.status == MemberPhone.APPROVED:
        return scan(token, {**data, "member": str(member.id)})
    if not cfg.require_approval:
        phone.status, phone.decided_at = MemberPhone.APPROVED, timezone.now()
        phone.save()
        return scan(token, {**data, "member": str(member.id)})
    phone.pending_scan_at = timezone.now()
    phone.label = clean_label(data.get("label"))
    phone.save()
    event(cfg, member, QrEvent.PENDING, phone.label)
    return {"state": "pending", "member": {"name": first_name(member), "code": member.code}, "gym": cfg.client.gym_name}


def link_phone(token, data):
    """The member opened the 'Link your phone' WhatsApp link on their phone."""
    cfg = config_for_token(token)
    dh = device_hash(data.get("device"))
    code = str(data.get("code") or "")[:12]
    sl = ShortLink.objects.filter(code=code, kind=KIND_PHONE, client=cfg.client).first()
    if sl is None:
        raise ApiError(404, "link_unknown", "This link isn't valid. Ask the gym to send it again.")
    try:
        info = signing.loads(sl.token, salt=LINK_SALT, max_age=LINK_DAYS * 86400)
    except signing.BadSignature:
        raise ApiError(410, "link_expired", "This link has expired. Ask the gym to send a new one.")
    member = Member.objects.filter(client=cfg.client, pk=info.get("m"), is_archived=False).first()
    if member is None:
        raise ApiError(404, "member_not_found", "This member isn't at the gym any more.")
    used = MemberPhone.objects.filter(client=cfg.client, link_code=code).exclude(device_hash=dh).exists()
    if used:
        raise ApiError(410, "link_used", "This link was already used on another phone. Ask the gym to send a new one.")
    phone, _ = MemberPhone.objects.get_or_create(client=cfg.client, device_hash=dh, member=member,
                                                 defaults={"label": clean_label(data.get("label"))})
    phone.status, phone.via, phone.link_code, phone.decided_at = MemberPhone.APPROVED, MemberPhone.VIA_LINK, code, timezone.now()
    phone.save()
    return {"state": "linked", "member": {"name": first_name(member), "code": member.code}, "gym": cfg.client.gym_name}


# --- front desk ------------------------------------------------------------------------------------

def phone_json(p):
    return {"id": str(p.id), "member": {"id": str(p.member_id), "name": p.member.name, "code": p.member.code},
            "label": p.label, "status": p.status, "via": p.via, "created_at": p.created_at.isoformat(),
            "pending_scan_at": p.pending_scan_at.isoformat() if p.pending_scan_at else None,
            "last_used_at": p.last_used_at.isoformat() if p.last_used_at else None,
            "decided_by": p.decided_by.name if p.decided_by_id else None}


def config_json(cfg, base):
    return {"enabled": cfg.enabled, "url": f"{base}/c/{cfg.token}", "expired_policy": cfg.expired_policy,
            "require_approval": cfg.require_approval, "geo_required": cfg.geo_required,
            "geo_set": cfg.geo_lat is not None, "geo_radius_m": cfg.geo_radius_m,
            "linked_phones": MemberPhone.objects.filter(client=cfg.client, status=MemberPhone.APPROVED).count(),
            "pending_phones": MemberPhone.objects.filter(client=cfg.client, status=MemberPhone.PENDING).count()}


def update_config(request, data):
    cfg = QrConfig.for_client(request.client)
    for f in ("enabled", "require_approval", "geo_required"):
        if f in data:
            setattr(cfg, f, bool(data[f]))
    if "expired_policy" in data:
        if data["expired_policy"] not in (QrConfig.POLICY_FLAG, QrConfig.POLICY_BLOCK):
            raise ApiError(400, "bad_policy", "Choose flag or block.")
        cfg.expired_policy = data["expired_policy"]
    if "geo_radius_m" in data:
        try:
            cfg.geo_radius_m = max(50, min(2000, int(data["geo_radius_m"])))
        except (TypeError, ValueError):
            raise ApiError(400, "bad_radius", "Distance must be a number of metres.")
    if data.get("lat") is not None and data.get("lng") is not None:
        try:
            lat, lng = float(data["lat"]), float(data["lng"])
            assert -90 <= lat <= 90 and -180 <= lng <= 180
        except (TypeError, ValueError, AssertionError):
            raise ApiError(400, "bad_location", "Couldn't read this device's location.")
        cfg.geo_lat, cfg.geo_lng = round(lat, 6), round(lng, 6)
    if cfg.geo_required and cfg.geo_lat is None:
        raise ApiError(400, "location_not_set", "Set the gym's location first: open this on a phone or PC at the gym and tap 'Use this device's location'.")
    cfg.save()
    CS.log(request, "qr_settings_changed", "QR check-in", enabled=cfg.enabled, policy=cfg.expired_policy)
    return cfg


def new_qr(request):
    cfg = QrConfig.for_client(request.client)
    from .models import new_token
    cfg.token = new_token()
    cfg.save(update_fields=["token", "updated_at"])
    CS.log(request, "qr_code_changed", "QR check-in")
    return cfg


def desk(request):
    client, on = request.client, CS.today_for(request.client)
    members = CS.scoped_members(request.staff, "attendance")
    pending = (MemberPhone.objects.select_related("member").filter(client=client, status=MemberPhone.PENDING, member__in=members)
               .order_by("-pending_scan_at")[:20])
    flags = (QrEvent.objects.select_related("member").filter(client=client, local_date=on, member__in=members,
                                                            kind__in=[QrEvent.FLAGGED, QrEvent.BLOCKED])[:30])
    by_source = dict(CheckIn.objects.filter(client=client, local_date=on, member__in=members)
                     .values_list("source").annotate(n=Count("id")).values_list("source", "n"))
    hour_ago = CheckIn.objects.filter(client=client, local_date=on, member__in=members,
                                      checked_in_at__gte=timezone.now() - timedelta(hours=1)).count()
    cfg = QrConfig.objects.filter(client=client).first()
    return {"enabled": bool(cfg and cfg.enabled), "pending": [phone_json(p) for p in pending],
            "flags": [{"member": {"id": str(e.member_id), "name": e.member.name, "code": e.member.code} if e.member_id else None,
                       "kind": e.kind, "detail": e.detail, "at": e.created_at.isoformat()} for e in flags],
            "by_source": by_source, "last_hour": hour_ago}


def decide(request, phone, approve):
    if phone.status != MemberPhone.PENDING:
        raise ApiError(400, "not_pending", "This phone was already dealt with.")
    phone.status = MemberPhone.APPROVED if approve else MemberPhone.REJECTED
    phone.decided_at, phone.decided_by = timezone.now(), request.staff
    scan_at, phone.pending_scan_at = phone.pending_scan_at, None
    phone.save()
    CS.log(request, "qr_phone_approved" if approve else "qr_phone_rejected", phone.member.name, phone=phone.label)
    checked = None
    if approve and scan_at:
        cfg = QrConfig.for_client(request.client)
        tz_today = CS.today_for(request.client)
        if timezone.localtime(scan_at, CS.ZoneInfo(CS.GymProfile.for_client(request.client).time_zone or "Asia/Kolkata")).date() == tz_today:
            state, c = qr_check_in(cfg, phone.member, at=scan_at)
            checked = state
    return phone, checked


def remove_phone(request, phone):
    phone.status, phone.decided_at, phone.decided_by = MemberPhone.REMOVED, timezone.now(), request.staff
    phone.save()
    CS.log(request, "qr_phone_removed", phone.member.name, phone=phone.label)
    return phone


def link_message(request, member):
    """WhatsApp message with a one-time link that links the member's phone."""
    cfg = QrConfig.for_client(request.client)
    if not cfg.enabled:
        raise ApiError(400, "qr_off", "Switch on QR check-in in Settings first.")
    n = MemberPhone.objects.filter(member=member, via=MemberPhone.VIA_LINK).count()
    token = signing.dumps({"c": request.client.id, "m": str(member.id)}, salt=LINK_SALT, compress=True)
    sl = ShortLink.make(KIND_PHONE, request.client, f"{member.id}:{n}:{timezone.now().date()}", token)
    url = f"{CS.public_base(request)}/p/{sl.code}"
    gym = GymSettings.for_client(request.client).gym_name
    text = (f"Hi {first_name(member)}, set up QR check-in at {gym}: tap this link once on your phone.\n{url}\n\n"
            f"After that, just scan the QR code at the gym to check in. The link works for {LINK_DAYS} days.")
    CS.log(request, "qr_link_sent", member.name)
    return {"url": url, "text": text, "whatsapp": R.whatsapp_link(member.phone, text)}
