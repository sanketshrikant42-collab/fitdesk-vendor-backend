"""QR check-in (1 Dec 2026): members scan the gym's printed QR with their
own phone and are checked in. Each phone is linked to a member once
(front-desk approval or a WhatsApp link) and remembered after that."""

import secrets
import uuid

from django.db import models
from django.utils import timezone

from gym_accounts.models import StaffUser
from licensing.models import Client

TOKEN_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ"


def new_token():
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(10))


class QrConfig(models.Model):
    POLICY_FLAG, POLICY_BLOCK = "flag", "block"

    client = models.OneToOneField(Client, related_name="qr_config", on_delete=models.CASCADE)
    enabled = models.BooleanField(default=False)
    token = models.CharField(max_length=16, unique=True, default=new_token,
                             help_text="Part of the QR address. 'Make a new QR' changes it, so old posters stop working.")
    expired_policy = models.CharField(max_length=8, default=POLICY_FLAG,
                                      help_text="flag = let them in and flag it for the desk; block = don't check in.")
    require_approval = models.BooleanField(default=True, help_text="A new phone needs one front-desk approval.")
    geo_required = models.BooleanField(default=False, help_text="Only check in when the phone is near the gym.")
    geo_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    geo_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    geo_radius_m = models.PositiveIntegerField(default=200)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "QR check-in settings"
        verbose_name_plural = "QR check-in settings"

    def __str__(self):
        return f"QR check-in · {self.client.gym_name}"

    @classmethod
    def for_client(cls, client):
        obj, _ = cls.objects.get_or_create(client=client)
        return obj


class MemberPhone(models.Model):
    """A member's phone, recognised by a random id the page keeps on the
    phone. One phone may hold more than one member (a couple sharing)."""

    PENDING, APPROVED, REJECTED, REMOVED = "pending", "approved", "rejected", "removed"
    VIA_SELF, VIA_LINK = "self", "link"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    client = models.ForeignKey(Client, related_name="qr_phones", on_delete=models.CASCADE)
    member = models.ForeignKey("gym_core.Member", related_name="qr_phones", on_delete=models.CASCADE)
    device_hash = models.CharField(max_length=64)
    label = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=10, default=PENDING)
    via = models.CharField(max_length=6, default=VIA_SELF)
    link_code = models.CharField(max_length=12, blank=True)
    pending_scan_at = models.DateTimeField(null=True, blank=True,
                                           help_text="Scan waiting for approval; checked in on approval if it was today.")
    created_at = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(StaffUser, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["client", "device_hash", "member"], name="one_row_per_phone_member")]
        indexes = [models.Index(fields=["client", "device_hash"]), models.Index(fields=["client", "status"])]


class QrEvent(models.Model):
    """Every QR scan result, for the desk's flags and counts."""

    CHECKED_IN, ALREADY, FLAGGED, BLOCKED, PENDING, TOO_FAR = "checked_in", "already", "flagged", "blocked", "pending", "too_far"

    client = models.ForeignKey(Client, related_name="qr_events", on_delete=models.CASCADE)
    member = models.ForeignKey("gym_core.Member", null=True, blank=True, related_name="qr_events", on_delete=models.CASCADE)
    kind = models.CharField(max_length=12)
    detail = models.CharField(max_length=160, blank=True)
    local_date = models.DateField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["client", "local_date"])]
