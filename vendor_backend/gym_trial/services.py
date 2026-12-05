"""Free trial rules."""

import base64
import json
import os
from datetime import timedelta

from django.core import signing
from django.core.mail import mail_admins
from django.db import transaction
from django.utils import timezone

from gym_accounts.api import ApiError, check_rate, note_attempt
from gym_accounts.models import GymProfile, OwnerSetupCode
from licensing.models import AuditLog, Client, License, Plan

from .models import EXTEND_DAYS, KEEP_DAYS, SIZES, TRIAL_DAYS, TrialRequest

SETUP_SALT = "fitdesk-trial-setup-link"
KIND_SETUP = "s"                     # ShortLink kind: /s/<code>
CRESTLINE_WHATSAPP = "918484074959"


def today():
    from zoneinfo import ZoneInfo
    return timezone.localdate(timezone=ZoneInfo("Asia/Kolkata"))


def base_url():
    return os.environ.get("PUBLIC_BASE_URL", "").rstrip("/") or "https://fitdesk.crestlinetechnologies.in"


def _text(data, key, n, label, required=True):
    v = " ".join(str(data.get(key) or "").split())[:n]
    if required and not v:
        raise ApiError(400, f"bad_{key}", f"Enter {label}.")
    return v


# --- the owner asks for a trial --------------------------------------------------------------------

def submit(data, ip):
    from gym_accounts.services import clean_phone
    key = f"ip:{ip}"
    check_rate("trial_request", key)
    gym = _text(data, "gym_name", 200, "your gym's name")
    owner = _text(data, "owner_name", 150, "your name")
    city = _text(data, "city", 100, "your city")
    phone = clean_phone(data.get("phone"))
    size = str(data.get("size") or "")
    if size and size not in dict(SIZES):
        size = ""
    existing = TrialRequest.objects.filter(phone=phone, status=TrialRequest.WAITING).first()
    if existing:
        return existing, False
    live = TrialRequest.objects.filter(phone=phone, status=TrialRequest.APPROVED, data_deleted_at__isnull=True,
                                       converted_at__isnull=True).first()
    if live:
        raise ApiError(409, "trial_exists", "This mobile number already has a FitDesk trial. Sign in, or WhatsApp us at 84840 74959.")
    note_attempt("trial_request", key, False)            # counts towards the per-IP limit
    req = TrialRequest.objects.create(gym_name=gym, owner_name=owner, phone=phone, city=city,
                                      address=_text(data, "address", 300, "", required=False), size=size,
                                      current_software=_text(data, "current_software", 120, "", required=False),
                                      ip=(ip or "")[:64])
    mail_admins(f"New FitDesk trial request: {gym}",
                f"{owner} ({phone}) asked for a free trial for {gym}, {city}.\n"
                f"Members: {req.size_label or '-'} · Uses now: {req.current_software or '-'}\n\n"
                f"Approve or decline: {base_url()}/control/trials/", fail_silently=True)
    return req, True


# --- Crestline decides -------------------------------------------------------------------------------

def trial_plan():
    return (Plan.objects.filter(plan_id="premium", status=Plan.STATUS_ACTIVE).first()
            or Plan.objects.filter(status=Plan.STATUS_ACTIVE).order_by("-price").first())


def approve(req, by):
    if req.status != TrialRequest.WAITING:
        raise ValueError("This request was already dealt with.")
    with transaction.atomic():
        c = Client.objects.create(gym_name=req.gym_name, owner_name=req.owner_name, phone=req.phone, city=req.city,
                                  notes=f"Free trial from the sign-in page ({timezone.localdate():%d %b %Y}). "
                                        f"{('Address: ' + req.address + '. ') if req.address else ''}"
                                        f"{('Uses now: ' + req.current_software + '.') if req.current_software else ''}")
        lic = License.objects.create(client=c, plan=trial_plan(), max_devices=1,
                                     expiry_date=today() + timedelta(days=TRIAL_DAYS))
        GymProfile.for_client(c)
        from gym_core.models import GymSettings
        s = GymSettings.for_client(c)
        if req.address and not s.address:
            s.address = req.address[:300]
            s.save(update_fields=["address"])
        _, code = OwnerSetupCode.issue(c, created_by=f"trial:{by}")
        req.status, req.client, req.decided_at, req.decided_by = TrialRequest.APPROVED, c, timezone.now(), by[:150]
        req.save()
        AuditLog.record("trial_approved", license=lic, client=c, by="control_panel", user=by,
                        trial_request=req.id, ends=lic.expiry_date.isoformat())
    return c, lic, code


def decline(req, by):
    if req.status != TrialRequest.WAITING:
        raise ValueError("This request was already dealt with.")
    req.status, req.decided_at, req.decided_by = TrialRequest.DECLINED, timezone.now(), by[:150]
    req.save()


def extend(req, by, days=EXTEND_DAYS):
    lic = _licence(req)
    old = lic.expiry_date
    lic.expiry_date = max(old, today()) + timedelta(days=days)
    lic.save(update_fields=["expiry_date"])
    req.extended_days += days
    req.deletion_notified_at = None
    req.save(update_fields=["extended_days", "deletion_notified_at"])
    AuditLog.record("trial_extended", license=lic, client=req.client, by="control_panel", user=by, days=days,
                    old_expiry=old.isoformat(), new_expiry=lic.expiry_date.isoformat())
    return lic


def delete_data(req, by):
    from gym_import.importer import wipe_gym
    if req.client_id is None or req.converted_at or req.data_deleted_at:
        raise ValueError("Nothing to delete for this trial.")
    c = req.client
    name, cid = c.gym_name, c.id
    AuditLog.record("trial_data_deleted", by="control_panel", user=by, gym=name, client_id=cid, trial_request=req.id)
    with transaction.atomic():
        req.data_deleted_at = timezone.now()
        req.client = None
        req.save(update_fields=["data_deleted_at", "client"])
        wipe_gym(c)
    return name


def mark_converted(client, by=""):
    """Called when Crestline records a payment for (or renews) a trial gym."""
    req = TrialRequest.objects.filter(client=client, converted_at__isnull=True).first()
    if req is None:
        return None
    req.converted_at = timezone.now()
    req.save(update_fields=["converted_at"])
    AuditLog.record("trial_converted", client=client, by="control_panel", user=by, trial_request=req.id)
    return req


def _licence(req):
    lic = req.client.current_license if req.client_id else None
    if lic is None:
        raise ValueError("This trial has no gym or licence any more.")
    return lic


# --- what the gym's app needs ---------------------------------------------------------------------

def live_trial(client):
    return TrialRequest.objects.filter(client=client, converted_at__isnull=True, data_deleted_at__isnull=True).first()


def buy_link(gym_name):
    import urllib.parse
    return f"https://wa.me/{CRESTLINE_WHATSAPP}?text=" + urllib.parse.quote(
        f"Hi Crestline, I'd like to buy FitDesk Pro for {gym_name}.")


def trial_info(client):
    """For the in-app banner (None when the gym isn't on a trial)."""
    req = live_trial(client)
    if req is None:
        return None
    lic = client.current_license
    if lic is None:
        return None
    from gym_core.models import Member
    return {"ends": lic.expiry_date.isoformat(), "days_left": max(0, (lic.expiry_date - today()).days),
            "member_limit": req.member_limit,
            "members": Member.objects.filter(client=client, is_archived=False).count(),
            "buy": buy_link(client.gym_name)}


def ended_trial(client):
    """For the 'Your free trial has ended' screen."""
    req = live_trial(client)
    lic = client.current_license if req else None
    if lic is None:
        return None
    return {"ended": lic.expiry_date.isoformat(),
            "keep_until": (lic.expiry_date + timedelta(days=KEEP_DAYS)).isoformat(),
            "buy": buy_link(client.gym_name)}


def check_member_limit(client):
    req = live_trial(client)
    if req is None:
        return
    from gym_core.models import Member
    if Member.objects.filter(client=client, is_archived=False).count() >= req.member_limit:
        raise ApiError(403, "trial_member_limit",
                       f"The free trial allows up to {req.member_limit} members. Buy FitDesk Pro to add more.",
                       buy=buy_link(client.gym_name))


# --- setup link (/s/<code>) -----------------------------------------------------------------------

def setup_link(client, key, code):
    from gym_core.models import ShortLink
    token = signing.dumps({"k": key, "c": code, "n": client.owner_name, "p": client.phone}, salt=SETUP_SALT, compress=True)
    sl = ShortLink.make(KIND_SETUP, client, f"setup:{code}", token)
    return f"{base_url()}/s/{sl.code}"


def resolve_setup(code):
    from gym_core.models import ShortLink
    sl = ShortLink.objects.filter(code=str(code)[:12], kind=KIND_SETUP).first()
    if sl is None:
        return None
    try:
        d = signing.loads(sl.token, salt=SETUP_SALT, max_age=OwnerSetupCode.TTL_DAYS * 86400)
    except signing.BadSignature:
        return None
    return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")


def handover_text(req, lic, code, link):
    return "\n".join([
        f"Hello {req.owner_name},", "",
        f"Your *14-day free trial* of FitDesk Pro for *{req.gym_name}* is ready!", "",
        f"Tap this link to set your password and start: {link}", "",
        f"Your trial runs until *{lic.expiry_date:%d %b %Y}*. You can add up to {req.member_limit} members.",
        "", "If the link doesn't open: go to " + base_url() + "/app/ → Set up your gym, and enter",
        f"Licence key: {lic.key}", f"Setup code: {code} (valid 7 days)", "",
        "Need help? WhatsApp or call 84840 74959", "– Crestline Technologies"])


# --- nightly ---------------------------------------------------------------------------------------

def due_for_deletion():
    t = today()
    out = []
    for req in TrialRequest.objects.select_related("client").filter(status=TrialRequest.APPROVED, client__isnull=False,
                                                                     converted_at__isnull=True, data_deleted_at__isnull=True):
        lic = req.client.current_license
        if lic and lic.expiry_date + timedelta(days=KEEP_DAYS) <= t:
            out.append(req)
    return out


def housekeeping():
    """Tells Crestline (email) once about trials whose data is due for deletion."""
    due = [r for r in due_for_deletion() if r.deletion_notified_at is None]
    if due:
        lines = "\n".join(f"- {r.gym_name} ({r.owner_name}, {r.phone})" for r in due)
        mail_admins(f"{len(due)} FitDesk trial{'s' if len(due) > 1 else ''} ready to delete",
                    f"These free trials ended more than {KEEP_DAYS} days ago and weren't bought:\n\n{lines}\n\n"
                    f"Delete their data in the control panel: {base_url()}/control/trials/?tab=delete", fail_silently=True)
        TrialRequest.objects.filter(pk__in=[r.pk for r in due]).update(deletion_notified_at=timezone.now())
    return len(due)
