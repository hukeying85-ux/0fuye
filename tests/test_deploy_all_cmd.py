"""Guards for the thin cmd.exe wrapper and its embedded launcher.

History matters here.  The first version of deploy_all.cmd carried the entire
deployment in batch, and because batch cannot run in this sandbox every defect
was found by the operator instead:

    * `%~1>>file` lost the filename and echoed every line twice
    * `dir | findstr "bytes free"` finds nothing on a zh-CN Windows
    * `fsutil` puts the byte count in the third token, not the second
    * `python` is 2.7 on this box and cannot run the composer
    * `:after_hf` was indented, and cmd.exe ignores indented labels

The logic now lives in deploy_comic.py, which tests/test_deploy_comic.py
executes for real.  This file checks only what a .cmd still has to get right:
locating a real Python 3, handing over to the tested script, and staying
parseable by cmd.exe.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "skills" / "cgmd-hub" / "scripts"
CMD = SCRIPTS / "deploy_all.cmd"
GO = SCRIPTS / "go.cmd"
PY = SCRIPTS / "deploy_comic.py"


def read_bytes(path: Path) -> bytes:
    assert path.is_file(), f"{path.name} is missing"
    return path.read_bytes()


def read_text(path: Path) -> str:
    return read_bytes(path).decode("ascii")


# ---------------------------------------------------------------- file hygiene

def test_files_are_ascii() -> None:
    """cmd.exe reads the OEM code page; non-ASCII bytes corrupt parsing."""
    for path in (CMD, GO):
        assert all(b < 128 for b in read_bytes(path)), f"{path.name} is not ASCII"


def test_line_endings_are_crlf() -> None:
    """A .cmd with bare LF makes `goto` and labels unreliable."""
    for path in (CMD, GO):
        text = read_text(path)
        assert text.count("\n") - text.count("\r\n") == 0, f"{path.name} has bare LF"


def test_committed_blobs_keep_crlf() -> None:
    """An *.cmd eol rule in .gitattributes would rewrite the blobs to LF."""
    attrs = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.cmd" not in attrs

    import subprocess
    for name in ("deploy_all.cmd", "go.cmd"):
        blob = subprocess.run(
            ["git", "show", f"HEAD:skills/cgmd-hub/scripts/{name}"],
            cwd=REPO_ROOT, capture_output=True, check=True,
        ).stdout.decode("ascii")
        assert blob.count("\n") - blob.count("\r\n") == 0, f"{name} blob has bare LF"


# ------------------------------------------------------------- the thin wrapper

def test_wrapper_delegates_to_the_python_script() -> None:
    text = read_text(CMD)
    assert "deploy_comic.py" in text
    assert "--root F:\\apps" in text


def test_wrapper_verifies_python_major_version() -> None:
    """python.exe on this box is 2.7; accepting it broke the earlier run."""
    text = read_text(CMD)
    assert '"!MAJ!"=="3"' in text, "must require major version 3"
    assert 'call :try "py -3"' in text, "py -3 resolves 3.x when PATH is 2.7"
    assert "2.7" in text, "tell the operator why it stopped"


def test_wrapper_checks_the_script_is_present() -> None:
    text = read_text(CMD)
    assert 'if not exist "%DIR%deploy_comic.py"' in text


def test_wrapper_labels_and_gotos_resolve() -> None:
    text = read_text(CMD)
    labels = {m.group(1).lower() for m in re.finditer(r"^:([A-Za-z_]\w*)\s*$", text, re.M)}
    gotos = {m.group(1).lower() for m in re.finditer(r"goto\s+:?(\w+)", text, re.I)
             if m.group(1).lower() != "eof"}
    calls = {m.group(1).lower() for m in re.finditer(r"call\s+:(\w+)", text)}
    assert not (gotos - labels), f"dangling goto: {gotos - labels}"
    assert not (calls - labels), f"dangling call: {calls - labels}"


def test_labels_are_at_column_zero() -> None:
    """`  :after_hf` inside a block was unreachable and aborted the run."""
    text = read_text(CMD)
    indented = [l for l in text.splitlines() if re.match(r"^\s+:[A-Za-z_]\w*\s*$", l)]
    assert not indented, f"indented labels are unreachable: {indented}"


def test_no_powershell_in_either_launcher() -> None:
    """The operator explicitly asked for cmd only."""
    for path in (CMD, GO):
        for line in read_text(path).splitlines():
            if line.strip().upper().startswith("REM"):
                continue
            assert "powershell" not in line.lower(), f"{path.name}: {line.strip()[:70]}"


def test_wrapper_exposes_the_real_exit_code() -> None:
    text = read_text(CMD)
    assert 'set "RC=%ERRORLEVEL%"' in text
    assert "exit /b %RC%" in text


def test_the_logic_really_lives_in_python() -> None:
    """The wrapper must stay thin: no git, curl, bun or rendering in batch."""
    text = read_text(CMD)
    lowered = text.lower()
    for gone in ("git clone", "bun install", "fsutil", "zoompan", "certutil"):
        assert gone not in lowered, f"logic crept back into batch: {gone}"
    assert len(text.splitlines()) < 100, "the wrapper is doing too much"


# ------------------------------------------------------------- go.cmd payload

def test_go_payload_decodes_to_the_wrapper() -> None:
    import base64

    text = read_text(GO)
    payload = [line[6:] for line in text.replace("\r\n", "\n").split("\n")
               if line.startswith("::B64|")]
    assert len(payload) > 20
    b64 = re.sub(r"[^A-Za-z0-9+/=]", "", "".join(payload))
    decoded = base64.b64decode(b64 + "=" * (-len(b64) % 4))
    assert decoded == read_bytes(CMD)


def test_go_payload_lines_are_comments_to_cmd() -> None:
    """Bare base64 lines would be executed as commands."""
    text = read_text(GO)
    b64ish = [l for l in text.splitlines()
              if len(l) > 40 and not l.startswith(("REM", "::", "echo", "set", "for", "if"))
              and all(c.isalnum() or c in "+/=" for c in l)]
    assert not b64ish, f"unguarded base64 lines: {b64ish[:2]}"


def test_go_needs_no_network_and_no_powershell() -> None:
    text = read_text(GO)
    for line in text.splitlines():
        if line.strip().upper().startswith("REM"):
            continue
        assert "curl" not in line.lower()
        assert "powershell" not in line.lower()
    assert "certutil -decode" in text


# ------------------------------------------------- the python it hands over to

def test_the_python_target_exists_and_is_stdlib_only() -> None:
    assert PY.is_file()
    source = PY.read_text(encoding="utf-8")
    tops = re.findall(r"^(?:import|from)\s+([A-Za-z_][\w.]*)", source, re.M)
    third_party = {n.split(".")[0] for n in tops} & {"requests", "numpy", "PIL", "yaml"}
    assert not third_party, f"third-party imports: {third_party}"
