#!/usr/bin/env python3
"""The toonflow job: bun, clone, build, and a port that must prove itself."""

import importlib.util
import io
import json
import pathlib
import sys
import types
import zipfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cgmd-hub" / "scripts"


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


models = _load("deploy_models")
tf = _load("deploy_toonflow")


class _Page:
    """What urllib hands back for a GET, with just the bits probe_page reads."""

    def __init__(self, body, status=200):
        self._body = body.encode("utf-8")
        self.status = status

    def read(self, size=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _serve(monkeypatch, body, status=200):
    def fake_urlopen(request, timeout=None):
        return _Page(body, status)

    monkeypatch.setattr(tf.urllib.request, "urlopen", fake_urlopen)


def _bun_zip(path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("bun-windows-x64/bun.exe", b"MZ fake binary")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.getvalue())


def _ready_repo(apps, with_deps=True, with_build=True):
    repo = apps / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "package.json").write_text("{}", encoding="utf-8")
    if with_deps:
        (repo / "node_modules").mkdir(exist_ok=True)
    if with_build:
        (repo / "build" / "server").mkdir(parents=True, exist_ok=True)
        (repo / "build" / "server" / "index.js").write_text("//", encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# bun
# ---------------------------------------------------------------------------
def test_a_bun_that_is_already_here_is_not_downloaded(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    (apps / "tools").mkdir(parents=True)
    (apps / "tools" / "bun.exe").write_bytes(b"MZ")
    monkeypatch.setattr(tf, "bun_version", lambda bun: "1.4.5")
    monkeypatch.setattr(tf.models, "probe", lambda url, timeout=20: pytest.fail("no download"))
    item = tf.install_bun(apps, tmp_path / "work")
    assert item["status"] == "present"
    assert item["version"] == "1.4.5"


def test_a_missing_release_is_a_failure_not_a_truncated_binary(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    monkeypatch.setattr(tf.models, "probe", lambda url, timeout=20: {"status": 404,
                                                                    "length": None})
    monkeypatch.setattr(tf.models, "parallel_download",
                        lambda *a, **k: pytest.fail("nothing to fetch"))
    item = tf.install_bun(apps, tmp_path / "work")
    assert item["status"] == "failed"
    assert "404" in item["errors"][0]
    assert not (apps / "tools" / "bun.exe").exists()


def test_the_binary_is_taken_out_of_the_release_zip(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    work = tmp_path / "work"
    work.mkdir(parents=True)
    _bun_zip(work / "bun-windows-x64.zip")
    monkeypatch.setattr(tf, "bun_version", lambda bun: "1.4.5")
    item = tf.install_bun(apps, work)
    assert item["status"] == "downloaded"
    assert (apps / "tools" / "bun.exe").read_bytes() == b"MZ fake binary"


def test_a_binary_that_will_not_run_is_not_called_installed(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    work = tmp_path / "work"
    work.mkdir(parents=True)
    _bun_zip(work / "bun-windows-x64.zip")
    monkeypatch.setattr(tf, "bun_version", lambda bun: None)
    item = tf.install_bun(apps, work)
    assert item["status"] == "failed"
    assert "--version" in item["errors"][0]


# ---------------------------------------------------------------------------
# repo, deps, build
# ---------------------------------------------------------------------------
def test_an_existing_clone_is_left_alone(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _ready_repo(apps)
    monkeypatch.setattr(tf, "_run", lambda *a, **k: pytest.fail("no git"))
    item = tf.ensure_repo(apps)
    assert item["status"] == "present"


def test_a_failed_clone_reports_gits_own_words(monkeypatch, tmp_path):
    monkeypatch.setattr(tf.shutil, "which", lambda name: "git")
    monkeypatch.setattr(tf, "_run", lambda cmd, **k: {"exit_code": 128, "seconds": 1.0,
                                                     "stdout_tail": [""],
                                                     "stderr_tail": ["fatal: could not "
                                                                     "read from remote"]})
    item = tf.ensure_repo(tmp_path / "apps")
    assert item["status"] == "failed"
    assert "could not read from remote" in item["errors"][0]


def test_the_clone_uses_a_shallow_checkout(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = [str(part) for part in cmd]
        (tmp_path / "apps" / "repo").mkdir(parents=True, exist_ok=True)
        (tmp_path / "apps" / "repo" / "package.json").write_text("{}", encoding="utf-8")
        return {"exit_code": 0, "seconds": 2.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(tf.shutil, "which", lambda name: "git")
    monkeypatch.setattr(tf, "_run", fake_run)
    item = tf.ensure_repo(tmp_path / "apps")
    assert item["status"] == "downloaded"
    assert seen["cmd"][:3] == ["git", "clone", "--depth"]


def test_deps_and_build_are_skipped_when_their_markers_exist(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _ready_repo(apps)
    monkeypatch.setattr(tf, "_run", lambda *a, **k: pytest.fail("nothing to run"))
    assert tf.install_deps(apps, tmp_path / "bun")["status"] == "present"
    assert tf.build_server(apps, tmp_path / "bun")["status"] == "present"


def test_a_build_that_exits_zero_without_its_output_is_a_failure(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    repo = _ready_repo(apps, with_build=False)
    monkeypatch.setattr(tf, "_run", lambda cmd, **k: {"exit_code": 0, "seconds": 3.0,
                                                     "stdout_tail": [""], "stderr_tail": [""]})
    item = tf.build_server(apps, tmp_path / "bun")
    assert item["status"] == "failed"
    assert "build/server/index.js" in item["errors"][0]
    assert repo.exists()


# ---------------------------------------------------------------------------
# deadlines: a run that stops early must be resumable, not broken
# ---------------------------------------------------------------------------
def test_every_stage_defers_instead_of_starting_work_it_cannot_finish(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    monkeypatch.setattr(tf, "expired", lambda deadline: deadline is not None)
    monkeypatch.setattr(tf.models, "probe", lambda url, timeout=20: {"status": 200,
                                                                    "length": 40_000_000})
    monkeypatch.setattr(tf.models, "parallel_download",
                        lambda *a, **k: pytest.fail("too late to start a download"))
    monkeypatch.setattr(tf.shutil, "which", lambda name: "git")
    monkeypatch.setattr(tf, "_run", lambda *a, **k: pytest.fail("too late to run git"))
    assert tf.install_bun(apps, tmp_path / "work", deadline=1.0)["status"] == "deferred"
    assert tf.ensure_repo(apps, deadline=1.0)["status"] == "deferred"
    assert tf.install_deps(apps, tmp_path / "bun", deadline=1.0)["status"] == "deferred"
    assert tf.build_server(apps, tmp_path / "bun", deadline=1.0)["status"] == "deferred"


def test_a_deferred_install_is_not_a_failure(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    monkeypatch.setattr(tf, "install_bun",
                        lambda *a, **k: {"name": "bun", "status": "deferred",
                                         "missing_bytes": 10})
    receipt = tf.install(apps, tmp_path / "work")
    assert receipt["ok"] is True
    assert receipt["deferred"] == ["bun"]
    assert "waiting for the next run" in receipt["summary"]


def test_install_stops_at_the_stage_that_did_not_finish(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    monkeypatch.setattr(tf, "install_bun",
                        lambda *a, **k: {"name": "bun", "status": "downloaded",
                                         "version": "1.4.5"})
    monkeypatch.setattr(tf, "find_bun", lambda apps: pathlib.Path("/bin/bun"))
    monkeypatch.setattr(tf, "ensure_repo",
                        lambda *a, **k: {"name": "repo", "status": "failed",
                                         "errors": ["fatal: nope"]})
    monkeypatch.setattr(tf, "install_deps", lambda *a, **k: pytest.fail("kept going"))
    receipt = tf.install(apps, tmp_path / "work")
    assert receipt["ok"] is False
    assert [item["name"] for item in receipt["items"]] == ["bun", "repo"]
    assert "failed: repo" in receipt["summary"]


# ---------------------------------------------------------------------------
# the port: ours or nobody's
# ---------------------------------------------------------------------------
def test_port_3000_is_only_ours_when_the_page_says_toonflow(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _ready_repo(apps)
    monkeypatch.setattr(tf.shutil, "which", lambda name: "/bin/bun")
    monkeypatch.setattr(tf, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(tf, "probe_page", lambda *a, **k: {
        "url": "http://127.0.0.1:3000/", "status": 200, "title": "Grafana",
        "is_toonflow": False, "evidence": "Grafana"})
    item = tf.start_server(apps, tmp_path / "work", pathlib.Path("/bin/bun"))
    assert item["status"] == "failed"
    assert "not Toonflow" in item["errors"][0]


def test_a_port_that_already_serves_toonflow_is_adopted(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _ready_repo(apps)
    monkeypatch.setattr(tf, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(tf, "probe_page", lambda *a, **k: {
        "status": 200, "title": "Toonflow", "is_toonflow": True, "evidence": "Toonflow"})
    item = tf.start_server(apps, tmp_path / "work", pathlib.Path("/bin/bun"))
    assert item["status"] == "present"
    assert item["title"] == "Toonflow"


def test_probe_page_reads_the_title_and_insists_on_the_name(monkeypatch):
    _serve(monkeypatch, "<html><head><title>Toonflow 漫剧</title></head></html>")
    page = tf.probe_page()
    assert page["is_toonflow"] is True
    assert page["title"] == "Toonflow 漫剧"


def test_probe_page_says_not_ours_when_the_body_is_foreign(monkeypatch):
    _serve(monkeypatch, "<html><title>Open WebUI</title></html>")
    page = tf.probe_page()
    assert page["is_toonflow"] is False
    assert page["title"] == "Open WebUI"


def test_probe_page_reports_a_server_that_is_not_answering(monkeypatch):
    def boom(request, timeout=None):
        raise tf.urllib.error.URLError("connection refused")

    monkeypatch.setattr(tf.urllib.request, "urlopen", boom)
    page = tf.probe_page()
    assert page["is_toonflow"] is False
    assert "not answering" in page["evidence"]
    assert page["status"] == 0


def test_the_server_is_started_detached_and_its_pid_is_remembered(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _ready_repo(apps)
    work = tmp_path / "work"
    started = {}

    class FakeProcess:
        pid = 4242

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        started["cmd"] = [str(part) for part in cmd]
        started["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(tf, "port_open", lambda *a, **k: False)
    monkeypatch.setattr(tf.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tf, "probe_page", lambda *a, **k: {"is_toonflow": False, "title": ""})
    monkeypatch.setattr(tf.time, "sleep", lambda seconds: None)
    ticks = iter(range(0, 300, 3))
    monkeypatch.setattr(tf.time, "time", lambda: float(next(ticks)))
    item = tf.start_server(apps, work, pathlib.Path("/bin/bun"), wait=6)
    assert started["cmd"] == ["/bin/bun", "run", "start:server"]
    assert started["kwargs"]["cwd"] == str(apps / "repo")
    assert item["pid"] == 4242
    assert json.loads((work / "toonflow-state.json").read_text())["pid"] == 4242


def test_start_refuses_before_the_server_is_built(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _ready_repo(apps, with_build=False)
    monkeypatch.setattr(tf, "find_bun", lambda apps: pathlib.Path("/bin/bun"))
    monkeypatch.setattr(tf.subprocess, "Popen", lambda *a, **k: pytest.fail("no start"))
    with pytest.raises(tf.ToonflowError) as caught:
        tf.start(apps, tmp_path / "work")
    assert "not built" in str(caught.value)


# ---------------------------------------------------------------------------
# the receipt
# ---------------------------------------------------------------------------
def test_a_crash_still_writes_what_the_stages_proved(monkeypatch, tmp_path):
    monkeypatch.setattr(tf, "survey", lambda apps, work: {"action": "survey", "ok": True,
                                                          "summary": "survey ok"})
    monkeypatch.setattr(tf, "install", lambda apps, work, **k: {
        "action": "install", "ok": True, "items": [], "deferred": [], "summary": "install ok"})

    def boom(*a, **k):
        raise RuntimeError("no bun for you")

    monkeypatch.setattr(tf, "start", boom)
    out = tmp_path / "receipt.json"
    code = tf.main(["--action", "auto", "--apps", str(tmp_path / "apps"),
                    "--work", str(tmp_path / "work"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1
    assert "RuntimeError" in receipt["error"]
    assert [stage["action"] for stage in receipt["stages"]] == ["survey", "install"]


def test_auto_starts_only_after_a_complete_install(monkeypatch, tmp_path):
    monkeypatch.setattr(tf, "survey", lambda apps, work: {"action": "survey", "ok": True,
                                                          "summary": "survey ok"})
    monkeypatch.setattr(tf, "install", lambda apps, work, **k: {
        "action": "install", "ok": True, "items": [], "deferred": ["deps"],
        "summary": "install: 3/4 step(s) ready; waiting for the next run: deps"})
    monkeypatch.setattr(tf, "start", lambda *a, **k: pytest.fail("not before the deps"))
    out = tmp_path / "receipt.json"
    code = tf.main(["--action", "auto", "--apps", str(tmp_path / "apps"),
                    "--work", str(tmp_path / "work"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0                      # waiting is progress
    assert receipt["deferred"] == ["deps"]
    assert [stage["action"] for stage in receipt["stages"]] == ["survey", "install"]


def test_auto_reports_the_url_it_ends_up_serving(monkeypatch, tmp_path):
    monkeypatch.setattr(tf, "survey", lambda apps, work: {"action": "survey", "ok": True,
                                                          "summary": "survey ok"})
    monkeypatch.setattr(tf, "install", lambda apps, work, **k: {
        "action": "install", "ok": True, "items": [], "deferred": [], "summary": "install ok"})
    monkeypatch.setattr(tf, "start", lambda *a, **k: {
        "action": "start", "ok": True, "port": 3000, "items": [],
        "summary": "start: port 3000 serving Toonflow (Toonflow)"})
    out = tmp_path / "receipt.json"
    code = tf.main(["--action", "auto", "--apps", str(tmp_path / "apps"),
                    "--work", str(tmp_path / "work"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert [stage["action"] for stage in receipt["stages"]] == ["survey", "install", "start"]
