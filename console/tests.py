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

    def test_network_evidence_is_honest(self):
        """没有探针数据时必须说没有，不能编一个『网络正常』。"""
        net = data.network_evidence()
        self.assertIn("available", net)
        if not net["available"]:
            self.assertIn("hint", net)
        else:
            self.assertIn("relay", net)
            self.assertIn("proxy_bypass", net)

    def test_poll_follows_branch_ticket_and_comes_home(self):
        import os
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdPoll.ps1")
        body = open(path, encoding="utf-8").read()
        self.assertIn("cgmd_hub_allow.json", body)
        self.assertIn("Get-AllowTicket", body)
        self.assertIn("branch_home", body)

    def test_selfcheck_has_network_probe_and_sane_verdict(self):
        import os
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Test-CgmdHub.ps1")
        body = open(path, encoding="utf-8").read()
        self.assertIn("Add-NetworkCheck", body)
        self.assertIn("relay_tcp443", body)
        self.assertIn("proxy_bypass", body)
        # warn 不能被算成 700 次 fail 的那个判据
        self.assertIn("$exitCode = 6", body)

    def test_receipts_index_is_complete(self):
        doc = data.receipts()
        self.assertGreater(doc["count"], 500)
        self.assertEqual(len(doc["receipts"]), doc["count"])
        self.assertTrue(doc.get("first") and doc.get("last"))

    def test_last_success_separates_ok_from_fail(self):
        ls = data.last_success()
        self.assertIn("ping", ls)
        self.assertEqual(ls["ping"]["fail"], 0, "ping 一直是成功的")
        self.assertIn("deskfix", ls)

    def test_repair_plan_flags_the_panel(self):
        ids = {p["id"] for p in data.repair_plan()}
        self.assertIn("panel", ids, "panel 起不来是最大的一块失败")

    def test_grants_are_revocable_and_expire(self):
        grants = data.grants().get("grants") or []
        self.assertTrue(grants)
        for g in grants:
            self.assertIn("key", g)
            self.assertRegex(g["until"], r"^\d{4}-\d{2}-\d{2}T")

    def test_allow_shell_is_off_in_the_template(self):
        """模板里必须保持 false；开关只走可过期的票据。"""
        import json, os
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "config", "cgmd_hub.json")
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.assertFalse(cfg["allow_shell"])

    def test_worker_honours_tickets_and_normalises_shell(self):
        import os
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1")
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("cgmd_hub_allow.json", body)
        self.assertIn("MailboxProcs", body)
        self.assertIn("$command = $command.Replace('\"', '')", body)

    def test_remote_fix_is_ascii_and_balanced(self):
        import os
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "procedures", "remote-fix.ps1")
        raw = open(path, "rb").read()
        self.assertEqual([b for b in raw if b > 127], [], "ps1 必须纯 ASCII")
        text = raw.decode("ascii")
        self.assertEqual(text.count("{"), text.count("}"))
        self.assertEqual(text.count("("), text.count(")"))
        self.assertNotIn('Write-Output $rd.key', text, "绝不能打印密码")
        # 面板那 260 次失败必须留下 stderr，否则永远查不出为什么死
        self.assertIn("RedirectStandardError", text)
        self.assertIn("panel_stderr", text)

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
                     "/api/sessions", "/api/prompts", "/api/bundle", "/api/receipts",
                     "/api/last-success", "/api/repair-plan", "/api/grants",
                     "/api/procedure?name=remote-fix", "/api/network",
                     "/api/selfcheck", "/"):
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
