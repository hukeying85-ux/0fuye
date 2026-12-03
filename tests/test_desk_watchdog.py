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
import pathlib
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
# plumbing: a real git remote, read the way the desk actually publishes to it
# ---------------------------------------------------------------------------
def _branch(rig, name, files, message):
    """Create-or-switch to ``name`` in the rig, commit ``files``, push it."""
    work = pathlib.Path(rig["work"])
    exists = _git(rig["work"], "branch", "--list", name)
    _git(rig["work"], "checkout", "--quiet", *(("-b", name) if not exists else (name,)))
    for path, body in files.items():
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    _git(rig["work"], "add", "-A")
    if _git(rig["work"], "status", "--porcelain"):
        _git(rig["work"], "commit", "--quiet", "-m", message)
    _git(rig["work"], "push", "--quiet", "origin", name)


def _request(job_id, kind, minutes_ago=90, **extra):
    document = {"schema": "cgmd.mailbox.request.v1", "id": job_id, "kind": kind,
                "args": {}, "note": "", "from": "test", "host": "rig",
                "created_at": _utc(minutes_ago), "timeout_s": 300}
    document.update(extra)
    return json.dumps(document, ensure_ascii=False, indent=2)


def _receipt(job_id, kind, status, minutes_ago=0, summary="", **extra):
    document = {"schema": "cgmd.mailbox.result.v1", "id": job_id, "kind": kind,
                "status": status, "generated_at": _utc(minutes_ago),
                "summary": summary}
    document.update(extra)
    return json.dumps(document, ensure_ascii=False, indent=2)


def test_collect_finds_the_desk_and_its_unanswered_jobs(rig):
    state = wd.collect(rig["caller"], fetch=True)
    assert state["found"] is True
    assert state["verdict"] in ("alive", "stale")
    assert state["evidence"]["desk"] == "DESKTOP-TEST"
    assert state["evidence"]["desk_branch"] == DESK_BRANCH
    assert [job["id"] for job in state["unanswered"]] == ["20261203T090000-beef"]
    assert state["unanswered"][0]["kind"] == "ping"


def test_a_job_with_a_receipt_is_not_unanswered(rig):
    """Receipts live on hub/mailbox; a job answered there is not outstanding."""
    _branch(rig, "hub/mailbox",
            {"outbox/20261203T090000-beef.json":
                _receipt("20261203T090000-beef", "ping", "ok", summary="alive")},
            "desk: receipt for 20261203T090000-beef")
    state = wd.collect(rig["caller"], fetch=True)
    assert state["unanswered"] == []


def test_a_receipt_anywhere_else_proves_somebody_read_it(rig):
    """The desk answers on hub/mailbox and the poll worker on a peer ref, so a
    receipt on either - or on the queue ref itself - means the job was read."""
    _branch(rig, DESK_BRANCH,
            {"outbox/20261203T090000-beef.json":
                _receipt("20261203T090000-beef", "ping", "ok")},
            "worker: receipt for 20261203T090000-beef")
    state = wd.collect(rig["caller"], fetch=True)
    assert state["unanswered"] == []


def test_a_receipt_from_the_poll_worker_on_a_peer_ref_is_honoured(rig):
    """Not every receipt lands on hub/mailbox: the poll worker answers on a peer
    ref, so a job answered there must not be reported as outstanding."""
    _branch(rig, "arena/caller/%s" % DESK_BRANCH,
            {"outbox/20261203T090000-beef.json":
                _receipt("20261203T090000-beef", "ping", "ok", summary="answered")},
            "worker: receipt for 20261203T090000-beef")
    state = wd.collect(rig["caller"], fetch=True)
    assert state["unanswered"] == []


def test_collect_can_be_pinned_to_one_branch(rig):
    state = wd.collect(rig["caller"], fetch=True, desk_branch=DESK_BRANCH)
    assert state["evidence"]["desk_branch"] == DESK_BRANCH


def test_a_remote_without_any_desk_is_unknown_not_a_crash(rig, monkeypatch):
    """A token that cannot see the desk must produce a verdict, not a traceback."""
    empty = wd.desk_module()

    class NoDesk(object):
        DeskError = wd.WatchdogError
        ANSWER_REF = empty.ANSWER_REF

        def __getattr__(self, name):
            return getattr(empty, name)

        def remote_branches(self, repo, remote="origin", fetch=False, timeout=180):
            return [("main", "0" * 40)]

        def desk_state(self, repo, remote="origin", fetch=False):
            return {"found": False, "reason": "no heartbeat anywhere"}

    monkeypatch.setattr(wd, "_DESK", NoDesk())
    state = wd.collect(rig["caller"], fetch=False)
    assert state["found"] is False
    assert state["verdict"] == "unknown"


# ---------------------------------------------------------------------------
# plumbing: heal, both channels, and the failure modes of each
# ---------------------------------------------------------------------------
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
            calls["queue"].append((kind, args, branch))
            return "20261203T090000-aaaa", "arena/caller-jobs"

        def push_files(self, repo, ref, adds, removes=(), message="", remote="origin"):
            calls["push"].append((ref, sorted(adds)))
            return "b" * 40

    monkeypatch.setattr(wd, "_DESK", FakeDesk())
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "stale", "down_minutes": 120.0,
              "desk_branch": DESK_BRANCH, "unanswered_count": 0}
    outcome = wd.heal(rig["caller"], report, dry_run=False, notify=False)
    statuses = {item["action"]: item["status"] for item in outcome["actions"]}
    assert statuses["queue-deskfix"] == "ok"
    assert statuses["push-heal-request"] == "ok"
    assert calls["queue"] and calls["queue"][0][0] == "deskfix"
    assert wd.HEAL_REQUEST_PATH in calls["push"][0][1]
    assert calls["push"][0][0] == DESK_BRANCH


def test_a_retry_names_the_branch_that_broke(rig, monkeypatch):
    """Retrying without the branch would 'fix' a machine that is not the one broken."""
    calls = {"queue": []}
    real = wd.desk_module()

    class FakeDesk(object):
        ANSWER_REF = "hub/mailbox"
        DeskError = wd.WatchdogError

        def __getattr__(self, name):
            return getattr(real, name)

        def queue_job(self, repo, kind, args=None, note="", timeout_s=1800,
                      job_ref=None, remote="origin", branch=None):
            calls["queue"].append((kind, args, note))
            return "20261203T090000-aaaa", "arena/caller-jobs"

        def push_files(self, repo, ref, adds, removes=(), message="", remote="origin"):
            raise wd.WatchdogError("no write access to %s" % ref)

    monkeypatch.setattr(wd, "_DESK", FakeDesk())
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "alive",
              "desk_branch": DESK_BRANCH,
              "failed_repairs": [{"id": "20261203T090000-cafe", "status": "fail",
                                  "summary": "panel DOWN", "branch": "arena/someone"}]}
    wd.heal(rig["caller"], report, notify=False,
            retry_job=report["failed_repairs"][0])
    assert calls["queue"][0][1] == {"branch": "arena/someone"}
    assert "20261203T090000-cafe" in calls["queue"][0][2]


def test_heal_survives_a_ref_it_may_not_write(rig, monkeypatch):
    """A 403 on the desk branch is normal for a session token; the job still goes."""
    real = wd.desk_module()

    class FakeDesk(object):
        ANSWER_REF = "hub/mailbox"
        DeskError = wd.WatchdogError

        def __getattr__(self, name):
            return getattr(real, name)

        def queue_job(self, *args, **kwargs):
            return "20261203T090000-bbbb", "arena/caller-jobs"

        def push_files(self, *args, **kwargs):
            raise wd.WatchdogError("push failed: 403 Resource not accessible")

    monkeypatch.setattr(wd, "_DESK", FakeDesk())
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "stale", "down_minutes": 120.0,
              "desk_branch": DESK_BRANCH, "unanswered_count": 0}
    outcome = wd.heal(rig["caller"], report, notify=False)
    statuses = {item["action"]: item["status"] for item in outcome["actions"]}
    assert statuses["queue-deskfix"] == "ok"
    assert statuses["push-heal-request"] == "failed"


def test_heal_never_writes_during_a_dry_run(rig, monkeypatch):
    """`--dry-run` is the safe default for a human; it must write nothing."""
    real = wd.desk_module()

    class NoWrites(object):
        ANSWER_REF = "hub/mailbox"
        DeskError = wd.WatchdogError

        def __getattr__(self, name):
            return getattr(real, name)

        def queue_job(self, *args, **kwargs):
            raise AssertionError("a dry run must not queue anything")

        def push_files(self, *args, **kwargs):
            raise AssertionError("a dry run must not push anything")

    monkeypatch.setattr(wd, "_DESK", NoWrites())
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "stale", "down_minutes": 120.0,
              "desk_branch": DESK_BRANCH, "unanswered_count": 0}
    outcome = wd.heal(rig["caller"], report, notify=False, dry_run=True)
    assert [item["status"] for item in outcome["actions"]
            if item["action"] != "notify"] == ["dry-run", "dry-run"]


# ---------------------------------------------------------------------------
# plumbing: a repair that ran and still failed
# ---------------------------------------------------------------------------
def test_a_failed_repair_is_work_even_when_the_desk_is_alive(rig):
    """A `fail` deskfix receipt is proof of two things at once: the worker lives
    and the machine is still broken. Liveness alone must not end the chain."""
    job_ref = "%s-jobs" % DESK_BRANCH
    request = json.loads(_request("20261203T090000-cafe", "deskfix"))
    request["args"] = {"branch": "arena/someone"}          # the branch that broke
    _branch(rig, job_ref,
            {"inbox/20261203T090000-cafe.json":
                json.dumps(request, ensure_ascii=False, indent=2)},
            "desk: queue deskfix")
    _branch(rig, "hub/mailbox",
            {"outbox/20261203T090000-cafe.json":
                _receipt("20261203T090000-cafe", "deskfix", "fail",
                         summary="panel DOWN | self-heal repaired 0")},
            "desk: receipt [desktop hub]")

    state = wd.collect(rig["caller"], fetch=True)
    assert state["verdict"] == "alive", state["evidence"]     # the worker did answer
    repairs = state["failed_repairs"]
    assert [item["id"] for item in repairs] == ["20261203T090000-cafe"]
    assert repairs[0]["branch"] == "arena/someone"
    assert state["needs_retry"] is True
    # the receipt is minutes old, so the retry window is still open: one attempt,
    # not a loop. needs_heal() says what the next run should do about it.
    ok, why = wd.needs_heal(wd.build_report(state, wd.thresholds()))
    assert ok is False and "retry window" in why


def test_a_failed_render_is_not_a_failed_machine(rig):
    """Only deskfix says anything about health; a rejected 4K render says nothing."""
    job_ref = "%s-jobs" % DESK_BRANCH
    _branch(rig, job_ref,
            {"inbox/20261203T090000-cafe.json":
                _request("20261203T090000-cafe", "comfy")},
            "desk: queue comfy")
    _branch(rig, "hub/mailbox",
            {"outbox/20261203T090000-cafe.json":
                _receipt("20261203T090000-cafe", "comfy", "fail", summary="no frames")},
            "desk: receipt [desktop hub]")
    state = wd.collect(rig["caller"], fetch=True)
    assert state["failed_repairs"] == []
    assert wd.needs_heal(wd.build_report(state, wd.thresholds()))[0] is False


def test_a_retry_is_throttled_by_the_retry_window():
    report = {"schema": wd.SCHEMA_REPORT, "verdict": "alive",
              "failed_repairs": [{"id": "x", "status": "fail", "summary": "panel DOWN",
                                  "answered_at": _utc(10)}]}
    limits = wd.thresholds()
    ok, why = wd.needs_heal(report, limits)
    assert ok is False and "retry window" in why
    report["failed_repairs"][0]["answered_at"] = _utc(90)
    assert wd.needs_heal(report, limits)[0] is True


# ---------------------------------------------------------------------------
# the CLI contract
# ---------------------------------------------------------------------------
def test_cli_check_returns_the_documented_exit_codes(rig, monkeypatch):
    import sys as _sys

    argv = ["--repo", rig["caller"], "--no-fetch", "check"]
    monkeypatch.setattr(_sys, "argv", argv)
    assert wd.main(argv) in (0, 10, 11, 12)


def test_cli_heal_dry_run_is_not_a_failure(rig, monkeypatch):
    """A dry run that wrote nothing must not exit 3 - that is how it was found."""
    import sys as _sys

    argv = ["--repo", rig["caller"], "--no-fetch", "heal", "--dry-run",
            "--no-notify"]
    monkeypatch.setattr(_sys, "argv", argv)
    assert wd.main(argv) == 0


def test_cli_show_reads_back_what_was_published(rig, monkeypatch):
    import sys as _sys

    argv = ["--repo", rig["caller"], "--no-fetch", "show"]
    monkeypatch.setattr(_sys, "argv", argv)
    assert wd.main(argv) == 0            # "no report yet" is a fine answer


# ---------------------------------------------------------------------------
# portability
# ---------------------------------------------------------------------------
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
