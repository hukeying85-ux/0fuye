"""Guards for the cmd.exe deploy script.

cmd.exe fails in ways that are silent: an LF-only .bat mis-parses `goto`, a
`for` loop that sets a variable inside a block never sees it, and a quoted number
in a JSON receipt turns an integer into a string.  Each of those bit us while
writing this file, so each gets an assertion.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CMD = REPO_ROOT / "skills" / "cgmd-hub" / "scripts" / "deploy_all.cmd"


def read_bytes() -> bytes:
    assert CMD.is_file(), "deploy_all.cmd is missing"
    return CMD.read_bytes()


def read_text() -> str:
    return read_bytes().decode("ascii")


def test_file_is_ascii() -> None:
    """cmd.exe reads the OEM code page; non-ASCII bytes corrupt parsing."""
    assert all(b < 128 for b in read_bytes())


def test_line_endings_are_crlf() -> None:
    """A .cmd/.bat with bare LF makes `goto` and labels unreliable."""
    raw = read_bytes()
    text = raw.decode("ascii")
    crlf = text.count("\r\n")
    bare_lf = text.count("\n") - crlf
    assert bare_lf == 0, f"{bare_lf} bare LF line endings"
    assert crlf > 200


def test_no_powershell_dependency() -> None:
    """The operator explicitly asked for cmd only."""
    text = read_text()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("REM"):
            continue
        assert "powershell" not in stripped.lower(), f"powershell invoked: {stripped[:80]}"


def test_uses_delayed_expansion_and_late_line_style() -> None:
    text = read_text()
    assert "setlocal EnableDelayedExpansion" in text
    assert "!FREEB!" in text and "!FAILED!" in text


def test_labels_and_gotos_resolve() -> None:
    text = read_text()
    labels = {m.group(1).lower() for m in re.finditer(r"^\s*:([A-Za-z_]\w*)\s*$", text, re.M)}
    gotos = {
        m.group(1).lower()
        for m in re.finditer(r"goto\s+:?([A-Za-z_]\w*)", text, re.I)
        if m.group(1).lower() != "eof"
    }
    calls = {m.group(1).lower() for m in re.finditer(r"call\s+:([A-Za-z_]\w*)", text)}
    assert not (gotos - labels), f"dangling goto: {gotos - labels}"
    assert not (calls - labels), f"dangling call: {calls - labels}"


def test_receipt_numbers_are_not_quoted() -> None:
    """`"free": "123"` is a string; JSON consumers expect the number."""
    text = read_text()
    assert re.search(r'"free_bytes_before":\s*!FREEB!', text)
    assert re.search(r'"failed_code":\s*!FAILED!', text)
    assert not re.search(r'"free_bytes_before":\s*"!FREEB!"', text)


def test_receipt_fields_exist() -> None:
    text = read_text()
    for field in ("schema", "host", "finished", "healing_pages_dir", "healing_video",
                  "toonflow_root", "toonflow_url", "failed_code"):
        assert f'"{field}"' in text, f"receipt field {field} missing"


def test_readiness_loop_is_not_a_for_block() -> None:
    """curl inside `for /l ... do ( ... )` cannot update an outer flag."""
    text = read_text()
    assert ":probe" in text and ":probed" in text
    assert not re.search(r"for /l %%i in \(1,1,\d+\) do \(\s*\r?\n\s*if \"!UP!\"", text)


def test_targets_only_the_f_drive() -> None:
    text = read_text()
    assert 'set "ROOT=F:\\apps"' in text
    # C: may be *read* (fonts), never created on.
    writes = [l for l in text.splitlines()
              if re.search(r"(mkdir|>)\s*\"?C:\\", l) and not l.strip().upper().startswith("REM")]
    assert not writes, f"writes to C: -> {writes[:3]}"
    assert "PIP_CACHE_DIR=%ROOT%" in text, "pip cache would land on C:"


def test_cjk_font_is_resolved_before_use() -> None:
    """DejaVu has no CJK glyphs: pages would render as tofu boxes."""
    text = read_text()
    assert "msyh.ttc" in text and "simhei.ttf" in text
    assert 'if defined FONT' in text


def test_both_targets_are_present() -> None:
    text = read_text()
    assert "HBAI-Ltd/Toonflow-app" in text
    assert "hukeying85-ux/leanrea" in text
    assert "healing-comic" in text


def test_exit_codes_distinguish_success_and_failure() -> None:
    text = read_text()
    assert "exit /b 1" in text
    assert "exit /b 0" in text


def test_bun_zip_extraction_avoids_powershell() -> None:
    text = read_text()
    assert "tar -xf" in text, "use Windows' bundled bsdtar"
    assert "Expand-Archive" not in text
