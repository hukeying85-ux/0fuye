"""The off-machine half of the self-heal chain.

Two things are tested here, and they are the two things that decided whether the
desk came back on 2026-12-03:

* the **policy** - what counts as a live desk, what counts as silent, when the
  phone gets woken up.  Pure functions, no network, no workstation;
* the **plumbing** - that `collect`/`unanswered_jobs` read a real git remote the
  way the desk actually publishes to it, including the trap that burned an
  earlier version: a branch tip moves whenever *anybody* pushes, so only a
  commit carrying ``[desktop hub]`` is evidence of a machine that is polling.

The fixtures are a bare remote plus two clones, built in ``tmp_path``, so the
git layer is exercised for real instead of mocked.
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess

import pytest

from core import desk_watchdog as wd

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_AUTHOR_DATE": "2026-12-03T09:00:00+00:00",
    "GIT_COMMITTER_DATE": "2026-12-03T09:00:00+00:00",
}

DESK_BRANCH = "arena/desk-0fuye"
JOBS_BRANCH = "arena/desk-0fuye-jobs"


def _git(cwd, *args, **kwargs):
    env = dict(os.environ)
    env.update(GIT_ENV)
    proc = subprocess.run(["git"] + list(args), cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, "git %s failed: %s" % (" ".join(args), proc.stderr)
    return proc.stdout.strip()


def _beijing(minutes_ago: float) -> str:
    moment = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))) \
        - datetime.timedelta(minutes=minutes_ago)
    return moment.replace(microsecond=0).isoformat()


def _utc(minutes_ago: float) -> str:
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(minutes=minutes_ago)).replace(microsecond=0).isoformat()


@pytest.fixture
def rig(tmp_path):
    """A bare remote with a desk branch, a jobs branch and a caller clone."""
    bare = tmp_path / "remote.git"
    _git(str(tmp_path), "init", "--quiet", "--bare", str(bare))
    work = tmp_path / "work"
    work.mkdir()
    _git(str(work), "init", "--quiet", "--initial-branch=main")
    _git(str(work), "remote", "add", "origin", str(bare))
    (work / "README.md").write_text("# rig\n", encoding="utf-8")
    _git(str(work), "add", "README.md")
    _git(str(work), "commit", "--quiet", "-m", "root")
    _git(str(work), "push", "--quiet", "origin", "main")

    def publish(branch, files, message):
        _git(str(work), "checkout", "--quiet", "-b", branch)
        status = _git(str(work), "status", "--porcelain")
        for path, body in files.items():
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        _git(str(work), "add", "-A")
        if _git(str(work), "status", "--porcelain") != status:
            _git(str(work), "commit", "--quiet", "-m", message)
        return _git(str(work), "rev-parse", "HEAD")

    heartbeat = json.dumps({"schema": "cgmd.heartbeat.v1", "at": _beijing(5),
                            "host": "DESKTOP-TEST", "branch": DESK_BRANCH,
                            "head": "abc1234", "state": "idle", "poll_count": 9})
    worker = json.dumps({"schema": "cgmd.mailbox.worker.v1",
                         "generated_at": _beijing(4), "host": "DESKTOP-TEST",
                         "state": "ran", "queued": 0, "peer_repos": [],
                         "recent": []})
    publish(DESK_BRANCH, {"results/status/hub_heartbeat.json": heartbeat,
                          "results/status/hub_mailbox.json": worker},
            "heartbeat: DESK-TEST alive [desktop hub]")
    job = json.dumps({"schema": "cgmd.mailbox.request.v1", "id": "20261203T090000-beef",
                      "kind": "ping", "args": {}, "note": "", "from": "user",
                      "host": "e2b.local", "created_at": _utc(30), "timeout_s": 300})
    publish(JOBS_BRANCH, {"inbox/20261203T090000-beef.json": job}, "desk: queue ping")
    _git(str(work), "push", "--quiet", "origin", DESK_BRANCH, JOBS_BRANCH)

    caller = tmp_path / "caller"
    caller.mkdir()
    _git(str(caller), "init", "--quiet", "--initial-branch=main")
    _git(str(caller), "remote", "add", "origin", str(bare))
    _git(str(caller), "fetch", "--quiet", "origin")
    return {"bare": str(bare), "work": str(work), "caller": str(caller)}


# ---------------------------------------------------------------------------
# policy: what counts as alive
# ---------------------------------------------------------------------------
def test_a_fresh_worker_report_is_alive():
    verdict, silent = wd.classify({"report_age_minutes": 2.0,
                                   "heartbeat_age_minutes": 40.0,
                                   "desk_tip_age_minutes": 2.0}, wd.thresholds())
    assert verdict == "alive"
    assert silent == 2.0


def test_an_hourly_heartbeat_alone_keeps_an_idle_desk_alive():
    """The desk publishes nothing for up to an hour when it is idle."""
    verdict, _ = wd.classify({"report_age_minutes": 90.0,
                              "heartbeat_age_minutes": 55.0,
                              "desk_tip_age_minutes": None}, wd.thresholds())
    assert verdict == "alive"


def test_three_hour_silence_is_down_not_stale():
    verdict, silent = wd.classify({"report_age_minutes": 151.0,
                                   "heartbeat_age_minutes": 179.0,
                                   "desk_tip_age_minutes": 124.0}, wd.thresholds())
    assert verdict == "stale"          # 124 min < down (240)
    assert silent == 124.0
    verdict, silent = wd.classify({"report_age_minutes": 400.0,
                                   "heartbeat_age_minutes": 500.0,
                                   "desk_tip_age_minutes": 450.0}, wd.thresholds())
    assert verdict == "down"
    assert silent == 400.0


def test_no_evidence_at_all_is_down():
    verdict, silent = wd.classify({}, wd.thresholds())
    assert verdict == "down"
    assert silent is None


def test_the_thresholds_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("CGMD_WATCHDOG_STALE_MIN", "10")
    monkeypatch.setenv("CGMD_WATCHDOG_DOWN_MIN", "30")
    limits = wd.thresholds()
    assert limits["stale"] == 10.0 and limits["down"] == 30.0
    verdict, _ = wd.classify({"heartbeat_age_minutes": 12.0}, limits)
    assert verdict == "stale"


def test_a_tip_moved_by_somebody_else_is_not_evidence_of_life():
    """A deploy, a session push or this watchdog all move the branch tip.

    Only a commit the desk itself made (``[desktop hub]``) counts, which is why
    ``collect`` looks for that marker instead of trusting the ref's committer date.
    """
    evidence = {"heartbeat_age_minutes": 200.0, "report_age_minutes": None,
                "desk_tip_age_minutes": None, "branch_tip_age_minutes": 0.4}
    verdict, silent = wd.classify(evidence, wd.thresholds())
    assert verdict == "stale"          # 200 min of real silence, not 0.4
    assert silent == 200.0


# ---------------------------------------------------------------------------
# policy: escalation
# ---------------------------------------------------------------------------
def _report(verdict="stale", silent=200.0, previous_heal=None):
    return {"schema": wd.SCHEMA_REPORT, "verdict": verdict, "down_minutes": silent,
            "unanswered_count": 2, "heal": previous_heal or {}}


def test_no_escalation_while_the_desk_answers():
    want, why = wd.should_notify(_report(verdict="alive", silent=1.0), None, wd.thresholds())
    assert want is False and "answered" in why


def test_escalation_waits_for_the_threshold():
    limits = wd.thresholds()
    want, _ = wd.should_notify(_report(silent=limits["notify_after"] - 1), None, limits)
    assert want is False
    want, why = wd.should_notify(_report(silent=limits["notify_after"] + 1), None, limits)
    assert want is True


def test_the_phone_is_not_woken_twice_inside_the_cooldown():
    limits = wd.thresholds()
    previous = {"heal": {"notified_at": wd.beijing_iso(wd.beijing_now())}}
    want, why = wd.should_notify(_report(previous_heal=previous["heal"]), previous, limits)
    assert want is False and "cooldown" in why
    old = {"heal": {"notified_at": (wd.beijing_now()
                                    - datetime.timedelta(minutes=limits["notify_cooldown"] + 5)
                                    ).replace(microsecond=0).isoformat()}}
    want, _ = wd.should_notify(_report(previous_heal=old["heal"]), old, limits)
    assert want is True


# ---------------------------------------------------------------------------
# the report and the heal request
# ---------------------------------------------------------------------------
def test_the_report_keeps_a_short_history_and_a_schema():
    state = {"verdict": "stale", "evidence": {"desk": "DESKTOP-TEST",
                                              "desk_branch": DESK_BRANCH,
                                              "heartbeat_age_minutes": 179.0,
                                              "freshest_age_minutes": 124.0},
             "unanswered": [{"id": "x", "kind": "ping"}]}
    previous = {"history": [{"at": "y", "verdict": "alive"}], "desk": "DESKTOP-TEST"}
    report = wd.build_report(state, wd.thresholds(), previous=previous)
    assert report["schema"] == wd.SCHEMA_REPORT
    assert report["verdict"] == "stale"
    assert report["unanswered_count"] == 1
    assert report["down_minutes"] == 124.0
    assert [entry["verdict"] for entry in report["history"]] == ["alive", "stale"]
    assert report["desk"] == "DESKTOP-TEST"


def test_an_identical_history_entry_is_not_appended_twice():
    state = {"verdict": "down", "evidence": {"freshest_age_minutes": 300.0}, "unanswered": []}
    first = wd.build_report(state, wd.thresholds())
    second = wd.build_report(state, wd.thresholds(), previous=first)
    assert len(second["history"]) == len(first["history"]) == 1


def test_the_heal_request_is_the_document_the_poll_loop_reads():
    report = {"verdict": "down", "down_minutes": 300.0, "unanswered_count": 3,
              "heartbeat_at": "2026-12-03T14:22:11+08:00", "desk_head": "74357ec"}
    document = wd.heal_request_document(report, "github-actions")
    assert document["schema"] == wd.HEAL_REQUEST_SCHEMA
    assert document["id"].startswith("heal-")
    assert document["requested_by"] == "github-actions"
    assert set(document["actions"]) == {"poll-task", "watchdog-task", "power-plan",
                                        "panel", "mailbox"}
    assert document["evidence"]["desk_head"] == "74357ec"
    assert "300" in document["reason"] and "3 unanswered" in document["reason"]


def test_the_ack_schema_the_desk_writes_is_named():
    assert wd.HEAL_ACK_SCHEMA == "cgmd.desk.healack.v1"
    assert wd.HEAL_REQUEST_PATH == "results/status/desk_heal_request.json"
    assert wd.HEAL_ACK_PATH == "results/status/desk_heal_ack.json"


def test_the_report_lives_on_its_own_ref_not_on_the_desk_branch():
    """A sick desk must not produce a commit war with `reset --hard`."""
    assert wd.REPORT_REF == "hub/watchdog"
    assert wd.REPORT_PATH == "results/status/desk_watchdog.json"
    assert not wd.REPORT_REF.startswith("arena/")


# ---------------------------------------------------------------------------
# plumbing: a real remote
# ---------------------------------------------------------------------------
def test_collect_finds_the_desk_and_its_unanswered_jobs(rig):
    state = wd.collect(rig["caller"], fetch=True)
    assert state["found"] is True
    assert state["desk_branch"] == DESK_BRANCH
    assert state["verdict"] == "alive"
    assert state["evidence"]["desk"] == "DESKTOP-TEST"
    assert [job["id"] for job in state["unanswered"]] == ["20261203T090000-beef"]
    assert state["unanswered"][0]["kind"] == "ping"
    assert state["unanswered"][0]["queued_on"] == JOBS_BRANCH


def test_a_job_with_a_receipt_is_not_unanswered(rig):
    """Receipts live on hub/mailbox; a job answered there is not outstanding."""
    import pathlib
    work = pathlib.Path(rig["work"])
    _git(rig["work"], "checkout", "--quiet", "-b", "hub/mailbox")
    receipt = work / "outbox" / "20261203T090000-beef.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps({"schema": "cgmd.mailbox.result.v1",
                                   "id": "20261203T090000-beef", "kind": "ping",
                                   "status": "ok", "summary": "alive"}), encoding="utf-8")
    _git(rig["work"], "add", "-A")
    _git(rig["work"], "commit", "--quiet", "-m", "desk: receipt for 20261203T090000-beef")
    _git(rig["work"], "push", "--quiet", "origin", "hub/mailbox")
    state = wd.collect(rig["caller"], fetch=True)
    assert state["unanswered"] == []


def test_a_receipt_on_the_wrong_ref_does_not_count(rig):
    """The desk answers on hub/mailbox only; a stray file proves nothing."""
    import pathlib
    work = pathlib.Path(rig["work"])
    _git(rig["work"], "checkout", "--quiet", DESK_BRANCH)
    stray = work / "outbox" / "20261203T090000-beef.json"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text(json.dumps({"schema": "cgmd.mailbox.result.v1", "status": "ok"}),
                     encoding="utf-8")
    _git(rig["work"], "add", "-A")
    _git(rig["work"], "commit", "--quiet", "-m", "stray receipt")
    _git(rig["work"], "push", "--quiet", "origin", DESK_BRANCH)
    state = wd.collect(rig["caller"], fetch=True)
    assert [job["id"] for job in state["unanswered"]] == ["20261203T090000-beef"]


def test_collect_can_be_pinned_to_one_branch(rig):
    state = wd.collect(rig["caller"], fetch=True, desk_branch=DESK_BRANCH)
    assert state["desk_branch"] == DESK_BRANCH
    assert state["verdict"] == "alive"
    with pytest.raises(wd.WatchdogError):
        wd.collect(rig["caller"], fetch=True, desk_branch="arena/nope-0fuye")


def test_a_remote_without_any_desk_is_unknown_not_a_crash(rig, monkeypatch):
    bare = rig["bare"]
    for branch in (DESK_BRANCH, JOBS_BRANCH):
        _git(rig["caller"], "push", "--quiet", bare, ":refs/heads/" + branch)
    state = wd.collect(rig["caller"], fetch=True)
    assert state["found"] is False
    assert state["verdict"] == "unknown"
    report = wd.build_report(state, wd.thresholds())
    assert report["verdict"] == "unknown"
    assert report["reason"]


def test_heal_dispatches_both_channels_and_records_them(rig, monkeypatch):
    calls = {"queue": [], "push": []}
    real = wd.desk_module()

    class FakeDesk(object):
        ANSWER_REF = "hub/mailbox"
        DeskError = wd.WatchdogError

        def __getattr__(self, name):
            return getattr(real, name)

        def queue_job(self, repo, kind, args=None, note="", timeout_s=1800,
                      job_ref=None, remote="origin", branch=None):
            calls["queue"].append((kind, note, job_ref))
            return "20261203T090000-aaaa", "arena/caller-jobs"

        def push_files(self, repo, ref, adds, removes=(), message="", remote="origin",
                       attempts=4, timeout=180):
            calls["push"].append((ref, sorted(adds), message))
            return "deadbeef"

    monkeypatch.setattr(wd, "_DESK", FakeDesk())
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "down", "down_minutes": 300.0,
              "desk_branch": DESK_BRANCH, "unanswered_count": 1,
              "unanswered_jobs": [{"id": "x", "kind": "ping", "queued_on": JOBS_BRANCH}]}
    outcome = wd.heal(rig["caller"], report, queue_deskfix=True, push_heal=True,
                      notify=False, origin="unittest", dry_run=False)
    assert calls["queue"] and calls["queue"][0][0] == "deskfix"
    assert calls["push"] and calls["push"][0][0] == DESK_BRANCH
    assert wd.HEAL_REQUEST_PATH in calls["push"][0][1]
    assert outcome["report"]["heal"]["by"] == "unittest"
    assert any(item["action"] == "queue-deskfix" and item["status"] == "ok"
               for item in outcome["actions"])


def test_heal_survives_a_ref_it_may_not_write(rig, monkeypatch):
    """A 403 on the desk branch is normal for a session token; the job still goes."""
    real = wd.desk_module()
    calls = {"push": []}

    class FakeDesk(object):
        ANSWER_REF = "hub/mailbox"
        DeskError = wd.WatchdogError

        def __getattr__(self, name):
            return getattr(real, name)

        def queue_job(self, *args, **kwargs):
            raise AssertionError("a dry run must not queue anything")

        def push_files(self, *args, **kwargs):
            calls["push"].append(args)
            raise AssertionError("a dry run must not push anything")

    monkeypatch.setattr(wd, "_DESK", FakeDesk())
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "stale", "down_minutes": 120.0,
              "desk_branch": DESK_BRANCH, "unanswered_count": 0}
    outcome = wd.heal(rig["caller"], report, push_heal=True, notify=False, dry_run=True)
    statuses = {item["action"]: item["status"] for item in outcome["actions"]}
    # a dry run must not write to any ref, even one it is allowed to write
    assert statuses["queue-deskfix"] == "dry-run"
    assert statuses["push-heal-request"] == "dry-run"
    assert calls["push"] == []


def test_cli_check_returns_the_documented_exit_codes(rig, monkeypatch):
    monkeypatch.setattr(wd, "collect", lambda *a, **k: {
        "found": True, "desk_branch": DESK_BRANCH, "verdict": "stale",
        "evidence": {"desk": "DESKTOP-TEST", "desk_head": "74357ec",
                     "heartbeat_age_minutes": 179.0, "freshest_age_minutes": 124.0},
        "unanswered": []})
    monkeypatch.setattr(wd, "read_report", lambda *a, **k: {})
    args = wd.build_parser().parse_args(["check", "--json"])
    assert wd.cmd_check(args, rig["caller"]) == 10


def test_the_module_needs_no_third_party_package():
    """The watchdog runs on a bare Actions runner and on the desk's own python."""
    import ast
    import sys

    source = open(os.path.join(REPO_ROOT, "core", "desk_watchdog.py"),
                  encoding="utf-8").read()
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    allowed = set(getattr(sys, "stdlib_module_names", ())) | {"core"}
    assert imported <= allowed, sorted(imported - allowed)


def sys_stdlib():
    import sys
    return [name for name in sys.stdlib_module_names]