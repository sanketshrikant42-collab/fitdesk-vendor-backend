import base64
import json
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings

from gym_core.models import Member
from licensing.models import Client, License

from . import services as S
from .models import TrialRequest

FORM = {"gym_name": "Iron House Gym", "owner_name": "Rahul Jadhav", "phone": "9822012345", "city": "Nashik",
        "address": "Shop 4, College Road", "size": "50to150", "current_software": "Excel"}


@override_settings(ADMINS=[("Sanket", "s@example.com")])
class TrialTests(TestCase):
    def setUp(self):
        cache.clear()
        self.boss = User.objects.create_superuser("sanket", "s@example.com", "pw-Strong-1")

    def ask(self, **over):
        r = self.client.post("/api/v1/trial/request/", json.dumps({**FORM, **over}), content_type="application/json")
        return r.status_code, r.json()

    def approve(self):
        self.client.force_login(self.boss)
        req = TrialRequest.objects.get(status="waiting")
        r = self.client.post(f"/control/trials/{req.id}/act/", {"act": "approve", "tab": "waiting"})
        self.assertEqual(r.status_code, 302)
        req.refresh_from_db()
        return req

    def setup_owner(self, req):
        """Follow the WhatsApp setup link and create the owner login."""
        import re
        page = self.client.get("/control/trials/?tab=active").content.decode()
        code = page.split('<span class="code">')[1].split("<")[0]
        link = re.search(r"/s/([A-Za-z0-9]+)", page).group(1)
        r = self.client.get(f"/s/{link}")
        self.assertEqual(r.status_code, 302)
        data = json.loads(base64.urlsafe_b64decode(r["Location"].split("#setup=")[1] + "=="))
        self.assertEqual(data["c"], code)
        self.client.logout()
        r = self.client.post("/api/v1/auth/owner-setup/", json.dumps({
            "license_key": data["k"], "setup_code": data["c"], "name": data["n"], "phone": data["p"],
            "password": "Gym-Owner-2026!", "device": {"installation_id": "trial-pc-000000000001", "device_secret": "s" * 40, "name": "PC", "platform": "web"}}),
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def test_request_is_saved_and_admin_emailed(self):
        s, j = self.ask()
        self.assertEqual((s, j["new"]), (200, True))
        req = TrialRequest.objects.get()
        self.assertEqual((req.phone, req.size, req.current_software), ("+919822012345", "50to150", "Excel"))
        self.assertIn("Iron House Gym", mail.outbox[0].subject)
        s, j = self.ask()                                  # same number again: no duplicate
        self.assertEqual((s, j["new"]), (200, False))
        self.assertEqual(TrialRequest.objects.count(), 1)

    def test_validation_and_rate_limit(self):
        self.assertEqual(self.ask(gym_name="")[1]["error"], "bad_gym_name")
        self.assertEqual(self.ask(phone="123")[1]["error"], "bad_phone")
        for i in range(5):
            self.assertEqual(self.ask(phone=f"98220000{i:02d}")[0], 200)
        self.assertEqual(self.ask(phone="9822000099")[1]["error"], "too_many_attempts")

    def test_approve_creates_gym_licence_and_setup_link_that_works(self):
        self.ask()
        req = self.approve()
        self.assertEqual(req.status, "approved")
        c = req.client
        lic = c.current_license
        self.assertEqual(lic.expiry_date, S.today() + timedelta(days=14))
        self.assertEqual(c.gym_name, "Iron House Gym")
        j = self.setup_owner(req)
        self.assertEqual(j["gym"]["trial"]["days_left"], 14)
        self.assertEqual(j["gym"]["trial"]["member_limit"], 50)
        self.assertIn("wa.me/918484074959", j["gym"]["trial"]["buy"])

    def test_member_limit_50(self):
        self.ask()
        req = self.approve()
        tok = self.setup_owner(req)["access_token"]
        req.member_limit = 2
        req.save()
        h = {"HTTP_AUTHORIZATION": f"Bearer {tok}"}
        for i in range(2):
            r = self.client.post("/api/v1/members/", json.dumps({"name": f"M {i}", "phone": f"90000000{i:02d}", "gender": "Male"}),
                                 content_type="application/json", **h)
            self.assertEqual(r.status_code, 201, r.content)
        r = self.client.post("/api/v1/members/", json.dumps({"name": "M 3", "phone": "9000000099", "gender": "Male"}),
                             content_type="application/json", **h)
        self.assertEqual((r.status_code, r.json()["error"]), (403, "trial_member_limit"))

    def test_ended_trial_shows_trial_screen_then_extend_and_convert(self):
        self.ask()
        req = self.approve()
        tok = self.setup_owner(req)["access_token"]
        lic = req.client.current_license
        License.objects.filter(pk=lic.pk).update(expiry_date=S.today() - timedelta(days=2))
        r = self.client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["error"], "licence_inactive")
        self.assertIn("keep_until", r.json()["trial"])
        self.client.force_login(self.boss)
        self.client.post(f"/control/trials/{req.id}/act/", {"act": "extend", "tab": "ended"})
        lic.refresh_from_db()
        self.assertEqual(lic.expiry_date, S.today() + timedelta(days=7))
        from control_panel.services import record_payment
        record_payment(req.client, 5000, "UPI", S.today(), months=12, by="sanket")
        req.refresh_from_db()
        self.assertIsNotNone(req.converted_at)
        self.assertIsNone(S.trial_info(req.client))
        self.assertIn("Active", self.client.get("/control/gyms/").content.decode())

    def test_after_45_days_email_once_and_delete(self):
        self.ask()
        req = self.approve()
        c = req.client
        Member.objects.create(client=c, code="X1", name="Somebody", phone="+919000000001")
        License.objects.filter(client=c).update(expiry_date=S.today() - timedelta(days=46))
        mail.outbox.clear()
        self.assertEqual(S.housekeeping(), 1)
        self.assertIn("ready to delete", mail.outbox[0].subject)
        self.assertEqual(S.housekeeping(), 0)                  # only once
        page = self.client.get("/control/trials/?tab=delete").content.decode()
        self.assertIn("Iron House Gym", page)
        self.client.post(f"/control/trials/{req.id}/act/", {"act": "delete", "tab": "delete", "confirm": "wrong"})
        self.assertTrue(Client.objects.filter(pk=c.id).exists())
        self.client.post(f"/control/trials/{req.id}/act/", {"act": "delete", "tab": "delete", "confirm": "iron house gym"})
        self.assertFalse(Client.objects.filter(pk=c.id).exists())
        req.refresh_from_db()
        self.assertIsNotNone(req.data_deleted_at)

    def test_decline_and_control_panel_needs_superuser(self):
        self.ask()
        req = TrialRequest.objects.get()
        r = self.client.post(f"/control/trials/{req.id}/act/", {"act": "approve"})
        self.assertEqual(r.status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.status, "waiting")                # not signed in: nothing happened
        self.client.force_login(self.boss)
        page = self.client.get("/control/").content.decode()
        self.assertIn("free-trial request", page)
        self.client.post(f"/control/trials/{req.id}/act/", {"act": "decline", "tab": "waiting"})
        req.refresh_from_db()
        self.assertEqual(req.status, "declined")
        self.assertEqual(self.ask()[1]["new"], True)           # may ask again after a decline
