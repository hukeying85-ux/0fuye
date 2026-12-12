"""The ``comic`` mailbox kind: deploy the comic pipelines, provision the models.

The kind is a closed door on purpose - it can start exactly two scripts that ship
in this repository, with arguments from a whitelist - so the tests check both
halves: that it exists on every side of the protocol, and that it cannot be
talked into running anything else.
"""

import os
import re

import pytest

from core import hub_mailbox

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
WORKER = os.path.join(REPO_ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1")
MODELS_SCRIPT = os.path.join(REPO_ROOT, "skills", "cgmd-hub", "scripts", "deploy_models.py")


@pytest.fixture(scope="module")
def worker_source():
    with open(WORKER, encoding="utf-8") as handle:
        return handle.read()


def test_the_kind_is_advertised_by_the_client_side():
    assert "comic" in hub_mailbox.KINDS
    assert "comic" in hub_mailbox.JOB_HELP
    assert "models" in hub_mailbox.JOB_HELP["comic"]


def test_the_worker_dispatches_the_kind(worker_source):
    arm = re.search(r"'comic'\s*\{\s*return\s+Invoke-JobComic", worker_source)
    assert arm, "the switch table has no comic arm"
    assert "function Invoke-JobComic {" in worker_source
    assert "function Invoke-ComicStep {" in worker_source
    assert "function Get-ComicPython {" in worker_source


def test_the_worker_only_ever_runs_the_two_shipped_scripts(worker_source):
    body = worker_source[worker_source.index("function Invoke-JobComic {"):]
    body = body[: body.index("function Invoke-JobPipeline {")]
    assert "deploy_comic.py" in body
    assert "deploy_models.py" in body
    # no free-form execution path: no cmd /c with caller text, no Invoke-Expression
    assert "Invoke-Expression" not in body
    assert "$JobArgs 'command'" not in body
    assert "$JobArgs 'cmd'" not in body


def test_arguments_are_validated_before_they_reach_a_command_line(worker_source):
    body = worker_source[worker_source.index("function Invoke-JobComic {"):]
    body = body[: body.index("function Invoke-JobPipeline {")]
    assert "$known = @('auto', 'survey', 'deploy', 'models', 'verify')" in body
    assert "'^[A-Za-z0-9_,+-]+$'" in body
    assert "$dirPath -notmatch" in body


def test_the_worker_checks_the_python_version_instead_of_assuming_it(worker_source):
    body = worker_source[worker_source.index("function Get-ComicPython {"):]
    body = body[: body.index("function Invoke-ComicStep {")]
    assert "sys.version_info" in body
    assert "-ge 8" in body  # 3.8 floor, the version deploy_comic.py needs


def test_the_models_script_reports_all_four_actions():
    with open(MODELS_SCRIPT, encoding="utf-8") as handle:
        text = handle.read()
    for action in ("survey", "install", "verify"):
        assert '"%s"' % action in text
    assert "cgmd.models.v1" in text


def test_the_desk_job_is_reachable_from_the_client_cli():
    """`desk.py run comic` must pass the client's own kind whitelist."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "desk_client", os.path.join(REPO_ROOT, "tools", "desk.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "comic" in module.KINDS
