from django.test import TestCase


class InstallAppTests(TestCase):
    def test_manifest(self):
        r = self.client.get("/app/manifest.webmanifest")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/manifest+json")
        j = r.json()
        self.assertEqual(j["display"], "standalone")
        self.assertEqual(j["scope"], "/app/")
        self.assertTrue(any(i["sizes"] == "512x512" for i in j["icons"]))
        for i in j["icons"]:
            self.assertEqual(self.client.get(i["src"]).status_code, 200)

    def test_service_worker(self):
        r = self.client.get("/app/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Service-Worker-Allowed"], "/app/")
        self.assertIn(b"addEventListener('fetch'", r.content)

    def test_icons_and_page_links(self):
        self.assertEqual(self.client.get("/app/icons/apple-touch-icon.png").status_code, 200)
        self.assertEqual(self.client.get("/favicon.ico").status_code, 200)
        self.assertEqual(self.client.get("/app/icons/../settings.py").status_code, 404)
        self.assertEqual(self.client.get("/app/icons/secret.png").status_code, 404)
        page = self.client.get("/app/").content.decode()
        self.assertIn('rel="manifest"', page)
        self.assertIn("/app/icons/apple-touch-icon.png", page)
