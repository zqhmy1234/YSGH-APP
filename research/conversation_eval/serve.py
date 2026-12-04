"""本地标注服务：把审阅页上点出来的判定直接落盘。

为什么需要它
------------
审阅页是单文件 HTML。用 `file://` 双击打开时，判定只能存浏览器 localStorage，
想拿出来必须手动下载、再手动搬到 `data/labels/` —— 这一步没人会做，于是标注等于没标。

起这个服务后，页面用 `http://127.0.0.1:<port>/` 打开，点「保存」就直接写成
`data/labels/<date>.<署名>.jsonl`，全程不离开浏览器。

约定
----
· 只监听 127.0.0.1，不对外；不联网、不引第三方依赖（stdlib http.server）。
· 每次保存**整份覆盖**该作者当天的文件——幂等，重复点保存不会产生重复行。
· 文件名里的署名做白名单清洗，防止 `../` 之类跑出目录。
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

_SAFE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff_-]+")


def safe_name(name: str, fallback: str = "anon") -> str:
    """署名 → 安全文件名片段：只留中英文、数字、下划线与短横。"""
    s = _SAFE.sub("_", (name or "").strip())[:32].strip("_")
    return s or fallback


def label_path(labels_dir: Path, date: str, annotator: str) -> Path:
    return Path(labels_dir) / f"{safe_name(date, 'undated')}.{safe_name(annotator)}.jsonl"


def _write(path: Path, labels: list[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(x, ensure_ascii=False) for x in labels]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def make_handler(html_path: Path, labels_dir: Path):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 静音：每次保存打一行就够，不刷屏
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: dict) -> None:
            self._send(code, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            u = urlparse(self.path)
            if u.path in ("/", "/index.html", "/review.html"):
                body = Path(html_path).read_bytes()
                self._send(200, body, "text/html; charset=utf-8")
                return
            if u.path == "/labels":
                q = parse_qs(u.query)
                p = label_path(labels_dir, q.get("date", [""])[0], q.get("annotator", [""])[0])
                self._json(200, {"labels": _read(p), "path": str(p)})
                return
            if u.path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/labels":
                self._json(404, {"error": "not found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, json.JSONDecodeError) as e:
                self._json(400, {"error": f"非法请求体：{e}"})
                return

            labels = data.get("labels")
            if not isinstance(labels, list):
                self._json(400, {"error": "labels 必须是数组"})
                return
            date = str(data.get("date") or "")
            annotator = str(data.get("annotator") or "")
            if not annotator.strip():
                self._json(400, {"error": "缺少署名"})
                return

            # 服务端再兜一道：判「不通过」却没写依据的，不收
            bare = [f"{x.get('case_id')}/{x.get('rubric')}" for x in labels
                    if x.get("verdict") == "fail" and not str(x.get("note") or "").strip()]
            if bare:
                self._json(400, {"error": "「不通过」缺依据：" + "、".join(bare[:5])})
                return

            p = label_path(labels_dir, date, annotator)
            saved = _write(p, labels)
            print(f"  saved {saved:3d} → {p}")
            self._json(200, {"saved": saved, "path": str(p)})

    return Handler


def serve(html_path: Path, labels_dir: Path, port: int = 8765) -> None:
    html_path, labels_dir = Path(html_path), Path(labels_dir)
    if not html_path.exists():
        raise SystemExit(f"审阅页不存在：{html_path}（先跑 run_eval.py --html）")
    labels_dir.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(html_path, labels_dir))
    print(f"审阅页  http://127.0.0.1:{port}/")
    print(f"标注存  {labels_dir}")
    print("Ctrl-C 结束。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
