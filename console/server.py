"""Arena Console HTTP 层：只有 JSON API + 两个静态页，没有服务端模板。"""
from __future__ import annotations
import argparse, json, mimetypes, os, socket, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import bridge, data

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
PROMPTS = os.path.join(HERE, "prompts")


def _json(handler, obj, code=200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _file(handler, path):
    if not os.path.isfile(path):
        _json(handler, {"error": "not found"}, 404)
        return
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    with open(path, "rb") as fh:
        body = fh.read()
    handler.send_response(200)
    handler.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _text(handler, obj, ctype="text/plain; charset=utf-8", code=200):
    body = obj.encode("utf-8") if isinstance(obj, str) else obj
    handler.send_response(code)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    server_version = "ArenaConsole/2.1"

    def log_message(self, fmt, *args):  # 安静一点
        sys.stderr.write("console %s - %s\n" % (self.address_string(), fmt % args))

    # ------------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, query = parsed.path, urllib.parse.parse_qs(parsed.query)

        if path == "/api/overview":
            return _json(self, data.overview())
        if path == "/api/sessions":
            conv = data.conversations()
            return _json(self, {"sessions": conv.get("sessions", []),
                                "summary": conv.get("summary", {})})
        if path == "/api/prompts":
            return _json(self, data.prompts())
        if path == "/api/skills":
            skills = data.collect_skills()
            light = [{k: v for k, v in s.items() if k != "body"} for s in skills]
            return _json(self, {"skills": light})
        if path == "/api/skill":
            name = (query.get("name") or [""])[0]
            for s in data.collect_skills():
                if s["name"] == name:
                    return _json(self, s)
            return _json(self, {"error": "no such skill", "name": name}, 404)
        if path == "/api/open":
            return _json(self, {"items": data.open_questions()})
        if path == "/api/bundle":
            # 一键导出全部 skills + 提示词台账，供硬盘/Drive 复刻
            skills = data.collect_skills()
            name = (query.get("name") or [""])[0]
            fmt = (query.get("format") or ["md"])[0]
            if fmt == "json" or not name:
                return _json(self, {
                    "schema": "arena.skills.bundle.v1",
                    "generated_at": data.overview()["generated_at"],
                    "prompts": data.prompts().get("items", []),
                    "skills": skills,
                })
            if name == "index":
                lines = ["# Arena skills index", "", "Generated from the latest SKILL.md on each remote branch.", ""]
                for skill in skills:
                    lines.append("- **%s** — %s (`%s`, %s, %s)" % (
                        skill["title"], skill.get("description") or skill.get("heading") or "",
                        skill["branch"], skill["date"], skill["commit"]))
                return _text(self, "\n".join(lines) + "\n", "text/markdown; charset=utf-8")
            for s in skills:
                if s["name"] == name:
                    return _text(self, s["body"], "text/markdown; charset=utf-8")
            return _json(self, {"error": "no such skill"}, 404)
        if path == "/api/receipts":
            doc = data.receipts()
            kind = (query.get("kind") or [""])[0]
            status = (query.get("status") or [""])[0]
            limit = int((query.get("limit") or ["120"])[0])
            rows = [r for r in doc.get("receipts", [])
                    if (not kind or r.get("kind") == kind)
                    and (not status or r.get("status") == status)]
            rows = rows[-limit:][::-1]
            return _json(self, {"count": doc.get("count"), "by_status": doc.get("by_status"),
                                "by_kind": doc.get("by_kind"), "rows": rows})
        if path == "/api/last-success":
            return _json(self, {"kinds": data.last_success()})
        if path == "/api/repair-plan":
            return _json(self, {"items": data.repair_plan()})
        if path == "/api/network":
            return _json(self, data.network_evidence())
        if path == "/api/selfcheck":
            rep = data.selfcheck()
            return _json(self, {"checked_at": rep.get("checked_at"), "overall": rep.get("overall"),
                                "summary": rep.get("summary"), "desk": rep.get("desk"),
                                "checks": rep.get("checks") or []})
        if path == "/api/grants":
            g = data.grants()
            return _json(self, {"grants": g.get("grants", []), "comment": g.get("_comment", "")})
        if path == "/api/desk":
            force = (query.get("refresh") or [""])[0] == "1"
            return _json(self, bridge.live_desk(force=force))
        if path == "/api/queue":
            force = (query.get("refresh") or [""])[0] == "1"
            return _json(self, bridge.queue_snapshot(force=force))
        if path == "/api/receipt":
            job_id = (query.get("id") or [""])[0]
            if not job_id:
                return _json(self, {"error": "id is required"}, 400)
            try:
                receipt = bridge.receipt_detail(job_id, force=(query.get("refresh") or ["1"])[0] != "0")
            except ValueError as exc:
                return _json(self, {"error": str(exc)}, 400)
            if receipt is None:
                return _json(self, {"error": "receipt not found", "id": job_id}, 404)
            return _json(self, {"receipt": receipt})
        if path == "/api/chats":
            chat_id = (query.get("id") or [""])[0]
            if chat_id:
                try:
                    chat = bridge.get_chat(chat_id)
                except ValueError as exc:
                    return _json(self, {"error": str(exc)}, 400)
                if chat is None:
                    return _json(self, {"error": "chat not found", "id": chat_id}, 404)
                return _json(self, {"chat": chat})
            return _json(self, {"chats": bridge.list_chats()})
        if path == "/api/drive":
            return _json(self, bridge.drive_snapshot())
        if path == "/api/disk":
            return _json(self, bridge.disk_snapshot())
        if path == "/api/procedure":
            # 远程修复模块的原文，供工作台展示与复制
            name = (query.get("name") or ["remote-fix"])[0]
            if not name.replace("-", "").isalnum():
                return _json(self, {"error": "bad name"}, 400)
            target = os.path.join(data.ROOT, "skills", "cgmd-hub", "procedures", name + ".ps1")
            if not os.path.isfile(target):
                return _json(self, {"error": "no such procedure"}, 404)
            with open(target, encoding="utf-8") as fh:
                return _json(self, {"name": name, "body": fh.read()})
        if path == "/api/health":
            return _json(self, {"ok": True, "port": self.server.server_address[1],
                                "lan": lan_ip()})

        # static
        if path in ("/", "/index.html"):
            return _file(self, os.path.join(ASSETS, "index.html"))
        if path.startswith("/assets/"):
            safe = os.path.normpath(path.lstrip("/")).replace("\\", "/")
            target = os.path.abspath(os.path.join(HERE, safe))
            try:
                inside_assets = os.path.commonpath([ASSETS, target]) == ASSETS
            except ValueError:
                inside_assets = False
            if not inside_assets:
                return _json(self, {"error": "bad path"}, 400)
            return _file(self, target)
        return _json(self, {"error": "not found", "path": path}, 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return _json(self, {"error": "invalid Content-Length"}, 400)
        if length < 0 or length > 512 * 1024:
            return _json(self, {"error": "request body must be at most 512 KiB"}, 413)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return _json(self, {"error": "body must be valid UTF-8 JSON"}, 400)
        if not isinstance(body, dict):
            return _json(self, {"error": "body must be a JSON object"}, 400)

        if path == "/api/dispatch":
            try:
                return _json(self, bridge.dispatch_job(body), 202)
            except bridge.DispatchError as exc:
                return _json(self, {"error": str(exc), **exc.payload}, exc.status)
        if path == "/api/chats":
            try:
                chat = bridge.save_chat(body)
                return _json(self, {"ok": True, "chat": chat}, 201)
            except FileNotFoundError as exc:
                return _json(self, {"error": str(exc)}, 404)
            except ValueError as exc:
                return _json(self, {"error": str(exc)}, 400)
            except OSError as exc:
                return _json(self, {"error": "could not save chat", "detail": str(exc)[:300]}, 500)
        if path == "/api/refresh":
            result = bridge.refresh_remote(force=True)
            return _json(self, {"ok": bool(result.get("ok")), "refresh": result},
                          200 if result.get("ok") else 502)
        return _json(self, {"error": "not found", "path": path}, 404)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def serve(host="0.0.0.0", port=17900):
    httpd = Server((host, port), Handler)
    ip = lan_ip()
    print("Arena Console 2.1 -> http://%s:%d   (LAN: http://%s:%d)" % (host, port, ip, port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Arena Console 2.1")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=17900)
    a = ap.parse_args(argv)
    serve(a.host, a.port)


if __name__ == "__main__":
    main()
