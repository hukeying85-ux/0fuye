"""Arena Console 的测试：不起服务，直接打 data 层 + 起一个临时端口打 API。"""
from __future__ import annotations
import json, os, sys, threading, unittest, urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from console import data, server


def _get(port, path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=20) as r:
        return r.status, r.read().decode("utf-8")


class DataTests(unittest.TestCase):
    def test_overview_has_every_number(self):
        o = data.overview()
        for k in ("sessions", "jobs", "receipts", "skills", "prompts", "head", "branch"):
            self.assertIn(k, o)
            self.assertIsNotNone(o[k], k)
        self.assertGreaterEqual(o["skills"], 8)

    def test_skills_come_from_more_than_one_branch(self):
        skills = data.collect_skills()
        branches = {s["branch"] for s in skills}
        self.assertGreater(len(branches), 1, "技能应跨分支搜集")
        names = {s["name"] for s in skills}
        # 这三份是历史上散落在别的分支里的，必须能扫到
        for must in ("xiaohongshu-pdf", "laptop-link", "remote-access"):
            self.assertIn(must, names)

    def test_every_skill_has_body_and_provenance(self):
        for s in data.collect_skills():
            self.assertTrue(s["body"].strip(), s["name"])
            self.assertRegex(s["commit"], r"^[0-9a-f]{7,}$", s["name"])
            self.assertRegex(s["date"], r"^\d{4}-\d{2}-\d{2}$", s["name"])

    def test_prompts_keep_verbatim_ask(self):
        items = data.prompts().get("items") or []
        self.assertGreaterEqual(len(items), 10)
        for it in items:
            self.assertTrue(it.get("ask"), it.get("id"))
            self.assertTrue(it.get("repro"), it.get("id"))

    def test_open_questions_is_derived_not_hardcoded(self):
        rows = data.open_questions()
        self.assertIsInstance(rows, list)
        for r in rows:
            self.assertIn("from", r)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.t = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.t.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_every_endpoint(self):
        for path in ("/api/health", "/api/overview", "/api/skills", "/api/open",
                     "/api/sessions", "/api/prompts", "/api/bundle", "/"):
            code, body = _get(self.port, path)
            self.assertEqual(code, 200, path)
            self.assertTrue(body.strip(), path)

    def test_bundle_contains_full_text(self):
        code, body = _get(self.port, "/api/bundle")
        self.assertEqual(code, 200)
        doc = json.loads(body)
        self.assertEqual(doc["schema"], "arena.skills.bundle.v1")
        self.assertTrue(any(s["body"].startswith("---") for s in doc["skills"]))
        self.assertTrue(doc["prompts"])

    def test_single_skill_markdown(self):
        code, body = _get(self.port, "/api/bundle?name=remote-access")
        self.assertEqual(code, 200)
        self.assertIn("name: remote-access", body)

    def test_unknown_skill_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            _get(self.port, "/api/bundle?name=does-not-exist")
        self.assertEqual(ctx.exception.code, 404)

    def test_no_asset_path_escape(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            _get(self.port, "/assets/../../etc/passwd")
        self.assertIn(ctx.exception.code, (400, 404))


if __name__ == "__main__":
    unittest.main(verbosity=2)
