"""Free trial (5 Dec 2026): a gym owner asks for a 14-day trial from the
sign-in page; Crestline approves it in the control panel, which creates the
gym, a trial licence and an owner setup code."""

from django.db import models
from django.utils import timezone

from licensing.models import Client

TRIAL_DAYS = 14
EXTEND_DAYS = 7
MEMBER_LIMIT = 50
KEEP_DAYS = 45            # data kept after the trial ends, then Crestline is told to delete it

SIZES = [("under50", "Under 50"), ("50to150", "50–150"), ("150to300", "150–300"), ("300plus", "300+")]


class TrialRequest(models.Model):
    WAITING, APPROVED, DECLINED = "waiting", "approved", "declined"

    gym_name = models.CharField(max_length=200)
    owner_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=20)
    city = models.CharField(max_length=100)
    address = models.CharField(max_length=300, blank=True)
    size = models.CharField(max_length=10, blank=True, choices=SIZES)
    current_software = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=10, default=WAITING)
    created_at = models.DateTimeField(default=timezone.now)
    ip = models.CharField(max_length=64, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.CharField(max_length=150, blank=True)
    note = models.TextField(blank=True, help_text="Private note, only Crestline sees it.")

    client = models.OneToOneField(Client, null=True, blank=True, related_name="trial", on_delete=models.SET_NULL)
    member_limit = models.PositiveIntegerField(default=MEMBER_LIMIT)
    extended_days = models.PositiveIntegerField(default=0)
    converted_at = models.DateTimeField(null=True, blank=True, help_text="Became a paying gym.")
    deletion_notified_at = models.DateTimeField(null=True, blank=True)
    data_deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status"]), models.Index(fields=["phone"])]

    def __str__(self):
        return f"Trial request · {self.gym_name} ({self.status})"

    @property
    def size_label(self):
        return dict(SIZES).get(self.size, "")
