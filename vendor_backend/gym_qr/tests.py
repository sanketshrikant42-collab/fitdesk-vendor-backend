"""QR check-in: phone linking, approval, check-in rules, safety, desk views."""

import json
import secrets

from django.test import TestCase

from gym_core.models import CheckIn, ShortLink
from gym_core.tests import Base

from .models import MemberPhone, QrConfig, QrEvent


def dev():
    return "d" + secrets.token_hex(16)


class QrBase(Base):
    def setUp(self):
        super().setUp()
        self.m = self.member(name="Akash Patil", phone="9876543210")
        self.bill(self.rec, self.m["id"], self.monthly, amount_paid="1500")
        self.cfg = QrConfig.for_client(self.gym)
        self.cfg.enabled = True
        self.cfg.save()

    def pub(self, path, data, token=None):
        r = self.client.post(f"/c/{token or self.cfg.token}/{path}/", json.dumps(data), content_type="application/json")
        return r.status_code, r.json()

    def link_and_approve(self, device, phone="9876543210"):
        s, j = self.pub("identify", {"device": device, "phone": phone, "label": "iPhone · Safari"})
        self.assertEqual((s, j["state"]), (200, "pending"), j)
        p = MemberPhone.objects.get(client=self.gym, member_id=self.m["id"])
        s, a = self.req("POST", f"qr/phones/{p.id}/approve/", self.rec)
        self.assertEqual(s, 200, a)
        return p, a


class PhoneLinkTests(QrBase):
    def test_page_and_unknown_or_off_qr(self):
        r = self.client.get(f"/c/{self.cfg.token}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "P&amp;P Fitness")
        self.assertEqual(self.pub("scan", {"device": dev()}, token="nope")[1]["error"], "qr_unknown")
        self.cfg.enabled = False
        self.cfg.save()
        self.assertEqual(self.pub("scan", {"device": dev()})[1]["error"], "qr_off")

    def test_new_phone_needs_number_then_one_approval_then_checks_in(self):
        d = dev()
        s, j = self.pub("scan", {"device": d})
        self.assertEqual(j["state"], "need_phone")
        p, a = self.link_and_approve(d, "+91 98765 43210")
        self.assertEqual(a["checked_in"], "checked_in")                 # the waiting scan counts as today's visit
        c = CheckIn.objects.get(member_id=self.m["id"])
        self.assertEqual((c.source, c.override_reason), ("qr", ""))
        s, j = self.pub("scan", {"device": d})                           # right after approval: welcome screen
        self.assertEqual(j["state"], "checked_in")
        from datetime import timedelta
        CheckIn.objects.filter(pk=c.pk).update(checked_in_at=c.checked_in_at - timedelta(hours=2))
        s, j = self.pub("scan", {"device": d})                           # later the same day
        self.assertEqual(j["state"], "already")
        self.assertEqual(j["member"]["name"], "Akash")
        self.assertEqual(CheckIn.objects.filter(member_id=self.m["id"]).count(), 1)

    def test_pending_phone_does_not_check_in_and_reject_works(self):
        d = dev()
        self.pub("identify", {"device": d, "phone": "9876543210"})
        self.assertEqual(self.pub("scan", {"device": d})[1]["state"], "pending")
        self.assertFalse(CheckIn.objects.exists())
        p = MemberPhone.objects.get(member_id=self.m["id"])
        s, _ = self.req("POST", f"qr/phones/{p.id}/reject/", self.rec)
        self.assertEqual(s, 200)
        self.assertEqual(self.pub("scan", {"device": d})[1]["state"], "need_phone")
        self.assertFalse(CheckIn.objects.exists())

    def test_wrong_numbers_are_limited(self):
        for _ in range(8):
            s, j = self.pub("identify", {"device": dev(), "phone": "9000011111"})
            self.assertEqual(j["error"], "member_not_found")
        s, j = self.pub("identify", {"device": dev(), "phone": "9876543210"})
        self.assertEqual((s, j["error"]), (429, "too_many_attempts"))

    def test_no_approval_setting_links_at_once(self):
        self.cfg.require_approval = False
        self.cfg.save()
        s, j = self.pub("identify", {"device": dev(), "phone": "9876543210"})
        self.assertEqual(j["state"], "checked_in")

    def test_whatsapp_link_is_one_time_and_does_not_check_in(self):
        s, j = self.req("POST", f"members/{self.m['id']}/qr-link/", self.rec)
        self.assertEqual(s, 200, j)
        self.assertIn("/p/", j["url"])
        self.assertTrue(j["whatsapp"].startswith("https://wa.me/919876543210"))
        code = j["url"].rsplit("/", 1)[1]
        r = self.client.get(f"/p/{code}")
        self.assertEqual(r["Location"], f"/c/{self.cfg.token}?link={code}")
        d = dev()
        s, l = self.pub("link", {"device": d, "code": code})
        self.assertEqual((s, l["state"]), (200, "linked"), l)
        self.assertFalse(CheckIn.objects.exists())                       # linked at home: no visit
        self.assertEqual(self.pub("link", {"device": dev(), "code": code})[1]["error"], "link_used")
        self.assertEqual(self.pub("scan", {"device": d})[1]["state"], "checked_in")

    def test_shared_phone_asks_who(self):
        other = self.member(name="Neha Patil", phone="9876500000")
        self.bill(self.rec, other["id"], self.monthly, amount_paid="1500")
        self.cfg.require_approval = False
        self.cfg.save()
        d = dev()
        self.pub("identify", {"device": d, "phone": "9876543210"})
        self.pub("identify", {"device": d, "phone": "9876500000"})
        s, j = self.pub("scan", {"device": d})
        self.assertEqual(j["state"], "choose")
        self.assertEqual(len(j["people"]), 2)
        s, j = self.pub("scan", {"device": d, "member": other["id"]})
        self.assertEqual((j["state"], j["member"]["name"]), ("checked_in", "Neha"))
        self.assertEqual(CheckIn.objects.filter(member_id=other["id"]).count(), 1)

    def test_removed_phone_stops_working(self):
        d = dev()
        p, _ = self.link_and_approve(d)
        self.req("POST", f"qr/phones/{p.id}/remove/", self.rec)
        self.assertEqual(self.pub("scan", {"device": d})[1]["state"], "need_phone")

    def test_bad_device_id_refused(self):
        self.assertEqual(self.pub("scan", {"device": "short"})[1]["error"], "bad_device")


class RulesTests(QrBase):
    def expired_member(self):
        old = self.member(name="Riya Kulkarni", phone="9811111111")
        self.bill(self.rec, old["id"], self.monthly, start_date="2025-01-01", amount_paid="1500")
        self.cfg.require_approval = False
        self.cfg.save()
        return old

    def test_expired_member_let_in_and_flagged(self):
        old = self.expired_member()
        s, j = self.pub("identify", {"device": dev(), "phone": "9811111111"})
        self.assertEqual(j["state"], "flagged")
        self.assertEqual(j["member"]["state"], "expired")
        self.assertEqual(j["member"]["pay"]["amount"], "1500.00")
        self.assertTrue(j["member"]["pay"]["upi"].startswith("upi://pay?pa=ppfitness%40okaxis"))
        c = CheckIn.objects.get(member_id=old["id"])
        self.assertEqual(c.override_reason, "QR scan: membership ended")
        s, desk = self.req("GET", "qr/desk/", self.rec)
        self.assertEqual(desk["flags"][0]["kind"], "flagged")

    def test_expired_member_blocked_when_owner_chooses(self):
        old = self.expired_member()
        self.cfg.expired_policy = QrConfig.POLICY_BLOCK
        self.cfg.save()
        s, j = self.pub("identify", {"device": dev(), "phone": "9811111111"})
        self.assertEqual(j["state"], "blocked")
        self.assertFalse(CheckIn.objects.filter(member_id=old["id"]).exists())
        self.assertTrue(QrEvent.objects.filter(kind="blocked").exists())

    def test_location_check(self):
        self.cfg.require_approval = False
        self.cfg.geo_required, self.cfg.geo_lat, self.cfg.geo_lng = True, 19.876543, 75.343210
        self.cfg.save()
        d = dev()
        self.pub("identify", {"device": d, "phone": "9876543210", "lat": 19.876600, "lng": 75.343300})
        CheckIn.objects.all().delete()
        self.assertEqual(self.pub("scan", {"device": d})[1]["error"], "need_location")
        self.assertEqual(self.pub("scan", {"device": d, "lat": 18.52, "lng": 73.85})[1]["error"], "too_far")
        self.assertEqual(self.pub("scan", {"device": d, "lat": 19.8768, "lng": 75.3434})[1]["state"], "checked_in")

    def test_lapsed_licence_stops_qr(self):
        from licensing.models import License
        License.objects.filter(client=self.gym).update(status="suspended")
        self.assertEqual(self.pub("scan", {"device": dev()})[1]["error"], "qr_unavailable")


class StaffTests(QrBase):
    def test_settings_owner_only_and_new_code(self):
        s, j = self.req("GET", "gym/settings/qr/", self.rec)
        self.assertEqual(s, 200)
        self.assertTrue(j["qr"]["url"].endswith(f"/c/{self.cfg.token}"))
        self.assertEqual(self.req("POST", "gym/settings/qr/", self.mgr, {"enabled": False})[0], 403)
        s, j = self.req("POST", "gym/settings/qr/", self.owner, {"expired_policy": "block", "require_approval": False})
        self.assertEqual((s, j["qr"]["expired_policy"], j["qr"]["require_approval"]), (200, "block", False))
        self.assertEqual(self.req("POST", "gym/settings/qr/", self.owner, {"geo_required": True})[1]["error"], "location_not_set")
        s, j = self.req("POST", "gym/settings/qr/", self.owner, {"geo_required": True, "lat": 19.87, "lng": 75.34})
        self.assertTrue(j["qr"]["geo_set"])
        old = self.cfg.token
        s, j = self.req("POST", "gym/settings/qr/new-code/", self.owner)
        self.assertNotIn(old, j["qr"]["url"])
        self.assertEqual(self.pub("scan", {"device": dev()}, token=old)[1]["error"], "qr_unknown")

    def test_poster_and_svg(self):
        h = {"HTTP_AUTHORIZATION": f"Bearer {self.rec}"}
        r = self.client.get("/api/v1/qr/poster.pdf", **h)
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertTrue(r.content.startswith(b"%PDF"))
        r = self.client.get("/api/v1/qr/code.svg", **h)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"<svg", r.content)

    def test_desk_counts_and_member_phones(self):
        d = dev()
        p, _ = self.link_and_approve(d)
        s, j = self.req("GET", "qr/desk/", self.rec)
        self.assertEqual((j["by_source"].get("qr"), j["pending"]), (1, []))
        s, j = self.req("GET", f"members/{self.m['id']}/qr-phones/", self.rec)
        self.assertEqual(j["phones"][0]["label"], "iPhone · Safari")
        self.assertEqual(j["phones"][0]["decided_by"], "Receptionist")

    def test_other_gym_cannot_approve(self):
        d = dev()
        self.pub("identify", {"device": d, "phone": "9876543210"})
        p = MemberPhone.objects.get()
        g2 = self.make_gym(name="Other Gym")
        _, tok2 = self.user(g2, "owner")
        self.assertEqual(self.req("POST", f"qr/phones/{p.id}/approve/", tok2)[0], 404)

    def test_trainer_cannot_send_link_for_other_clients(self):
        self.assertEqual(self.req("POST", f"members/{self.m['id']}/qr-link/", self.tr)[0], 404)
