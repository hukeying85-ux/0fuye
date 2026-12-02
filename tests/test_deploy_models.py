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
import struct
import threading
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
