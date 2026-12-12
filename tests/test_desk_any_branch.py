"""The client that lets *every* branch reach the desk.

Built on a real bare remote plus real clones, so the plumbing a session actually
performs is exercised: publish a job on ``arena/<branch>-jobs``, read the receipt
from ``hub/mailbox``, and never touch the caller's work tree or HEAD.

The fixtures under ``tests/fixtures/mailbox`` are byte-for-byte receipts from the
live desk (DESKTOP-IEUDGS5, 2026-10-30), which keeps the parser honest about the
shape of real traffic instead of the shape we wish it had.
"""

import ast
import datetime
import importlib.util
import json
import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DESK_PATH = os.path.join(REPO_ROOT, "tools", "desk.py")
FIXTURES = os.path.join(REPO_ROOT, "tests", "fixtures", "mailbox")

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}

WORKER_PATH = "skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1"

NEW_WORKER = """function Invoke-JobPing { }
function Invoke-JobFiles { }
function Get-PeerRefs {
    param($Peer)
    Invoke-Git -GitArgs @('ls-remote', '--heads', $Peer.Url, 'refs/heads/arena/*')
}
switch ($kind) {
    'ping'      { return Invoke-JobPing }
    'files'     { return Invoke-JobFiles -JobArgs $jobArgs }
}
"""

OLD_WORKER = """function Invoke-JobPing { }
switch ($kind) {
    'ping'      { return Invoke-JobPing }
    'pipeline'  { return [ordered]@{ status = 'unsupported'; summary = 'not loaded' } }
}
"""


def _load_client():
    spec = importlib.util.spec_from_file_location("desk_client", DESK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


desk = _load_client()


def _git(cwd, *args, date=None):
    env = dict(os.environ)
    env.update(GIT_ENV)
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    proc = subprocess.run(["git"] + list(args), cwd=str(cwd), env=env,
                          capture_output=True, text=True)
    assert proc.returncode == 0, "git %s failed: %s" % (" ".join(args),
                                                        proc.stdout + proc.stderr)
    return proc.stdout


def _write(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _commit_all(seed, message, date=None):
    _git(seed, "add", "-A")
    _git(seed, "commit", "--quiet", "--allow-empty", "-m", message, date=date)


def _publish(seed, branch, files, message="add files", date=None):
    """Create/refresh ``branch`` in the seed clone and push it."""
    _git(seed, "checkout", "--quiet", "-B", branch)
    for rel, text in files.items():
        _write(os.path.join(seed, rel), text)
    _commit_all(seed, message, date=date)
    _git(seed, "push", "--quiet", "origin", branch)


@pytest.fixture()
def rig(tmp_path):
    """Bare remote + seed + one clone checked out on an arena session branch."""
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, "init", "--bare", "--quiet")

    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "--quiet")
    _write(str(seed / "README.md"), "seed\n")
    _commit_all(seed, "seed")
    _git(seed, "branch", "-M", "main")
    _git(seed, "remote", "add", "origin", str(remote))
    _git(seed, "push", "--quiet", "origin", "main")
    _git(remote, "symbolic-ref", "HEAD", "refs/heads/main")

    _publish(seed, "arena/sess-1", {"notes/session.md": "an arena session branch\n"})

    agent = tmp_path / "agent"
    _git(tmp_path, "clone", "--quiet", str(remote), str(agent))
    _git(agent, "checkout", "--quiet", "arena/sess-1")
    return {"remote": str(remote), "seed": str(seed), "agent": str(agent), "tmp": tmp_path}


def _answer(rig, job_id, status="ok", summary="DESKTOP alive", kind="ping"):
    """Play the desk: publish one receipt into hub/mailbox and nothing else."""
    payload = {
        "schema": "cgmd.mailbox.result.v1",
        "id": job_id,
        "kind": kind,
        "status": status,
        "summary": summary,
        "seconds": 0.42,
        "worker": "FAKE-DESK",
        "finished_at": desk._now_stamp(),
    }
    desk.push_files(rig["seed"], "hub/mailbox",
                    {"outbox/%s.json" % job_id: json.dumps(payload).encode("utf-8")},
                    (), "mailbox: answer %s" % job_id)
    return payload


# ---------------------------------------------------------------------------
# naming: the job ref must stay inside the only glob the desk scans
# ---------------------------------------------------------------------------
def test_job_ref_stays_under_the_arena_glob():
    assert desk.job_ref_for("arena/7a7d9004-0fuye") == "arena/7a7d9004-0fuye-jobs"
    assert desk.job_ref_for("arena/7a7d9004-0fuye").startswith("arena/")
    # any branch name still ends up somewhere the scan will look
    for branch in ("main", "feature/topic", "weird name/x", ""):
        assert desk.job_ref_for(branch).startswith("arena/")
    for branch in ("feature/topic", "weird name/x", ""):
        assert " " not in desk.job_ref_for(branch)
    assert desk.job_ref_for("arena/x", "custom/ref") == "custom/ref"


# ---------------------------------------------------------------------------
# queueing
# ---------------------------------------------------------------------------
def test_queue_publishes_on_the_job_ref_without_touching_the_work_tree(rig):
    agent, remote = rig["agent"], rig["remote"]
    head_before = _git(agent, "rev-parse", "HEAD").strip()
    status_before = _git(agent, "status", "--porcelain")

    job_id, ref = desk.queue_job(agent, "ping", {"dry": True}, "unit test", 60)

    assert ref == "arena/sess-1-jobs"
    assert _git(agent, "rev-parse", "HEAD").strip() == head_before
    assert _git(agent, "status", "--porcelain") == status_before
    assert _git(agent, "ls-files", "inbox").strip() == ""  # nothing staged locally

    _git(agent, "fetch", "--quiet", "origin")
    names = _git(agent, "ls-tree", "-r", "--name-only", "origin/%s" % ref).split()
    assert "inbox/%s.json" % job_id in names

    raw = _git(agent, "show", "origin/%s:inbox/%s.json" % (ref, job_id))
    request = json.loads(raw)
    assert request["schema"] == "cgmd.mailbox.request.v1"
    assert request["id"] == job_id
    assert request["kind"] == "ping"
    assert request["args"] == {"dry": True}
    assert request["note"] == "unit test"
    assert request["timeout_s"] == 60
    # the desk compares timestamps, so the stamp has to carry an offset
    assert request["created_at"].endswith("+00:00")


def test_queue_is_idempotent_across_two_jobs(rig):
    agent = rig["agent"]
    first, ref = desk.queue_job(agent, "ping", {}, "one", 60)
    second, _ = desk.queue_job(agent, "ping", {}, "two", 60)
    assert first != second
    _git(agent, "fetch", "--quiet", "origin")
    names = _git(agent, "ls-tree", "-r", "--name-only", "origin/%s" % ref).split()
    assert "inbox/%s.json" % first in names
    assert "inbox/%s.json" % second in names


# ---------------------------------------------------------------------------
# the round trip
# ---------------------------------------------------------------------------
def test_round_trip_reads_the_receipt_the_desk_publishes(rig):
    agent = rig["agent"]
    job_id, ref = desk.queue_job(agent, "ping", {}, "round trip", 60)

    _answer(rig, job_id, summary="DESKTOP-IEUDGS5 alive, gmx 2025.1")

    answer = desk.wait_for(agent, job_id, ref, timeout=30, interval=1, verbose=False)
    assert answer["status"] == "ok"
    assert "gmx 2025.1" in answer["summary"]
    assert desk._receipt_line(answer).startswith("[ok]")

    jobs = desk.list_jobs(agent, ref)
    assert [job["id"] for job in jobs] == [job_id]
    assert jobs[0]["status"] == "ok"


def test_wait_distinguishes_timeout_from_lost(rig):
    agent = rig["agent"]
    job_id, ref = desk.queue_job(agent, "ping", {}, "nobody answers", 1)

    timeout = desk.wait_for(agent, job_id, ref, timeout=1, interval=1, verbose=False)
    assert timeout["status"] == "timeout"
    assert "still queued" in timeout["summary"]

    desk.push_files(agent, ref, {}, ["inbox/%s.json" % job_id], "desk: drop the request")
    lost = desk.wait_for(agent, job_id, ref, timeout=1, interval=1, verbose=False)
    assert lost["status"] == "lost"


def test_run_cli_returns_nonzero_when_the_desk_says_fail(rig):
    agent = rig["agent"]
    # the desk answers "fail" -> the CLI has to surface that as an exit code
    original_queue = desk.queue_job

    def queue_then_answer(*args, **kwargs):
        job_id, ref = original_queue(*args, **kwargs)
        _answer(rig, job_id, status="fail", summary="selfcheck: 2 fail")
        return job_id, ref

    desk.queue_job = queue_then_answer
    try:
        code = desk.main(["--repo", agent, "run", "selfcheck", "--timeout", "30"])
    finally:
        desk.queue_job = original_queue
    assert code == 1


# ---------------------------------------------------------------------------
# reconnaissance: which branch can be seen by the loaded worker
# ---------------------------------------------------------------------------
def _stamp(minutes_ago=0):
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
    return moment.astimezone(datetime.timezone(datetime.timedelta(hours=8))).strftime(
        "%Y-%m-%dT%H:%M:%S+08:00")


def test_matrix_flags_the_scan_and_the_desk_branch(rig):
    seed = rig["seed"]
    _publish(seed, "arena/new-worker", {WORKER_PATH: NEW_WORKER})
    _publish(seed, "arena/old-worker", {WORKER_PATH: OLD_WORKER})
    _publish(seed, "arena/desk", {
        WORKER_PATH: OLD_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(2), "host": "FAKE-DESK",
             "branch": "arena/desk", "head": "abc1234", "state": "idle"}),
        "results/status/hub_mailbox.json": json.dumps(
            {"schema": "cgmd.mailbox.worker.v1", "queued": 0, "allow_shell": False,
             "peer_repos": ["hukeying85-ux/0fuye#arena/sess-1"]}),
    }, message="desk branch")

    report = desk.matrix(rig["agent"], fetch=True)
    rows = {row["branch"]: row for row in report["branches"]}

    assert rows["arena/new-worker"]["arena_scan"] is True
    assert rows["arena/old-worker"]["arena_scan"] is False
    assert rows["arena/desk"]["desk_branch"] is True
    assert rows["arena/desk"]["arena_scan"] is False
    assert report["desk"]["alive"] is True
    assert report["desk"]["all_branches"] is False  # the loaded worker is old
    assert report["desk"]["caps"]["pipeline"] is False


def test_desk_state_trusts_the_dispatch_table_not_a_string(rig):
    """An ``unsupported`` stub mentioning 'pipeline' is still no pipeline."""
    _publish(rig["seed"], "arena/stub", {WORKER_PATH: OLD_WORKER})
    _git(rig["agent"], "fetch", "--quiet", "origin")
    sha = _git(rig["agent"], "rev-parse", "origin/arena/stub").strip()
    caps = desk.worker_caps(rig["agent"], sha)
    assert caps["worker"] is True
    assert caps["pipeline"] is False
    assert caps["kinds"] == ["ping"]

    _publish(rig["seed"], "arena/real", {WORKER_PATH: NEW_WORKER})
    _git(rig["agent"], "fetch", "--quiet", "origin")
    new_sha = _git(rig["agent"], "rev-parse", "origin/arena/real").strip()
    caps = desk.worker_caps(rig["agent"], new_sha)
    assert caps["arena_scan"] is True
    assert caps["kinds"] == ["files", "ping"]
    assert caps["files"] is True


def test_worker_caps_include_krea2_dispatch_names_with_digits(rig):
    worker = "param()\n'krea2' { return Invoke-JobKrea2 -JobArgs $jobArgs }\n"
    _publish(rig["seed"], "arena/krea-worker", {WORKER_PATH: worker})
    _git(rig["agent"], "fetch", "--quiet", "origin")
    sha = _git(rig["agent"], "rev-parse", "origin/arena/krea-worker").strip()
    caps = desk.worker_caps(rig["agent"], sha)
    assert "krea2" in caps["kinds"]


def test_doctor_calls_it_reachable_when_the_worker_has_the_scan(rig, monkeypatch):
    _publish(rig["seed"], "arena/desk-new", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(1), "host": "FAKE-DESK",
             "branch": "arena/desk-new", "head": "deadbee", "state": "idle"}),
        "results/status/hub_mailbox.json": json.dumps(
            {"schema": "cgmd.mailbox.worker.v1", "queued": 0,
             "peer_repos": ["hukeying85-ux/0fuye#arena/sess-1"]}),
    }, message="new desk branch")
    monkeypatch.setattr(desk, "_origin_slug", lambda repo, remote="origin": "hukeying85-ux/0fuye")

    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["desk_branch"] == "arena/desk-new"
    assert state["alive"] is True
    assert state["caps"]["arena_scan"] is True
    assert state["peer_covers_repo"] is True
    assert state["all_branches"] is True


def test_a_fresh_tip_moved_by_somebody_else_is_not_a_live_desk(rig):
    """The tip moves on every push; only the desk's own commits prove polling.

    Measured 2026-12-05: sessions kept pushing to arena/7a7d9004-0fuye while the
    desk had been asleep for seven hours, and the old "branch tip" signal still
    reported alive.  A fresh tip without a [desktop hub] commit is silence -
    even when the push *mentions* the marker mid-body (that false "wake" cost
    one embarrassing heal the same day).
    """
    _publish(rig["seed"], "arena/desk-old", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(600), "host": "FAKE-DESK",
             "branch": "arena/desk-old", "head": "0ldc0de", "state": "idle"}),
    }, message="a session push mentioning [desktop hub] mid-body, not the desk")
    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["age_minutes"] > 500
    assert state["commit_age_minutes"] < 20     # the tip is fresh ...
    assert state["alive"] is False              # ... and the desk is still down
    assert state["liveness"] == "none"
    assert state["all_branches"] is False


def test_a_stale_heartbeat_with_a_fresh_desk_commit_still_counts_as_alive(rig):
    """A deployment overwrites hub_heartbeat.json; that is not a dead desk.

    The copy in this repository is from 2026-10-30, so the first deploy to the
    desk branch makes the heartbeat look 47k minutes old while the desk is
    committing every 60 s.  The desk's own commits and the worker report carry
    the truth - not the raw tip.
    """
    _publish(rig["seed"], "arena/desk-old", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(600), "host": "FAKE-DESK",
             "branch": "arena/desk-old", "head": "0ldc0de", "state": "idle"}),
    }, message="heartbeat: FAKE-DESK alive, state idle [desktop hub]")
    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["age_minutes"] > 500
    assert state["alive"] is True
    assert state["liveness"] == "desk commit"
    assert state["desk_commit_age_minutes"] < 20


def test_a_heartbeat_that_names_another_branch_is_not_the_desk(rig):
    """Every branch carries a copy of the file; only the desk's copy is self-consistent."""
    _publish(rig["seed"], "arena/copied-heartbeat", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(1), "host": "DESKTOP",
             "branch": "arena/some-other-branch", "head": "aaaaaaa", "state": "idle"}),
    }, message="stale copy with a newer stamp")
    _publish(rig["seed"], "arena/real-desk", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(5), "host": "DESKTOP",
             "branch": "arena/real-desk", "head": "bbbbbbb", "state": "idle"}),
    }, message="the desk itself")
    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["desk_branch"] == "arena/real-desk"


def test_the_selfheal_report_names_the_branch_the_desk_is_really_on(rig):
    """Merges copy the heartbeat everywhere; the self-heal report stays honest.

    Measured 2026-12-05: every tip carried a heartbeat naming
    arena/7a7d9004-0fuye (a stale copy from 10:11), while the desk had been
    polling arena/4dd6f102-0fuye for hours.  Only the self-heal report
    (rewritten every watchdog pass) named the real branch - so it votes too.
    """
    stale_beat = json.dumps(
        {"schema": "cgmd.heartbeat.v1", "at": _stamp(400), "host": "FAKE-DESK",
         "branch": "arena/ghost", "head": "0ldc0de", "state": "idle"})
    _publish(rig["seed"], "arena/ghost", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": stale_beat,
        "results/status/desk_selfheal.json": json.dumps(
            {"schema": "cgmd.desk.selfheal.v1", "generated_at": _stamp(400),
             "host": "FAKE-DESK", "branch": "arena/ghost", "status": "healthy"}),
    }, message="stale everything")
    _publish(rig["seed"], "arena/real", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": stale_beat,
        "results/status/desk_selfheal.json": json.dumps(
            {"schema": "cgmd.desk.selfheal.v1", "generated_at": _stamp(3),
             "host": "FAKE-DESK", "branch": "arena/real", "status": "healthy"}),
    }, message="fresh self-heal only [desktop hub]")
    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["desk_branch"] == "arena/real"
    assert state["selfheal_age_minutes"] < 20
    assert state["alive"] is True


def test_a_desk_that_stopped_committing_and_heartbeating_is_not_alive(rig):
    _publish(rig["seed"], "arena/desk-dead", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(600), "host": "FAKE-DESK",
             "branch": "arena/desk-dead", "head": "0ldc0de", "state": "idle"}),
    }, message="dead desk branch", date="2026-10-30T00:00:00+00:00")
    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["alive"] is False
    assert state["liveness"] == "none"
    assert state["all_branches"] is False


def test_the_desk_is_picked_by_its_latest_publication_not_the_repo_copy(rig):
    """Several branches carry a hub_heartbeat.json; only one of them is the desk."""
    _publish(rig["seed"], "arena/copy-of-repo", {
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(40000), "host": "OLD",
             "branch": "main", "head": "0", "state": "idle"}),
        "results/status/hub_mailbox.json": json.dumps(
            {"schema": "cgmd.mailbox.worker.v1", "generated_at": _stamp(40000)}),
    }, message="stale copy", date="2026-10-30T00:00:00+00:00")
    _publish(rig["seed"], "arena/live-desk", {
        WORKER_PATH: NEW_WORKER,
        "results/status/hub_mailbox.json": json.dumps(
            {"schema": "cgmd.mailbox.worker.v1", "generated_at": _stamp(2), "queued": 0,
             "peer_repos": ["hukeying85-ux/0fuye#arena/sess-1"]}),
    }, message="live desk")
    state = desk.desk_state(rig["agent"], fetch=True)
    assert state["desk_branch"] == "arena/live-desk"
    assert state["liveness"] == "worker report"


def test_upgrade_refuses_a_source_branch_without_the_scan(rig):
    _publish(rig["seed"], "arena/desk", {
        WORKER_PATH: OLD_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(3), "host": "FAKE-DESK",
             "branch": "arena/desk", "head": "0ldc0de", "state": "idle"}),
    }, message="old desk branch")
    code = desk.main(["--repo", rig["agent"], "upgrade", "--source", "arena/desk",
                      "--push", "--yes"])
    assert code == 2  # refused, nothing was pushed


def test_upgrade_plan_names_the_push_it_would_run(rig, capsys):
    _publish(rig["seed"], "arena/desk", {
        WORKER_PATH: OLD_WORKER,
        "results/status/hub_heartbeat.json": json.dumps(
            {"schema": "cgmd.heartbeat.v1", "at": _stamp(3), "host": "FAKE-DESK",
             "branch": "arena/desk", "head": "0ldc0de", "state": "idle"}),
    }, message="old desk branch")
    _publish(rig["seed"], "arena/new-worker", {WORKER_PATH: NEW_WORKER})
    code = desk.main(["--repo", rig["agent"], "upgrade", "--source", "arena/new-worker"])
    assert code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["desk_branch"] == "arena/desk"
    assert plan["source"] == "arena/new-worker"
    assert "refs/heads/arena/desk" in plan["push"]


# ---------------------------------------------------------------------------
# contracts the desktop depends on
# ---------------------------------------------------------------------------
def test_client_imports_only_the_standard_library():
    with open(DESK_PATH, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    wanted = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            wanted.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            wanted.add(node.module.split(".")[0])
    stdlib = getattr(sys, "stdlib_module_names", None)
    if stdlib is None:  # pragma: no cover - python < 3.10
        pytest.skip("stdlib_module_names is 3.10+")
    assert wanted <= set(stdlib) | {"__future__"}


def test_client_never_imports_the_repository_packages():
    """A branch that predates core/ must still be able to run this file."""
    with open(DESK_PATH, encoding="utf-8") as handle:
        text = handle.read()
    tree = ast.parse(text)
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
    assert not ({"core", "cgmd", "jobbeacon", "panel"} & modules)


def test_peer_scan_rotates_so_early_branches_cannot_starve_later_sessions():
    """A one-job budget plus lexicographic refs used to hide later queues."""
    source = open(os.path.join(REPO_ROOT, WORKER_PATH), encoding="utf-8").read()
    source.encode("ascii")
    assert "mailbox-peer-cursor.json" in source
    assert "$scanRefs = @($refs[$start..($refs.Count - 1)])" in source
    assert "if ($start -gt 0) { $scanRefs += @($refs[0..($start - 1)]) }" in source
    assert "$nextCursor = ($start + $position) % $refs.Count" in source
    assert "$script:PeerBurstLimit = 12" in source
    assert "$nextBurst = $burst + 1" in source
    assert "$cursors[$label] = [ordered]@{ cursor = $nextCursor; burst = $nextBurst }" in source


def test_launcher_and_client_are_pure_ascii():
    for path in (DESK_PATH, os.path.join(REPO_ROOT, "tools", "desk")):
        with open(path, "rb") as handle:
            data = handle.read()
        assert all(byte < 128 for byte in data), path


def test_recorded_production_receipt_still_parses():
    with open(os.path.join(FIXTURES, "result-gmx-version.json"), encoding="utf-8") as handle:
        result = json.load(handle)
    assert result["schema"] == "cgmd.mailbox.result.v1"
    assert result["status"] == "ok"
    assert desk._receipt_line(result).startswith("[ok]")

    with open(os.path.join(FIXTURES, "request-current-branch-peer.json"), encoding="utf-8") as handle:
        request = json.load(handle)
    assert request["schema"] == "cgmd.mailbox.request.v1"
    assert request["id"] == result["id"]  # one id, both directions
    assert request["kind"] == "gmx"


def test_stamp_parser_handles_both_offsets():
    utc = desk._parse_stamp("2026-12-02T00:25:02+00:00")
    beijing = desk._parse_stamp("2026-12-02T08:25:02+08:00")
    assert utc == beijing
    assert desk._parse_stamp("") is None
    assert desk._parse_stamp("not a stamp") is None
