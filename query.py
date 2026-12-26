# -*- coding: utf-8 -*-
"""AI-friendly command line interface to the MediaIndex feature store.

Everything is read from the local HTTP API (the dashboard process must be running).
Output is UTF-8 JSON so an assistant or script can consume it directly.

    python query.py search "深色 界面 对话"
    python query.py search "夜景" --usage 片头 --tag 城市 --limit 5
    python query.py get 1
    python query.py stats
    python query.py sources
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_PORT = int(os.environ.get("MEDIAINDEX_PORT", "8766"))
BASE = os.environ.get("MEDIAINDEX_URL", "http://127.0.0.1:%d" % DEFAULT_PORT).rstrip("/")


def _get(path: str, params: dict | None = None):
    url = BASE + path
    if params:
        cleaned = {k: v for k, v in params.items() if v not in (None, "")}
        if cleaned:
            url += "?" + urllib.parse.urlencode(cleaned)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            raise RuntimeError(payload.get("error") or str(exc))
        except Exception:
            raise RuntimeError("HTTP %d: %s" % (exc.code, exc.reason))
    except urllib.error.URLError as exc:
        raise RuntimeError(
            "无法连接 MediaIndex（%s）。请先启动素材索引台：%s" % (BASE, exc.reason)
        )


def _emit(payload) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def compact_item(a: dict) -> dict:
    analysis = a.get("analysis") or {}
    thumb = a.get("thumb_url") or ""
    if thumb.startswith("/"):
        thumb = BASE + thumb
    out = {
        "asset_id": a.get("id"),
        "filename": a.get("filename"),
        "path": a.get("path"),
        "media_type": a.get("media_type"),
        "source": a.get("source_name") or a.get("source_id"),
        "width": a.get("width"),
        "height": a.get("height"),
        "orientation": a.get("orientation"),
        "size_bytes": a.get("size_bytes"),
        "duration_ms": a.get("duration_ms"),
        "caption": a.get("caption"),
        "summary": a.get("summary"),
        "tags": (analysis.get("tags") or {}),
        "quality": analysis.get("quality"),
        "ocr_text": a.get("ocr_text"),
        "analyzed_at": a.get("analyzed_at"),
        "model": a.get("model"),
        "thumb_url": thumb,
    }
    if a.get("shots"):
        out["shots"] = [
            {
                "start_ms": s.get("start_ms"), "end_ms": s.get("end_ms"),
                "caption": s.get("caption"),
            }
            for s in a.get("shots") or []
        ]
    return out


def cmd_search(args) -> int:
    data = _get("/api/assets", {
        "q": args.query, "status": args.status, "limit": args.limit,
        "source_id": args.source_id, "usage": args.usage, "tag": args.tag,
    })
    items = data.get("items", [])
    _emit({
        "query": {"text": args.query, "usage": args.usage, "tag": args.tag, "status": args.status},
        "total": data.get("total"),
        "count": len(items),
        "hint": "图片的 shots 时间区间为 0..0；视频将在启用后返回多个带 start_ms/end_ms 的镜头。",
        "results": [compact_item(a) for a in items],
    })
    return 0


def cmd_get(args) -> int:
    asset = _get("/api/assets/%d" % args.asset_id)
    asset.pop("analysis_json", None)
    _emit(asset)
    return 0


def cmd_stats(_args) -> int:
    d = _get("/api/overview")
    _emit({
        "endpoint": BASE,
        "stats": d.get("stats"),
        "worker": d.get("worker"),
        "scan": d.get("scan"),
        "model": d.get("settings", {}).get("model"),
        "model_ready": d.get("ollama", {}).get("model_ready"),
        "ollama_ok": d.get("ollama", {}).get("ok"),
        "sources": [
            {"id": s["id"], "name": s["name"], "path": s["path"], "enabled": s["enabled"],
             "types": s["types"], "stats": s["stats"]}
            for s in d.get("sources", [])
        ],
    })
    return 0


def cmd_sources(_args) -> int:
    _emit({"sources": _get("/api/sources").get("sources", [])})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="MediaIndex CLI — query the local feature store as JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("search", help="按中文描述、用途或标签找素材")
    p.add_argument("query", nargs="?", default="", help="自由文本查询（描述 / OCR / 标签 / 文件名）")
    p.add_argument("--usage", default="", help="剪辑用途精确筛选，如 片头 / 封面 / 参考素材")
    p.add_argument("--tag", default="", help="任一分类的标签精确筛选，如 夜景 / 软件界面")
    p.add_argument("--source-id", type=int, default=None, help="只在该来源内搜索")
    p.add_argument("--status", default="done", choices=["done", "all", "queue", "failed", "missing"])
    p.add_argument("--limit", type=int, default=8)
    p.set_defaults(func=cmd_search)
    p = sub.add_parser("get", help="取单个素材的完整记录")
    p.add_argument("asset_id", type=int)
    p.set_defaults(func=cmd_get)
    p = sub.add_parser("stats", help="索引统计与队列状态")
    p.set_defaults(func=cmd_stats)
    p = sub.add_parser("sources", help="列出索引范围")
    p.set_defaults(func=cmd_sources)
    args = parser.parse_args()
    try:
        return args.func(args)
    except RuntimeError as exc:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
