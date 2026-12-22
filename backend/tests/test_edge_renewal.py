"""在临时目录模拟腾讯云证书部署，不接触真实容器和证书。"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class EdgeRenewalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "app space"
        self.source = self.project / "live"
        self.target = self.project / "certs"
        self.calls = self.project / "calls"
        self.source.mkdir(parents=True)
        self.target.mkdir()
        (self.source / "privkey.pem").write_text("new key")
        (self.source / "fullchain.pem").write_text("new cert")
        (self.target / "private.key").write_text("old key")
        (self.target / "fullchain.pem").write_text("old cert")
        self.stub("sudo", """
echo "$*" >> calls
case "$*" in
  "./deploy/tencent.sh exec -T edge nginx -t")
    [ "$FAIL" != test ] || grep -q old certs/private.key ;;
  "./deploy/tencent.sh exec -T edge nginx -s reload") exit 0 ;;
  *) exit 2 ;;
esac
""")
        self.stub("openssl", """
case "$*" in
  *-fingerprint*) cat "$3" ;;
  *-pubkey*) echo public ;;
  pkey*) if [ "$FAIL" = mismatch ]; then echo wrong; else echo public; fi ;;
  verify*) echo "$3" >> hosts ;;
esac
""")
        self.stub("timeout", 'if [ "$FAIL" = stale ]; then echo stale; else cat certs/fullchain.pem; fi')
        self.stub("sleep", "exit 0")

    def stub(self, name, body):
        path = self.project / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def deploy(self, fail="", other=False):
        return subprocess.run(
            ["bash", ROOT / "deploy/certbot-deploy.sh", self.project, self.source,
             self.target, "erp.example.com", "admin.example.com", "api.example.com"],
            env={**os.environ, "PATH": f"{self.project}:{os.environ['PATH']}",
                 "RENEWED_LINEAGE": str(self.project if other else self.source), "FAIL": fail},
            capture_output=True, text=True,
        )

    def test_reload_only_after_validation(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.project / "hosts").read_text().splitlines(),
                         ["erp.example.com", "admin.example.com", "api.example.com"])
        self.assertEqual(self.calls.read_text().splitlines(), [
            "./deploy/tencent.sh exec -T edge nginx -t",
            "./deploy/tencent.sh exec -T edge nginx -s reload",
        ])
        self.assertEqual((self.target / "fullchain.pem").read_text(), "new cert")
        self.assertEqual((self.target / "private.key").stat().st_mode & 0o777, 0o600)

    def test_unrelated_certificate_ignored(self):
        self.assertEqual(self.deploy(other=True).returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_failures_preserve_pair(self):
        for fail in ("mismatch", "test", "stale"):
            with self.subTest(fail=fail):
                self.assertNotEqual(self.deploy(fail).returncode, 0)
                self.assertEqual((self.target / "private.key").read_text(), "old key")
                self.assertEqual((self.target / "fullchain.pem").read_text(), "old cert")
                self.assertFalse(list(self.target.glob(".renew.*")))
                if fail == "mismatch":
                    self.assertFalse(self.calls.exists())
                else:
                    self.assertTrue(self.calls.read_text().endswith("nginx -s reload\n"))

    def test_independent_edge_and_http_challenge(self):
        overlay = (ROOT / "docker-compose.tencent.yml").read_text()
        self.assertNotIn("depends_on:", overlay.split("  edge:", 1)[1])
        self.assertIn("/var/lib/haitoo/acme:/var/www/acme:ro", overlay)
        template = (ROOT / "deploy/nginx/templates/default.conf.template").read_text()
        self.assertIn("location ^~ /.well-known/acme-challenge/", template)
        self.assertIn("root /var/www/acme;", template)
        self.assertIn("location / {\n        return 301 https://$host$request_uri;", template)
