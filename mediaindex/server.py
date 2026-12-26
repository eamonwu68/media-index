# -*- coding: utf-8 -*-
"""Local HTTP API + static dashboard server for MediaIndex (stdlib only)."""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import psutil

from . import analyzer, config, db, scanner
from .worker import worker

log = logging.getLogger("mediaindex.server")

APP_STARTED_AT = db.now_iso()
_scan_lock = threading.Lock()
_scan_state: dict = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "source_ids": None,
    "last_result": None,
}
_services_started = False
_services_lock = threading.Lock()

_hw_lock = threading.Lock()
_hw_cache: dict = {"ts": 0.0, "gpu": None, "system": None}
_ollama_cache: dict = {"ts": 0.0, "data": None}


# ---------------------------------------------------------------------------
# hardware / ollama info (cached; polling the UI every 2s must stay cheap)
# ---------------------------------------------------------------------------
def _num(value):
    try:
        return float(str(value).strip())
    except Exception:
        return None


def _gpu_info() -> dict:
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,"
             "temperature.gpu,power.draw,driver_version", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, creationflags=creationflags,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return {"available": False, "error": (out.stderr or "nvidia-smi no output")[:200]}
        parts = [p.strip() for p in out.stdout.strip().splitlines()[0].split(",")]
        return {
            "available": True,
            "name": parts[0],
            "vram_total_mb": _num(parts[1]),
            "vram_used_mb": _num(parts[2]),
            "vram_free_mb": _num(parts[3]),
            "utilization": _num(parts[4]),
            "temperature_c": _num(parts[5]),
            "power_w": _num(parts[6]),
            "driver": parts[7] if len(parts) > 7 else None,
        }
    except Exception as exc:
        return {"available": False, "error": str(exc)[:200]}


def _hardware() -> dict:
    with _hw_lock:
        if time.time() - _hw_cache["ts"] < 3.0 and _hw_cache["gpu"] is not None:
            return {"gpu": _hw_cache["gpu"], "system": _hw_cache["system"]}
        gpu = _gpu_info()
        vm = psutil.virtual_memory()
        cpu = psutil.cpu_percent(interval=None)
        sysinfo = {
            "ram_total_gb": round(vm.total / 1024 ** 3, 1),
            "ram_used_gb": round(vm.used / 1024 ** 3, 1),
            "ram_percent": round(vm.percent, 1),
            "cpu_percent": cpu,
            "cpu_count": psutil.cpu_count(logical=True),
        }
        _hw_cache.update(ts=time.time(), gpu=gpu, system=sysinfo)
        return {"gpu": gpu, "system": sysinfo}


def _ollama_info(settings: dict) -> dict:
    with _hw_lock:
        fresh = time.time() - _ollama_cache["ts"] < 3.0 and _ollama_cache["data"] is not None
        data = dict(_ollama_cache["data"]) if fresh else None
    if data is None:
        data = analyzer.check_ollama(timeout=2.0)
        with _hw_lock:
            _ollama_cache.update(ts=time.time(), data=data)
    target = settings.get("model", config.MODEL_DEFAULT)
    names = [m.get("name", "") for m in data.get("models", [])]
    data = dict(data)
    data["model"] = target
    data["model_ready"] = target in names or (target + ":latest") in names
    return data


# ---------------------------------------------------------------------------
# background services
# ---------------------------------------------------------------------------
def trigger_scan_async(source_ids: list[int] | None = None) -> bool:
    global _scan_state
    with _scan_lock:
        if _scan_state["running"]:
            return False
        _scan_state = {
            "running": True,
            "started_at": db.now_iso(),
            "finished_at": None,
            "source_ids": source_ids,
            "last_result": None,
        }

    def run():
        results = []
        try:
            results = scanner.scan_sources(source_ids)
        except Exception as exc:
            log.exception("scan thread crashed")
            results = [{"error": str(exc)}]
            db.log_event("error", "扫描失败：%s" % str(exc)[:400])
        finally:
            with _scan_lock:
                _scan_state["running"] = False
                _scan_state["finished_at"] = db.now_iso()
                _scan_state["last_result"] = results
            worker.notify()

    threading.Thread(target=run, name="media-scan", daemon=True).start()
    return True


def _scan_state_copy() -> dict:
    with _scan_lock:
        return dict(_scan_state)


def _watcher() -> None:
    """Rescan enabled sources on start and at the configured interval."""
    time.sleep(1.0)
    last_auto = 0.0
    while True:
        try:
            settings = db.get_settings()
            interval = int(settings.get("auto_rescan_minutes", 10) or 0)
            due = last_auto == 0.0 or (interval > 0 and time.time() - last_auto >= interval * 60)
            if due:
                last_auto = time.time()
                trigger_scan_async(None)
        except Exception:
            log.exception("watcher error")
        time.sleep(5.0)


def start_services() -> None:
    global _services_started
    with _services_lock:
        if _services_started:
            return
        db.init_storage()
        worker.start_thread()
        threading.Thread(target=_watcher, name="media-watcher", daemon=True).start()
        db.log_event("info", "素材索引服务已启动（端口 %d，模型 %s）" % (
            config.PORT, db.get_settings().get("model", config.MODEL_DEFAULT)))
        _services_started = True


# ---------------------------------------------------------------------------
# overview payload
# ---------------------------------------------------------------------------
def build_overview() -> dict:
    settings = db.get_settings()
    stats = db.get_stats()
    sources = db.list_sources()
    ws = worker.state()
    ws["auto_process"] = bool(settings.get("auto_process", True))
    ws["pending"] = stats.get("pending", 0)
    hw = _hardware()
    ollama = _ollama_info(settings)
    recent = []
    try:
        recent = db.list_assets(limit=4, status="done").get("items", [])
    except Exception:
        log.exception("recent list failed")
    return {
        "app": {
            "name": config.APP_NAME,
            "name_cn": config.APP_NAME_CN,
            "version": config.APP_VERSION,
            "data_dir": str(config.DATA_DIR),
            "db_path": str(config.DB_PATH),
            "base_dir": str(config.BASE_DIR),
            "python_exe": (sys.executable.replace("pythonw.exe", "python.exe")
                           if sys.executable.lower().endswith("pythonw.exe") else sys.executable),
            "started_at": APP_STARTED_AT,
            "port": config.PORT,
            "video_ready": False,
        },
        "recent": recent,
        "stats": stats,
        "worker": ws,
        "scan": _scan_state_copy(),
        "ollama": ollama,
        "gpu": hw["gpu"],
        "system": hw["system"],
        "settings": settings,
        "sources": sources,
        "recent_events": db.get_events(30),
        "meta": {
            "categories": config.CATEGORIES,
            "usage_options": config.USAGE_OPTIONS,
            "image_exts": sorted(config.IMAGE_EXTS),
            "video_exts": sorted(config.VIDEO_EXTS),
            "default_include": config.DEFAULT_INCLUDE,
            "prompt_version": config.PROMPT_VERSION,
        },
    }


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _as_pattern_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[\n,;]+", value)
    elif isinstance(value, list):
        parts = [str(x) for x in value]
    else:
        raise ApiError("include / exclude 需要是列表或逗号分隔的字符串")
    result = []
    for p in parts:
        p = p.strip()
        if p and p not in result:
            result.append(p)
    return result


def _clean_source_payload(data: dict, existing: dict | None = None) -> dict:
    if not isinstance(data, dict):
        raise ApiError("请求体必须是 JSON 对象")
    merged = dict(existing or {})
    for key in ("name", "path", "types", "include", "exclude", "recursive", "enabled"):
        if key in data:
            merged[key] = data[key]
    name = str(merged.get("name") or "").strip()
    if not name:
        raise ApiError("请填写来源名称")
    if len(name) > 80:
        raise ApiError("来源名称最多 80 个字符")
    path = str(merged.get("path") or "").strip().strip('"').strip("'")
    if not path:
        raise ApiError("请填写文件夹路径")
    path = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
    if not os.path.isdir(path):
        raise ApiError("文件夹不存在：%s" % path)
    types = merged.get("types") or ["image"]
    if isinstance(types, str):
        types = [types]
    types = [t for t in types if t in ("image", "video")]
    if not types:
        raise ApiError("至少选择一种类型（图片）")
    if "video" in types:
        raise ApiError("视频识别尚未启用：当前只索引图片，等 RTX 2080 Ti 22G 回来后我们再开启视频。")
    include = _as_pattern_list(merged.get("include"))
    if not include:
        include = list(config.DEFAULT_INCLUDE)
    exclude = _as_pattern_list(merged.get("exclude"))
    recursive = bool(merged.get("recursive", True))
    enabled = bool(merged.get("enabled", True))
    # path uniqueness
    conn = db.connect()
    try:
        for row in conn.execute("SELECT id, path FROM sources").fetchall():
            if existing and row["id"] == existing.get("id"):
                continue
            if os.path.normcase(os.path.normpath(row["path"])) == os.path.normcase(os.path.normpath(path)):
                raise ApiError("这个文件夹已经是一个来源了：%s" % row["path"])
    finally:
        conn.close()
    return {
        "name": name, "path": path, "types": types, "include": include, "exclude": exclude,
        "recursive": recursive, "enabled": enabled,
    }


def _clean_settings_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ApiError("请求体必须是 JSON 对象")
    out: dict = {}
    current = db.get_settings()
    if "model" in data:
        model = str(data["model"]).strip()
        if not model or len(model) > 120:
            raise ApiError("模型名称不合法")
        out["model"] = model
    if "max_edge" in data:
        try:
            v = int(data["max_edge"])
        except Exception:
            raise ApiError("图片长边必须是整数")
        if not (384 <= v <= 1600):
            raise ApiError("图片长边建议在 384–1600 之间（8GB 显存推荐 768）")
        out["max_edge"] = v
    if "num_ctx" in data:
        try:
            v = int(data["num_ctx"])
        except Exception:
            raise ApiError("上下文长度必须是整数")
        if not (2048 <= v <= 16384):
            raise ApiError("上下文长度只能在 2048–16384 之间（8GB 显存推荐 4096）")
        out["num_ctx"] = v
    if "max_tags" in data:
        try:
            v = int(data["max_tags"])
        except Exception:
            raise ApiError("每类标签数必须是整数")
        if not (1 <= v <= 10):
            raise ApiError("每类标签数在 1–10 之间")
        out["max_tags"] = v
    if "temperature" in data:
        try:
            v = float(data["temperature"])
        except Exception:
            raise ApiError("temperature 必须是数字")
        if not (0.0 <= v <= 1.0):
            raise ApiError("temperature 在 0–1 之间")
        out["temperature"] = v
    if "auto_process" in data:
        out["auto_process"] = bool(data["auto_process"])
    if "auto_rescan_minutes" in data:
        try:
            v = int(data["auto_rescan_minutes"])
        except Exception:
            raise ApiError("自动扫描间隔必须是整数（分钟）")
        if not (0 <= v <= 1440):
            raise ApiError("自动扫描间隔在 0–1440 分钟之间（0 = 关闭）")
        out["auto_rescan_minutes"] = v
    if "custom_instruction" in data:
        text = str(data["custom_instruction"] or "").strip()
        if len(text) > 1000:
            raise ApiError("自定义指令最多 1000 字")
        out["custom_instruction"] = text
    if not out:
        raise ApiError("没有可保存的参数")
    out["temperature"] = out.get("temperature", float(current.get("temperature", 0.2)))
    return out


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "MediaIndex/" + config.APP_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the console quiet; errors go through logging
        return

    # ------------------------------------------------------------- responses
    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _ok(self, payload=None) -> None:
        data = {"ok": True}
        if payload:
            data.update(payload)
        self._json(200, data)

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"ok": False, "error": message})

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ApiError("请求体太大", 413)
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ApiError("请求体不是合法 JSON：%s" % exc)

    def _serve_file(self, file_path: Path) -> None:
        try:
            full = file_path.resolve()
            if not str(full).startswith(str(config.STATIC_DIR.resolve())):
                self._error(403, "forbidden")
                return
            if not full.is_file():
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            ctype = mimetypes.guess_type(str(full))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send(200, full.read_bytes(), ctype)
        except Exception:
            log.exception("serve static failed")
            self._error(500, "读取静态文件失败")

    # ---------------------------------------------------------------- verbs
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        qs = parse_qs(parsed.query)
        try:
            if method == "GET":
                self._route_get(path, qs)
            elif method in ("POST", "PUT", "DELETE"):
                self._route_write(method, path)
            else:
                self._error(405, "method not allowed")
        except ApiError as exc:
            self._error(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            log.error("API error on %s %s: %s\n%s", method, path, exc, traceback.format_exc())
            try:
                self._error(500, "内部错误：%s" % str(exc)[:300])
            except Exception:
                pass

    # ------------------------------------------------------------------- GET
    def _route_get(self, path: str, qs: dict) -> None:
        if path in ("/", "/index.html"):
            self._serve_file(config.STATIC_DIR / "index.html")
            return
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            if "/" in name or "\\" in name or ".." in name:
                self._error(404, "not found")
                return
            self._serve_file(config.STATIC_DIR / name)
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if path == "/api/health":
            self._json(200, {"ok": True, "app": config.APP_NAME, "version": config.APP_VERSION,
                             "started_at": APP_STARTED_AT})
            return
        if path == "/api/overview":
            self._json(200, build_overview())
            return
        if path == "/api/assets":
            def one(name, default=None):
                v = qs.get(name)
                return v[0] if v else default
            try:
                limit = int(one("limit", "30") or 30)
                offset = int(one("offset", "0") or 0)
                source_id = int(one("source_id")) if one("source_id") else None
            except ValueError:
                raise ApiError("limit / offset / source_id 必须是数字")
            result = db.list_assets(
                limit=limit, offset=offset, status=one("status", "done"),
                source_id=source_id, q=one("q", "") or "",
                usage=one("usage", "") or "", tag=one("tag", "") or "",
            )
            self._json(200, result)
            return
        m = re.fullmatch(r"/api/assets/(\d+)/thumb", path)
        if m:
            f = config.THUMBS_DIR / ("%s.jpg" % m.group(1))
            if not f.is_file():
                self._send(404, b"no thumbnail", "text/plain; charset=utf-8")
            else:
                self._send(200, f.read_bytes(), "image/jpeg")
            return
        m = re.fullmatch(r"/api/assets/(\d+)", path)
        if m:
            asset = db.get_asset(int(m.group(1)))
            if not asset:
                self._error(404, "素材不存在")
                return
            source = db.get_source(asset["source_id"])
            asset["source_name"] = source["name"] if source else ""
            asset["source_path"] = source["path"] if source else ""
            asset["shots"] = db.get_shots(asset["id"])
            self._json(200, asset)
            return
        if path == "/api/sources":
            self._json(200, {"sources": db.list_sources()})
            return
        if path == "/api/events":
            try:
                limit = int(qs.get("limit", ["40"])[0])
            except Exception:
                limit = 40
            self._json(200, {"events": db.get_events(limit)})
            return
        self._error(404, "not found")

    # ----------------------------------------------------------------- writes
    def _route_write(self, method: str, path: str) -> None:
        data = self._body() if method != "DELETE" else {}

        if method == "POST" and path == "/api/scan":
            source_ids = None
            if isinstance(data.get("source_id"), (int, str)) and str(data.get("source_id")).strip():
                try:
                    source_ids = [int(data["source_id"])]
                except ValueError:
                    raise ApiError("source_id 不合法")
            started = trigger_scan_async(source_ids)
            self._ok({"started": started, "already_running": (not started)})
            return

        if method == "POST" and path == "/api/worker/start":
            state = worker.start()
            self._ok({"worker": state})
            return
        if method == "POST" and path == "/api/worker/pause":
            state = worker.pause()
            self._ok({"worker": state})
            return

        if method == "POST" and path == "/api/settings":
            patch = _clean_settings_payload(data)
            before = db.get_settings()
            saved = db.save_settings(patch)
            if any(before.get(k) != saved.get(k) for k in patch):
                db.log_event("info", "已更新识别参数：模型 %s，长边 %spx，上下文 %s，每类标签 ≤%s" % (
                    saved.get("model"), saved.get("max_edge"), saved.get("num_ctx"), saved.get("max_tags")))
            worker.notify()
            self._ok({"settings": saved})
            return

        if method == "POST" and path == "/api/sources":
            clean = _clean_source_payload(data)
            try:
                source = db.create_source(clean)
            except Exception as exc:
                raise ApiError("新建来源失败：%s" % str(exc)[:300])
            db.log_event("info", "添加来源「%s」：%s" % (source["name"], source["path"]))
            if source["enabled"]:
                trigger_scan_async([source["id"]])
            self._ok({"source": source})
            return

        m = re.fullmatch(r"/api/sources/(\d+)", path)
        if m and method == "PUT":
            sid = int(m.group(1))
            existing = db.get_source(sid)
            if not existing:
                raise ApiError("来源不存在", 404)
            clean = _clean_source_payload(data, existing)
            updated = db.update_source(sid, clean)
            if updated is None:
                raise ApiError("来源不存在", 404)
            db.log_event("info", "更新来源「%s」：%s" % (updated["name"], updated["path"]))
            if updated["enabled"]:
                trigger_scan_async([sid])
            self._ok({"source": updated})
            return
        if m and method == "DELETE":
            sid = int(m.group(1))
            existing = db.get_source(sid)
            if not existing:
                raise ApiError("来源不存在", 404)
            names = existing["name"]
            db.delete_source(sid)
            db.log_event("info", "移除来源「%s」（只移除索引，不改原文件夹）" % names)
            self._ok({})
            return

        m = re.fullmatch(r"/api/assets/(\d+)/reanalyze", path)
        if m and method == "POST":
            aid = int(m.group(1))
            asset = db.get_asset(aid)
            if not asset:
                raise ApiError("素材不存在", 404)
            if asset["status"] == "processing":
                raise ApiError("这张正在分析中", 409)
            if db.reset_asset_for_reanalysis(aid):
                worker.notify()
                self._ok({"asset_id": aid})
            else:
                raise ApiError("无法重新排队", 400)
            return

        if method == "POST" and path == "/api/retry-failed":
            n = db.retry_failed()
            worker.notify()
            self._ok({"requeued": n})
            return
        if method == "POST" and path == "/api/reanalyze-all":
            if not data.get("confirm"):
                raise ApiError("需要 confirm=true 才能全部重跑")
            n = db.requeue_all_done()
            worker.notify()
            self._ok({"requeued": n})
            return

        self._error(404, "not found")


class MediaHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(host: str | None = None, port: int | None = None) -> MediaHTTPServer:
    return MediaHTTPServer(((host or config.HOST), int(port or config.PORT)), Handler)


def run_server(host: str | None = None, port: int | None = None) -> None:
    server = make_server(host, port)
    try:
        server.serve_forever(poll_interval=0.3)
    finally:
        server.server_close()
