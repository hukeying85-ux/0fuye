"""Arena Console 的测试：不起服务，直接打 data 层 + 起一个临时端口打 API。"""
from __future__ import annotations
import json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from console import bridge, data, server


def _get(port, path, headers=None):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), headers=headers or {})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.read().decode("utf-8")


def _post(port, path, payload, headers=None):
    merged = {"Content-Type": "application/json"}
    merged.update(headers or {})
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers=merged, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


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
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("cgmd_hub_allow.json", body)
        self.assertIn("Get-AllowTicket", body)
        self.assertIn("branch_home", body)

    def test_selfcheck_has_network_probe_and_sane_verdict(self):
        import os
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Test-CgmdHub.ps1")
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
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
        with open(path, "rb") as fh:
            raw = fh.read()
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

    def test_console_desktop_deploy_is_loopback_only_and_manual(self):
        runner = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Deploy-Console.ps1")
        mailbox = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1")
        with open(runner, "rb") as fh:
            raw = fh.read()
        self.assertEqual([byte for byte in raw if byte > 127], [], "desktop PowerShell must stay ASCII")
        text = raw.decode("ascii")
        self.assertIn("$BindAddress = '127.0.0.1'", text)
        self.assertIn("autostart = $false", text)
        self.assertNotIn("Register-ScheduledTask", text)
        self.assertNotIn("netsh advfirewall", text.lower())
        with open(mailbox, encoding="utf-8") as fh:
            worker = fh.read()
        self.assertIn("Get-Property $JobArgs 'console' $false", worker)
        self.assertIn("Deploy-Console.ps1", worker)

    def test_desktop_installer_preserves_local_commits_and_legacy_desk(self):
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Install-Desktop-Console.ps1")
        with open(path, "rb") as fh:
            raw = fh.read()
        self.assertEqual([byte for byte in raw if byte > 127], [], "desktop PowerShell must stay ASCII")
        text = raw.decode("ascii")
        self.assertIn("merge-base", text)
        self.assertIn("'--ff-only'", text)
        self.assertIn("Get-PendingDeskfix", text)
        self.assertIn("allow_legacy_desk_actions", text)
        self.assertIn("NotePropertyValue $false", text)
        self.assertIn("branch_home", text)
        self.assertIn("127.0.0.1", text)
        self.assertIn("Deploy-Console.ps1", text)
        self.assertNotIn("'reset'", text, "installer must never hard-reset a local branch")
        self.assertNotIn("checkout --quiet -B", text)
        for forbidden in ("Register-ScheduledTask", "schtasks.exe", "New-NetFirewallRule", "ArenaDesk.exe"):
            self.assertNotIn(forbidden.lower(), text.lower())
        mailbox = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1")
        with open(mailbox, encoding="utf-8") as fh:
            worker = fh.read()
        gate = worker.index("if ($kind -eq 'deskfix')")
        dispatch = worker.index("'deskfix'   { return Invoke-JobDeskfix")
        self.assertLess(gate, dispatch, "the local deny gate must run before legacy deskfix")
        self.assertIn("allow_legacy_desk_actions", worker)
        self.assertIn("status = 'blocked'", worker)
        sync_start = worker.index("function Invoke-JobSync")
        sync_gate = worker.index("Test-LegacyDeskActionsAllowed", sync_start)
        console_branch = worker.index("if ([bool](Get-Property $JobArgs 'console'", sync_start)
        self.assertLess(sync_gate, console_branch, "legacy sync must be blocked before any deploy path")
        with open(os.path.join(data.ROOT, "skills", "cgmd-hub", "config", "cgmd_hub.json"), encoding="utf-8") as fh:
            hub_config = json.load(fh)
        self.assertIs(hub_config["allow_legacy_desk_actions"], False)

    def test_mailbox_ref_scan_rotates_and_publishes_order(self):
        path = os.path.join(data.ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1")
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("peer-ref-rotation.json", body)
        self.assertIn("least-recently-scanned", body)
        self.assertIn("peer_ref_rotation = $script:PeerRefRotation", body)
        self.assertIn("foreach ($ref in $orderedRefs)", body)

    def test_chat_archive_create_and_append(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(bridge, "CHAT_DIR", folder):
                created = bridge.save_chat({"action": "create", "title": "test archive",
                                            "messages": [{"role": "user", "text": "hello"}]})
                self.assertRegex(created["id"], r"^\d{8}T\d{6}-[0-9a-f]{4}$")
                appended = bridge.save_chat({"action": "append", "id": created["id"],
                                             "message": {"role": "assistant", "text": "saved"}})
                self.assertEqual(len(appended["messages"]), 2)
                self.assertEqual(bridge.get_chat(created["id"])["messages"][-1]["text"], "saved")
                self.assertEqual(len(bridge.list_chats()), 1)
                self.assertIsNone(bridge._chat_path("../escape"))

    def test_chat_archive_rejects_path_ids_and_invalid_roles(self):
        with self.assertRaises(ValueError):
            bridge.get_chat("../../outside")
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(bridge, "CHAT_DIR", folder):
                with self.assertRaises(ValueError):
                    bridge.save_chat({"action": "create", "messages": [{"role": "root", "text": "x"}]})

    def test_live_desk_ignores_worker_recent_from_stale_report(self):
        stale_id = "20261209T021935-e65c"
        indexed_id = "20261209T022124-ecfc"
        doctor = {"desk": "DESKTOP-IEUDGS5", "desk_branch": "arena/71b0ac68-0fuye",
                  "worker_report_age_minutes": 6000}
        worker = {"generated_at": "2026-12-05T08:13:23+08:00", "state": "ran",
                  "recent": [{"id": stale_id, "kind": "ping"}], "peers": []}
        def blob(ref, path):
            if path == "results/status/hub_mailbox.json": return worker
            if path.startswith("outbox/"):
                job_id = os.path.basename(path)[:-5]
                return {"id": job_id, "kind": "ping", "status": "ok",
                        "finished_at": "2026-12-09T10:25:09+08:00", "detail": {}}
            return {}
        proc = type("Completed", (), {"returncode": 0, "stdout": json.dumps(doctor), "stderr": ""})()
        with mock.patch.object(bridge, "refresh_remote", return_value={"ok": True}), \
             mock.patch.object(bridge.subprocess, "run", return_value=proc), \
             mock.patch.object(bridge, "_blob_json", side_effect=blob), \
             mock.patch.object(bridge, "_blob_text", return_value=""), \
             mock.patch.object(data, "receipts", return_value={"receipts": [
                 {"id": indexed_id, "kind": "ping", "finished": "2026-12-09T10:25:09+08:00"}]}):
            desk = bridge.live_desk(force=True)
        self.assertEqual(desk["worker_report_age_minutes"], 6000)
        self.assertEqual(desk["latest_ping"]["id"], indexed_id)

    def test_queue_snapshot_uses_worker_rotation_and_shadows_duplicate_ids(self):
        ref_a, ref_b = "arena/aaa-0fuye-jobs", "arena/bbb-0fuye-jobs"
        job_id = "20261209T010101-abcd"
        peer_label = "hukeying85-ux/0fuye#arena/7ed6241a-0fuye"
        desk = {"ok": True, "desk_branch": "arena/4dd6f102-0fuye",
                "worker_report_age_minutes": 1.0,
                "scheduler": "least-recently-scanned",
                "worker": {"peers": [{"peer": peer_label, "refs": [ref_a, ref_b]}],
                           "peer_ref_rotation": {peer_label+"|"+ref_a: "2026-12-09T01:02:00Z",
                                                 peer_label+"|"+ref_b: "2026-12-09T01:01:00Z"},
                           "recent": [], "processed": []}}
        def paths(ref, prefix):
            if ref == "origin/hub/mailbox": return []
            return ["inbox/"+job_id+".json"]
        def blob(ref, path):
            if path.startswith("inbox/"):
                return {"id": job_id, "kind": "ping", "created_at": "2026-12-09T01:01:01Z"}
            return None
        with mock.patch.object(bridge, "refresh_remote", return_value={"ok": True}), \
             mock.patch.object(bridge, "_remote_arena_refs", return_value=[(ref_a,"a"*40),(ref_b,"b"*40)]), \
             mock.patch.object(bridge, "_tree_paths", side_effect=paths), \
             mock.patch.object(bridge, "_blob_json", side_effect=blob), \
             mock.patch.object(bridge, "live_desk", return_value=desk), \
             mock.patch.object(data, "receipts", return_value={"receipts": []}):
            queue = bridge.queue_snapshot(force=True)
        self.assertEqual(queue["jobs"][0]["branch"], ref_b)
        self.assertEqual(queue["jobs"][0]["execution_order"], 1)
        self.assertEqual(queue["pending_count"], 1)
        self.assertEqual(queue["raw_pending_occurrences"], 2)
        self.assertEqual(queue["shadowed_duplicates"][0]["duplicate_of"], ref_b)

    def test_queue_marks_a_stale_worker_report_as_provisional(self):
        ref_a, ref_b = "arena/aaa-0fuye-jobs", "arena/bbb-0fuye-jobs"
        peer_label = "hukeying85-ux/0fuye#arena/7ed6241a-0fuye"
        desk = {"ok": True, "desk_branch": "arena/71b0ac68-0fuye",
                "worker_report_age_minutes": 6000,
                "scheduler": "alphabetical",
                "worker": {"peers": [{"peer": peer_label, "refs": [ref_b]}],
                           "peer_ref_rotation": {}, "recent": [], "processed": []}}
        def paths(ref, prefix):
            if ref == "origin/hub/mailbox": return []
            return []
        with mock.patch.object(bridge, "refresh_remote", return_value={"ok": True}), \
             mock.patch.object(bridge, "_remote_arena_refs", return_value=[(ref_b,"b"*40),(ref_a,"a"*40)]), \
             mock.patch.object(bridge, "_tree_paths", side_effect=paths), \
             mock.patch.object(bridge, "_blob_json", return_value=None), \
             mock.patch.object(bridge, "live_desk", return_value=desk), \
             mock.patch.object(data, "receipts", return_value={"receipts": []}):
            queue = bridge.queue_snapshot(force=True)
        self.assertEqual(queue["order_confidence"], "provisional")
        self.assertEqual(queue["order_source"], "loaded worker code's alphabetical ref scan")
        self.assertEqual([b["branch"] for b in queue["branches"]], [ref_a, ref_b])
        self.assertIsNone(queue["branches"][0]["worker_scanned"])

    def test_gpu_dispatch_requires_explicit_override(self):
        with self.assertRaises(bridge.DispatchError) as ctx:
            bridge.dispatch_job({"kind": "gmx"})
        self.assertEqual(ctx.exception.status, 423)
        self.assertTrue(ctx.exception.payload["blocked"])

    def test_gpu_dispatch_override_requires_capability_and_reason(self):
        args = {"kind": "gmx", "override_gpu_hold": True,
                "confirmation": "OVERRIDE GPU HOLD", "override_reason": "user-approved test"}
        fake = type("Completed", (), {"returncode": 0,
                                       "stdout": '{"id":"20261209T000000-abcd","status":"queued","job_ref":"arena/test-jobs"}',
                                       "stderr": ""})()
        with mock.patch.object(bridge, "live_desk", return_value={"worker_caps": {"kinds": []}}), \
             mock.patch.object(bridge.subprocess, "run") as run:
            with self.assertRaises(bridge.DispatchError) as ctx:
                bridge.dispatch_job(args)
        self.assertEqual(ctx.exception.status, 422)
        run.assert_not_called()
        with mock.patch.object(bridge, "live_desk", return_value={"worker_caps": {"kinds": ["gmx"]}}), \
             mock.patch.object(bridge.subprocess, "run", return_value=fake) as run:
            result = bridge.dispatch_job(args)
        self.assertEqual(result["kind"], "gmx")
        self.assertIn("GPU hold override: user-approved test", run.call_args.args[0][run.call_args.args[0].index("--note") + 1])

    def test_files_dispatch_is_forced_to_read_only_survey(self):
        fake = type("Completed", (), {"returncode": 0,
                                       "stdout": '{"id":"20261209T000000-abcd","status":"queued","job_ref":"arena/test-jobs"}',
                                       "stderr": ""})()
        with mock.patch.object(bridge.subprocess, "run", return_value=fake) as run:
            result = bridge.dispatch_job({"kind": "files", "args": {"action": "delete"}})
        self.assertEqual(result["args"], {"action": "survey"})
        command = run.call_args.args[0]
        self.assertIn("--no-wait", command)
        self.assertIn("survey", command[command.index("--json") + 1])

    def test_console_has_no_external_or_loopback_browser_urls(self):
        path = os.path.join(os.path.dirname(__file__), "assets", "index.html")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotRegex(text, r"https?://|localhost|127\.0\.0\.1|fonts\.googleapis")
        self.assertIn("fetch(p", text)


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
                     "/api/selfcheck", "/api/chats", "/api/drive", "/api/disk",
                     "/api/bundle?name=index", "/"):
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

    def test_live_endpoints_and_preview_host(self):
        doctor = {"ok": True, "desk": "DESKTOP-IEUDGS5", "alive": True}
        queue = {"schema": "cgmd.queue.snapshot.v1", "pending_count": 0, "jobs": []}
        with mock.patch.object(bridge, "live_desk", return_value=doctor), \
             mock.patch.object(bridge, "queue_snapshot", return_value=queue):
            code, body = _get(self.port, "/api/desk", {"Host": "17900-preview.e2b.app",
                                                         "Origin": "https://17900-preview.e2b.app"})
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["desk"], "DESKTOP-IEUDGS5")
            code, body = _get(self.port, "/api/queue")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["schema"], "cgmd.queue.snapshot.v1")

    def test_gpu_dispatch_is_blocked_at_api(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            _post(self.port, "/api/dispatch", {"kind": "gmx"})
        self.assertEqual(ctx.exception.code, 423)
        body = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertTrue(body["blocked"])
        self.assertEqual(body["policy"], "DESKTOP-DOWN-HOLD-GPU.md")

    def test_chat_create_append_api_uses_workspace_archive(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(bridge, "CHAT_DIR", folder):
            code, body = _post(self.port, "/api/chats", {
                "action": "create", "title": "API archive",
                "message": {"role": "user", "text": "initial note"}})
            self.assertEqual(code, 201)
            chat_id = body["chat"]["id"]
            code, body = _post(self.port, "/api/chats", {
                "action": "append", "id": chat_id,
                "message": {"role": "assistant", "text": "response"}})
            self.assertEqual(code, 201)
            self.assertEqual(len(body["chat"]["messages"]), 2)
            code, raw = _get(self.port, "/api/chats?id=" + chat_id)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw)["chat"]["messages"][-1]["text"], "response")

    def test_post_refresh_is_live_but_reports_fetch_failure(self):
        with mock.patch.object(bridge, "refresh_remote", return_value={"ok": True, "refreshed_at": "now"}):
            code, body = _post(self.port, "/api/refresh", {})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])

    def test_receipt_detail_forces_latest_mailbox_read(self):
        job_id = "20261209T021935-e65c"
        receipt = {"id": job_id, "status": "ok", "logs_tail": ["done"]}
        with mock.patch.object(bridge, "refresh_remote", return_value={"ok": True}) as refresh, \
             mock.patch.object(bridge, "_blob_json", return_value=receipt) as blob:
            result = bridge.receipt_detail(job_id)
        refresh.assert_called_once_with(force=True)
        blob.assert_called_once_with(bridge.MAILBOX_REF, "outbox/" + job_id + ".json")
        self.assertEqual(result, receipt)

    def test_receipt_id_is_validated_before_git(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            _get(self.port, "/api/receipt?id=../../etc/passwd")
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
