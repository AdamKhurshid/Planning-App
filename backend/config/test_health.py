from django.test import TestCase


class HealthTests(TestCase):
    def test_health_returns_ok(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["db"], "ok")

    def test_health_accepts_trailing_slash(self):
        self.assertEqual(self.client.get("/health/").status_code, 200)

    def test_health_needs_no_auth(self):
        # monitors poll without credentials
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
