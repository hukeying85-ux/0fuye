"""The zero-touch workflow is the only thing allowed to touch the desk branch.

An Arena session can push exactly one branch, so the deployment cannot live in a
session command.  It lives in a workflow that runs as the repository - which
means the workflow has to be audited like production code: what it may write,
what it refuses to deploy, and that its embedded python actually parses.
"""

import ast
import os
import re

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows", "desk-zero-touch.yml")


@pytest.fixture(scope="module")
def workflow():
    with open(WORKFLOW, encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    document["_on"] = document.get(True) or document.get("on")
    return document


def _steps(workflow):
    return workflow["jobs"]["deploy-and-dispatch"]["steps"]


def _runs(workflow):
    return "\n".join(step.get("run", "") for step in _steps(workflow))


def test_it_is_wired_to_the_session_branch_and_to_a_manual_trigger(workflow):
    assert workflow["_on"]["workflow_dispatch"]["inputs"]["action"]["default"] == "auto"
    assert "arena/7a7d9004-0fuye" in workflow["_on"]["push"]["branches"]


def test_it_also_runs_on_a_schedule_so_a_slow_link_finishes_itself(workflow):
    cron = workflow["_on"]["schedule"][0]["cron"]
    assert cron.count(",") == 1            # twice an hour
    dispatch = [step for step in _steps(workflow)
                if "desk.py run comic" in step.get("run", "")]
    assert dispatch
    # A cron that enqueued comic + deskfix every thirty minutes starved the desk's
    # only slot (38 jobs waiting by morning).  Provisioning is a human decision now;
    # the schedule may only poke, and the poke has to be idempotent.
    assert dispatch[0]["if"] == "github.event_name == 'workflow_dispatch' && inputs.dispatch"
    text = _runs(workflow)
    assert "grep -q deskfix" in text          # never two fixes at once
    assert "grep -q deskfix" in text and "not adding another" in text


def test_it_can_write_and_says_so(workflow):
    assert workflow["permissions"] == {"contents": "write"}


def test_it_deploys_by_pushing_the_commit_to_the_desk_branch(workflow):
    text = _runs(workflow)
    assert 'git push origin "HEAD:refs/heads/${target}"' in text
    assert "DESK_BRANCH" in workflow["env"]
    assert workflow["env"]["DESK_BRANCH"].startswith("arena/")


def test_it_cross_checks_the_branch_with_where_the_desk_last_published(workflow):
    """The heartbeat alone sent one deploy into our own branch, which did nothing.

    The desk signs every commit it makes with "[desktop hub]", so the newest such
    commit names the branch it is really polling.  Both answers are merged into a
    target list, and a target list means one dead branch cannot swallow the
    deploy.
    """
    text = _runs(workflow)
    assert "[desktop hub]" in text
    assert "DESK_TARGETS" in text
    assert "for target in ${DESK_TARGETS" in text
    assert 'skipping ${target}' in text, "a no-op push must not count as a deploy"


def test_the_fallback_is_the_pinned_desk_branch(workflow):
    """The desk polls ONE branch forever; the fallback must name it.

    docs/desk_link_zh.md pins DESKTOP-IEUDGS5 to arena/4dd6f102-0fuye.  If the
    heartbeat ever names nothing (fresh clone, git down), the deploy must still
    land where the desk polls - not on a branch from a previous incident.
    """
    assert workflow["env"]["DESK_BRANCH"] == "arena/4dd6f102-0fuye"


def test_it_reads_the_desk_branch_from_the_heartbeat_instead_of_trusting_the_env(workflow):
    """A hardcoded desk branch goes stale, and then nothing reaches the desk.

    This file said arena/32cd826e-0fuye while the desk had moved to
    arena/4dd6f102-0fuye: five hours of worker changes were pushed into a branch
    nobody polls, and the desk kept reporting "unknown action ipadapter".  The
    answer has to come from the thing that actually knows - the heartbeat.
    """
    text = _runs(workflow)
    assert "desk_branch" in text, "the deploy must read desk_branch from doctor"
    assert "GITHUB_ENV" in text, "later steps must inherit the resolved name"
    assert 'print("DESK_BRANCH=" + (published or targets[0]))' in text


def test_it_merges_the_desk_branch_instead_of_replacing_it(workflow):
    """Force-pushing deleted the other session's commits and started a branch war."""
    text = _runs(workflow)
    assert "git push --force" not in text
    assert "merge --no-edit -X ours" in text
    assert "merge --abort" in text, "a failed merge must not leave the tree half-merged"


def test_it_refuses_to_deploy_a_worker_without_the_scan_or_the_comic_kind(workflow):
    guard = [step for step in _steps(workflow)
             if "refusing to deploy" in step.get("run", "")]
    assert guard, "no guard step"
    text = guard[0]["run"]
    assert "arena_scan" in text
    assert '"comic"' in text


def test_it_waits_for_an_event_not_for_a_stopwatch(workflow):
    """The desk publishes nothing while idle, so 'loaded' must be evidence.

    Either the desk recorded this commit as its own HEAD, or it published a commit
    on top of it.  A fixed time window cannot tell those apart from a dead desk.
    """
    text = _runs(workflow)
    assert "desk_state" in text
    assert 'beat_head == short' in text
    assert '"arena_scan"' in text
    assert 'state["desk_sha"] != deployed' in text

    wait = [step for step in _steps(workflow) if step.get("name", "").startswith("wait")]
    assert wait and wait[0].get("continue-on-error") is True


def test_it_dispatches_through_the_client_not_through_raw_git(workflow):
    text = _runs(workflow)
    assert "tools/desk.py run comic" in text
    assert "--json @/tmp/comic-args.json" in text
    # no hand-rolled mailbox pushing in the workflow
    assert "refs/heads/hub/mailbox" not in text.replace("${DESK_BRANCH}", "")


def test_it_never_opens_a_shell_kind_or_flips_allow_shell(workflow, ):
    text = _runs(workflow).lower()
    assert "allow_shell" not in text
    assert "run shell" not in text
    assert "run --kind shell" not in text


def test_every_embedded_python_block_compiles(workflow):
    blocks = 0
    for step in _steps(workflow):
        for block in re.findall(r"python3 - <<'PY'\n(.*?)\nPY", step.get("run", ""), re.S):
            ast.parse(block)  # raises on a typo, which would only show up in CI otherwise
            blocks += 1
    assert blocks >= 3


def test_the_manual_fallback_is_printed_when_the_push_fails(workflow):
    text = _runs(workflow)
    assert "desk.py upgrade --push --yes" in text
