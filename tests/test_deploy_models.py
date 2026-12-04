"""Model provisioning: the parts that can be proven without a GPU.

A local HTTP server plays huggingface, so the download path - resume included -
is executed for real instead of being mocked.  The safetensors checks are driven
with hand-built headers, because the failure they exist for (a truncated file, or
an HTML error page renamed to ``.safetensors``) is exactly what a half-finished
run leaves behind.
"""

import importlib.util
import json
import os
import re
import struct
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SCRIPT = os.path.join(REPO_ROOT, "skills", "cgmd-hub", "scripts", "deploy_models.py")


def _load():
    spec = importlib.util.spec_from_file_location("deploy_models", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


models = _load()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def make_safetensors(path, tensors=2, dtype="F16", pad=1024):
    header = {"__metadata__": {"format": "pt"}}
    for index in range(tensors):
        header["weight.%d" % index] = {"dtype": dtype, "shape": [4, 4],
                                       "data_offsets": [index * 32, (index + 1) * 32]}
    raw = json.dumps(header).encode("utf-8")
    with open(path, "wb") as handle:
        handle.write(struct.pack("<Q", len(raw)))
        handle.write(raw)
        handle.write(b"\x00" * pad)
    return path


@pytest.fixture()
def http_file(tmp_path):
    """A local file served with Range support, standing in for huggingface."""
    payload = os.urandom(512 * 1024)
    path = tmp_path / "payload.bin"
    path.write_bytes(payload)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _send(self, body, status=200, extra=None):
            self.send_response(status)
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()

        def do_GET(self):
            header = self.headers.get("Range")
            if header and header.startswith("bytes="):
                start = int(header.split("=")[1].split("-")[0] or 0)
                body = payload[start:]
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(payload) - 1,
                                                                      len(payload)))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._send(payload)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"url": "http://127.0.0.1:%d/payload.bin" % server.server_address[1],
           "payload": payload, "path": path}
    server.shutdown()


# ---------------------------------------------------------------------------
# checkpoint validation
# ---------------------------------------------------------------------------
def test_a_synthetic_safetensors_is_accepted(tmp_path):
    path = make_safetensors(tmp_path / "ok.safetensors", tensors=3, dtype="BF16")
    info = models.verify_file(path)
    assert info["format"] == "safetensors"
    assert info["tensors"] == 3
    assert info["dtypes"] == ["BF16"]
    assert info["bytes"] == path.stat().st_size


def test_an_html_error_page_renamed_to_safetensors_is_rejected(tmp_path):
    path = tmp_path / "lie.safetensors"
    path.write_bytes(b"<!DOCTYPE html><html><body>404 not found</body></html>")
    with pytest.raises(models.ModelsError):
        models.safetensors_info(path)


def test_a_truncated_download_is_rejected(tmp_path):
    path = make_safetensors(tmp_path / "short.safetensors", pad=64)
    data = path.read_bytes()
    path.write_bytes(data[: 12])  # header declares far more than the file holds
    with pytest.raises(models.ModelsError):
        models.safetensors_info(path)


def test_an_empty_header_is_rejected(tmp_path):
    path = tmp_path / "empty.safetensors"
    path.write_bytes(struct.pack("<Q", 0) + b"\x00" * 16)
    with pytest.raises(models.ModelsError):
        models.safetensors_info(path)


def test_a_ckpt_needs_the_torch_zip_magic(tmp_path):
    good = tmp_path / "good.ckpt"
    good.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    assert models.verify_file(good)["format"] == "torch-zip"
    bad = tmp_path / "bad.ckpt"
    bad.write_bytes(b"<html>" + b"\x00" * 64)
    with pytest.raises(models.ModelsError):
        models.verify_file(bad)


# ---------------------------------------------------------------------------
# paths and selection
# ---------------------------------------------------------------------------
def test_paths_cannot_escape_the_model_root(tmp_path):
    root = tmp_path / "models"
    assert models.resolve_under(root, "ComfyUI", "models", "checkpoints")
    with pytest.raises(models.ModelsError):
        models.resolve_under(root, "..", "..", "etc", "passwd")


def test_manifest_selection_by_set_and_by_name():
    assert {entry["name"] for entry in models.wanted_entries("core")} == {
        "sd15-base", "animatediff-v2", "vae-840000"}
    assert {entry["name"] for entry in models.wanted_entries("sdxl")} == {
        "sdxl-base", "sdxl-vae"}
    assert [entry["name"] for entry in models.wanted_entries("animatediff-v2")] == [
        "animatediff-v2"]
    with pytest.raises(models.ModelsError):
        models.wanted_entries("nope")


def test_every_manifest_entry_lands_in_comfyui_layout():
    for entry in models.MANIFEST:
        assert entry["kind"] in models.COMFY_SUBDIR
        assert entry["min_bytes"] < entry["size"] or entry["size"] == entry["min_bytes"]
        assert entry["urls"], entry["name"]


def test_mirror_candidates_put_the_preferred_host_first():
    entry = models.MANIFEST[0]
    urls = models.candidates(entry, preferred_host="hf-mirror.com")
    assert urls[0].startswith("https://hf-mirror.com/")
    plain = models.candidates(entry)
    assert plain[0].startswith("https://huggingface.co/")
    assert len(plain) == 2


# ---------------------------------------------------------------------------
# the download path, against a real server
# ---------------------------------------------------------------------------
def test_download_writes_the_file_and_leaves_no_part(http_file, tmp_path):
    dest = tmp_path / "out.bin"
    result = models.download(http_file["url"], dest, min_bytes=1024)
    assert dest.read_bytes() == http_file["payload"]
    assert result["bytes"] == len(http_file["payload"])
    assert not (tmp_path / "out.bin.part").exists()


def test_download_resumes_from_a_part_file(http_file, tmp_path):
    dest = tmp_path / "resumed.bin"
    part = tmp_path / "resumed.bin.part"
    part.write_bytes(http_file["payload"][:100000])

    result = models.download(http_file["url"], dest, min_bytes=1024)

    assert dest.read_bytes() == http_file["payload"]
    assert result["bytes"] == len(http_file["payload"])


def test_a_short_download_is_refused_and_leaves_the_part_for_a_retry(http_file, tmp_path):
    dest = tmp_path / "small.bin"
    with pytest.raises(models.ModelsError):
        models.download(http_file["url"], dest, min_bytes=10 * 1024 * 1024)
    assert not dest.exists()
    assert (tmp_path / "small.bin.part").exists()  # next run resumes, does not restart


@pytest.fixture()
def flaky_server(tmp_path):
    """A server that closes the stream early, exactly like the desktop's link.

    Measured 2026-12-02: huggingface.co and hf-mirror.com both answered 200 and
    then dropped between 1 and 13 MB.  This reproduces that shape so the resume
    loop is tested against it instead of against a comment.
    """
    payload = os.urandom(400 * 1024)
    drops = {"left": 2, "chunk": 120 * 1024, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            header = self.headers.get("Range")
            start = 0
            if header and header.startswith("bytes="):
                start = int(header.split("=")[1].split("-")[0] or 0)
            drops["requests"].append(start)
            body = payload[start:]
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body)))
            if start:
                self.send_header("Content-Range", "bytes %d-%d/%d"
                                 % (start, len(payload) - 1, len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            if drops["left"] > 0:
                drops["left"] -= 1
                self.wfile.write(body[: drops["chunk"]])   # then the socket closes
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)
            self.close_connection = True

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"url": "http://127.0.0.1:%d/flaky.bin" % server.server_address[1],
           "payload": payload, "drops": drops}
    server.shutdown()


def test_download_resumes_through_a_connection_that_keeps_dropping(flaky_server, tmp_path):
    dest = tmp_path / "flaky.bin"
    result = models.download(flaky_server["url"], dest, min_bytes=1024,
                             expected=len(flaky_server["payload"]), log=None)
    assert dest.read_bytes() == flaky_server["payload"]
    assert len(result["attempts"]) >= 3
    # the second request resumed from the byte count, it did not start over
    assert flaky_server["drops"]["requests"][1] > 0
    assert not (tmp_path / "flaky.bin.part").exists()


def test_a_link_that_never_finishes_keeps_the_progress_for_the_next_run(flaky_server, tmp_path):
    flaky_server["drops"]["left"] = 99        # every pass dies early
    dest = tmp_path / "never.bin"
    with pytest.raises(models.ModelsError) as exc:
        models.download(flaky_server["url"], dest, min_bytes=1024,
                        expected=len(flaky_server["payload"]), attempts=3)
    assert "resumes next run" in str(exc.value)
    assert not dest.exists()
    progressed = (tmp_path / "never.bin.part").stat().st_size
    assert progressed >= flaky_server["drops"]["chunk"] * 2


def test_a_404_on_every_mirror_is_not_hammered(flaky_server, tmp_path):
    dest = tmp_path / "gone.bin"
    with pytest.raises(models.ModelsError):
        models.download("http://127.0.0.1:1/gone.bin", dest, min_bytes=1024, attempts=4)
    assert not dest.exists()


@pytest.fixture()
def range_server(tmp_path):
    """Range-capable server whose connections can be told to die mid-body."""
    payload = os.urandom(200 * 1024)
    state = {"drops": 0, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            header = self.headers.get("Range") or ""
            match = re.match(r"bytes=(\d+)-(\d+)", header)
            if not match:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            start, end = int(match.group(1)), int(match.group(2))
            body = payload[start:end + 1]
            state["requests"].append((start, end))
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(payload)))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if state["drops"] > 0:
                state["drops"] -= 1
                self.wfile.write(body[: max(1, len(body) // 3)])  # then the socket dies
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)
            self.close_connection = True

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"url": "http://127.0.0.1:%d/big.bin" % server.server_address[1],
           "payload": payload, "state": state}
    server.shutdown()


def test_parallel_download_survives_ranges_that_die_mid_body(range_server, tmp_path):
    range_server["state"]["drops"] = 3
    dest = tmp_path / "big.bin"
    result = models.parallel_download(range_server["url"], dest, len(range_server["payload"]),
                                      threads=3, chunk=64 * 1024, attempts=4)
    assert dest.read_bytes() == range_server["payload"]
    assert result["ranges"] >= 4
    assert result["retries"] >= 3
    assert not (tmp_path / "big.bin.part").exists()
    assert not (tmp_path / "big.bin.ranges.json").exists()


def test_parallel_download_resumes_across_runs_without_redoing_ranges(range_server, tmp_path):
    total = len(range_server["payload"])
    dest = tmp_path / "resume.bin"
    range_server["state"]["drops"] = 99        # nothing completes this run
    with pytest.raises(models.ModelsError) as exc:
        models.parallel_download(range_server["url"], dest, total, threads=2,
                                 chunk=64 * 1024, attempts=1)
    assert "resumes next run" in str(exc.value)
    assert (tmp_path / "resume.bin.part").exists()
    assert (tmp_path / "resume.bin.ranges.json").exists()

    # second run: a healthy link, and it must not refetch what the first run held
    held = json.loads((tmp_path / "resume.bin.ranges.json").read_text(encoding="utf-8"))["done"]
    kept = len(held)
    range_server["state"]["drops"] = 0
    range_server["state"]["requests"] = []
    models.parallel_download(range_server["url"], dest, total, threads=2,
                             chunk=64 * 1024, attempts=2)
    assert dest.read_bytes() == range_server["payload"]
    assert len(range_server["state"]["requests"]) <= 4 - kept


def test_the_chunk_every_run_skips_is_taken_first_next_time(monkeypatch, tmp_path):
    """Six runs in a row ended 14.6 MB short - the last chunk of each file.

    The queue is drained in order and stops on the deadline, so the tail was
    never reached.  Alternating the order per run makes the skipped tail the
    first thing the next run asks for.
    """
    total = 8 * 1024 * 5 + 1024        # five full chunks and a short tail
    payload = bytes(range(256)) * (total // 256 + 1)
    payload = payload[:total]
    asked = []

    def bound(url, start, end, timeout=45):
        asked.append(start)
        return payload[start:end + 1]

    clock = _TickingClock(step=0.05)
    monkeypatch.setattr(models, "_range", bound)
    monkeypatch.setattr(models.time, "time", clock.time)
    dest = tmp_path / "tail.bin"

    with pytest.raises(models.PartialDownload):
        models.parallel_download("https://example.invalid/tail.bin", dest, total,
                                 threads=1, chunk=8 * 1024, attempts=2,
                                 deadline=clock.now + 0.1)
    first_run = asked[0]
    assert first_run == 0                       # head first
    ledger = json.loads((tmp_path / "tail.bin.ranges.json").read_text(encoding="utf-8"))
    tail_start = (total // (8 * 1024)) * 8 * 1024
    assert tail_start not in [pair[0] for pair in ledger["done"]]

    asked.clear()
    with pytest.raises(models.PartialDownload):
        models.parallel_download("https://example.invalid/tail.bin", dest, total,
                                 threads=1, chunk=8 * 1024, attempts=2,
                                 deadline=clock.now + 0.1)
    assert asked[0] == tail_start              # the chunk that was always skipped

    asked.clear()
    models.parallel_download("https://example.invalid/tail.bin", dest, total,
                             threads=1, chunk=8 * 1024, attempts=2)
    assert dest.read_bytes() == payload
    assert not (tmp_path / "tail.bin.ranges.json").exists()


def test_switching_mirror_keeps_the_ranges_the_other_one_served(range_server, tmp_path):
    """huggingface.co and hf-mirror.com carry the same file - and the same bytes.

    Measured shape on the desktop: a run banked 500 MB from the mirror, the next
    run started on huggingface.co and, because the ledger recorded which URL had
    served the ranges, refetched all of it.  The ledger is about offsets.
    """
    total = len(range_server["payload"])
    dest = tmp_path / "mirror.bin"
    range_server["state"]["drops"] = 1     # one range dies, the rest arrive
    with pytest.raises(models.PartialDownload):
        models.parallel_download(range_server["url"], dest, total, threads=2,
                                 chunk=64 * 1024, attempts=1)
    held = json.loads((tmp_path / "mirror.bin.ranges.json").read_text(encoding="utf-8"))["done"]
    assert held and len(held) < 4

    other_url = range_server["url"].replace("/big.bin", "/big.bin?mirror=2")
    range_server["state"]["drops"] = 0
    range_server["state"]["requests"] = []
    result = models.parallel_download(other_url, dest, total, threads=2,
                                      chunk=64 * 1024, attempts=2)
    assert dest.read_bytes() == range_server["payload"]
    assert result["ranges"] == 4
    assert len(range_server["state"]["requests"]) == 4 - len(held)


def test_parallel_download_refuses_a_host_that_ignores_ranges(tmp_path):
    payload = b"x" * (128 * 1024)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(200)          # 200, not 206: ranges are ignored
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(models.ModelsError):
            models.parallel_download("http://127.0.0.1:%d/x.bin" % server.server_address[1],
                                     tmp_path / "x.bin", len(payload), threads=2,
                                     chunk=64 * 1024, attempts=1)
    finally:
        server.shutdown()


def test_probe_reports_a_dead_host_instead_of_raising():
    result = models.probe("http://127.0.0.1:1/nothing", timeout=2)
    assert result["status"] == 0
    assert result["error"]


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------
def test_survey_is_honest_about_installed_and_space(tmp_path):
    root = tmp_path / "models"
    report = models.survey(root, net=False)
    assert report["installed"] == []
    assert report["root_exists"] is False
    assert report["expected_bytes"] > report["manifest_bytes"] >= 1
    assert report["enough_space"] in (True, False)


def test_install_dry_run_touches_no_network_and_no_disk(tmp_path):
    root = tmp_path / "models"
    receipt = models.install(root, only="core", dry_run=True)
    assert receipt["ok"] is True
    assert all(item["status"] == "would_download" for item in receipt["items"])
    # smallest first, so a slow link still completes something usable
    sizes = [item["expected_bytes"] for item in receipt["items"]]
    assert sizes == sorted(sizes)
    assert not (root / "ComfyUI").exists()
    assert "install:" in models.summarise(receipt)


def test_install_reuses_a_valid_file_and_replaces_a_broken_one(tmp_path):
    root = tmp_path / "models"
    entry = models.wanted_entries("core")[0]
    dest = models.entry_path(root, entry)
    dest.parent.mkdir(parents=True)
    make_safetensors(dest)

    receipt = models.install(root, only=entry["name"], dry_run=True)
    assert receipt["items"][0]["status"] == "present"
    assert receipt["items"][0]["verify"]["tensors"] == 2

    dest.write_bytes(b"<html>captive portal</html>")
    receipt = models.install(root, only=entry["name"], dry_run=True)
    assert receipt["items"][0]["status"] == "invalid_replaced"


def test_install_defers_cleanly_instead_of_being_killed(tmp_path):
    """A SIGKILL at the worker ceiling leaves no receipt; a deadline does."""
    root = tmp_path / "models"
    receipt = models.install(root, only="core", deadline_seconds=10)
    assert receipt["ok"] is True
    assert receipt["deferred"] and len(receipt["deferred"]) == 3
    assert all(item["status"] == "deferred" for item in receipt["items"])
    assert "waiting for the next run" in models.summarise(receipt)


def test_a_deadline_stops_the_transfer_and_keeps_what_it_holds(monkeypatch, tmp_path):
    """The measured shape of run 4: 1827 s spent, one 8 MB chunk short.

    Stopping on the deadline must not throw the ranges away, and it must say
    how much arrived - "failed" would read like the URL is broken, and the next
    run would start the 4 GB file from zero.
    """
    payload = bytes(range(256)) * 4096
    served = {"ranges": 0}

    def slow_range(url, start, end, timeout=45):
        time.sleep(0.05)
        served["ranges"] += 1
        return payload[start:end + 1]

    clock = _TickingClock(step=0.05)
    monkeypatch.setattr(models, "_range", slow_range)
    monkeypatch.setattr(models.time, "time", clock.time)
    dest = tmp_path / "slow.bin"
    with pytest.raises(models.PartialDownload) as exc:
        models.parallel_download("https://example.invalid/slow.bin", dest, len(payload),
                                 threads=1, chunk=8 * 1024, attempts=2,
                                 deadline=clock.now + 0.2)
    assert exc.value.written > 0
    assert exc.value.missing > 0
    assert exc.value.written + exc.value.missing == len(payload)
    assert "resumes next run" in str(exc.value)
    ledger = json.loads((tmp_path / "slow.bin.ranges.json").read_text(encoding="utf-8"))
    assert ledger["done"]                      # the finished ranges are banked
    assert len(ledger["done"]) * 8 * 1024 == exc.value.written


def test_install_trusts_the_host_when_it_says_the_file_is_shorter(monkeypatch, tmp_path):
    """The manifest said 4,269,265,676; hf said 4,265,146,304.

    Downloading to the manifest figure makes the last range run past the end of
    the file, and every attempt is refused - which is why six runs ended
    "14.6 MB to go" and never got closer.
    """
    seen = {}
    manifest_figure = 200 * 1024 * 1024
    host_figure = manifest_figure - 1024 * 1024     # inside the 1% tolerance
    entry = {"name": "short", "set": "core", "kind": "checkpoint", "file": "short.bin",
             "urls": ["/x/short.bin"], "size": manifest_figure,
             "min_bytes": 100 * 1024 * 1024, "note": "test entry"}
    monkeypatch.setattr(models, "MANIFEST", [entry])
    monkeypatch.setattr(models, "probe", lambda url, timeout=20: {"url": url, "status": 200,
                                                                 "length": host_figure})

    def fake_parallel(url, dest, total, threads=6, chunk=8 * 1024 * 1024, attempts=8,
                      log=None, deadline=None):
        seen["total"] = total
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\0" * 1024)
        return {"url": url, "bytes": total, "written_bytes": total, "seconds": 1.0}

    monkeypatch.setattr(models, "parallel_download", fake_parallel)
    monkeypatch.setattr(models, "verify_file", lambda path: {"bytes": host_figure,
                                                             "format": "fake"})
    receipt = models.install(tmp_path / "models", only="short")
    assert seen["total"] == host_figure
    item = receipt["items"][0]
    assert item["status"] == "downloaded"
    assert item["size_source"] == "server"
    assert item["size_delta"] == host_figure - manifest_figure


def test_a_ledger_for_a_byte_longer_file_keeps_its_ranges(range_server, tmp_path):
    chunk = 64 * 1024
    total = len(range_server["payload"])
    dest = tmp_path / "shorter.bin"
    banked = total + 4096                       # the figure the manifest used
    (tmp_path / "shorter.bin.part").write_bytes(range_server["payload"] + b"\0" * 4096)
    (tmp_path / "shorter.bin.ranges.json").write_text(json.dumps({
        "total": banked, "url": "https://elsewhere/other-mirror",
        "done": [[0, chunk - 1], [chunk, 2 * chunk - 1]]}), encoding="utf-8")

    result = models.parallel_download(range_server["url"], dest, total, threads=2,
                                      chunk=chunk, attempts=2)

    assert dest.stat().st_size == total        # trimmed to the host's figure
    assert dest.read_bytes() == range_server["payload"]
    assert len(range_server["state"]["requests"]) == 4 - 2


def test_a_half_transfer_is_waiting_not_failed(monkeypatch, tmp_path):
    """A run that ends one chunk short must not read like a broken download."""
    entry = {"name": "half", "set": "core", "kind": "checkpoint", "file": "half.bin",
             "urls": ["/x/half.bin"], "size": 256 * 1024 * 1024,
             "min_bytes": 100 * 1024 * 1024, "note": "test entry"}
    monkeypatch.setattr(models, "MANIFEST", [entry])
    monkeypatch.setattr(models, "probe", lambda url, timeout=20: {"url": url, "status": 206,
                                                                 "length": entry["size"]})

    def one_pass_then_out(url, dest, total, threads=6, chunk=8 * 1024 * 1024,
                          attempts=8, log=None, deadline=None):
        raise models.PartialDownload("half.bin: 7.5 MB still missing at a 8388608-byte "
                                     "granularity; it resumes next run",
                                     written=1024 * 1024, missing=7 * 1024 * 1024 + 500 * 1024)

    monkeypatch.setattr(models, "parallel_download", one_pass_then_out)
    receipt = models.install(tmp_path / "models", only="half")
    assert receipt["ok"] is True
    item = receipt["items"][0]
    assert item["status"] == "deferred"
    assert item["missing_bytes"] == 7 * 1024 * 1024 + 500 * 1024
    assert receipt["bytes_downloaded"] >= 1024 * 1024
    assert receipt["bytes_remaining"] == item["missing_bytes"]
    text = models.summarise(receipt)
    assert "waiting for the next run: half" in text
    assert "failed" not in text


def test_verify_reports_missing_files_as_not_ok(tmp_path):
    receipt = models.verify_all(tmp_path / "models", only="core")
    assert receipt["ok"] is False
    assert all(item["status"] == "missing_or_invalid" for item in receipt["items"])
    assert "verify:" in models.summarise(receipt)


def test_main_writes_a_receipt_file(tmp_path):
    out = tmp_path / "receipt.json"
    code = models.main(["--root", str(tmp_path / "models"), "--action", "survey",
                        "--no-network", "--out", str(out), "--quiet"])
    assert code == 0
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert receipt["schema"] == "cgmd.models.v1"
    assert receipt["action"] == "survey"
    assert "summary" in receipt


def test_human_sizes_are_readable():
    assert models.human(1024) == "1.0 KB"
    assert models.human(None) == "?"
    assert models.human(4_269_265_676).endswith("GB")


class _TickingClock(object):
    """A stand-in for ``time`` whose ``time()`` advances on every reading.

    Wall-clock deadlines inside a loop are the real behaviour, but a test that
    waits on a real clock is flaky; this one advances a fixed step per call.
    """

    def __init__(self, step=0.05):
        self.step = step
        self.now = 1_000.0

    def time(self):
        self.now += self.step
        return self.now

    def sleep(self, seconds):
        self.now += seconds
