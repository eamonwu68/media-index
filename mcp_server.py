# -*- coding: utf-8 -*-
"""MediaIndex MCP server (stdio).

Any MCP-capable assistant can call these tools while the local MediaIndex
dashboard is running. The MCP process itself is a thin client: it reads the
local HTTP API (127.0.0.1), never uploads anything and never needs the cloud.

Example client config:
  {
    "mcpServers": {
      "media-index": {
        "command": "D:\\...\\media-index\\.venv\\Scripts\\python.exe",
        "args": ["D:\\...\\media-index\\mcp_server.py"]
      }
    }
  }
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

try:  # mcp 2.x renamed FastMCP -> MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
except Exception:  # mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore


def _base() -> str:
    port = os.environ.get("MEDIAINDEX_PORT", "8766")
    return os.environ.get("MEDIAINDEX_URL", "http://127.0.0.1:%s" % port).rstrip("/")


def _get(path: str, params: dict | None = None) -> dict:
    url = _base() + path
    if params:
        cleaned = {k: v for k, v in params.items() if v not in (None, "", 0)}
        if cleaned:
            url += "?" + urllib.parse.urlencode(cleaned)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            raise RuntimeError(payload.get("error") or str(exc))
        except Exception:
            raise RuntimeError("HTTP %d: %s" % (exc.code, exc.reason))
    except urllib.error.URLError as exc:
        raise RuntimeError(
            "MediaIndex 服务未运行（%s）。请先启动素材索引台，然后再调用这个工具。" % _base()
        )


def _compact(a: dict) -> dict:
    analysis = a.get("analysis") or {}
    return {
        "asset_id": a.get("id"),
        "filename": a.get("filename"),
        "path": a.get("path"),
        "media_type": a.get("media_type"),
        "source": a.get("source_name") or a.get("source_id"),
        "width": a.get("width"),
        "height": a.get("height"),
        "orientation": a.get("orientation"),
        "duration_ms": a.get("duration_ms"),
        "caption": a.get("caption"),
        "summary": a.get("summary"),
        "tags": analysis.get("tags") or {},
        "quality": analysis.get("quality"),
        "ocr_text": a.get("ocr_text"),
        "analyzed_at": a.get("analyzed_at"),
        "thumb_url": _base() + a.get("thumb_url", "") if (a.get("thumb_url") or "").startswith("/") else a.get("thumb_url"),
    }


server = _Server("media-index")


@server.tool()
def search_assets(query: str = "", usage: str = "", tag: str = "", source_id: int = 0, limit: int = 8) -> str:
    """Search the local indexed media by Chinese description, usage or tag.

    Args:
        query: Free-text description, e.g. "深色 界面 对话 截图" or "夜景 城市". Matches captions, OCR text, tags and filenames.
        usage: Exact editing-usage filter, e.g. "片头", "空镜", "转场", "封面", "参考素材". Leave empty for any.
        tag: Exact tag in any category, e.g. "软件界面", "夜景". Leave empty for any.
        source_id: Optional source id to restrict the search (0 = all sources).
        limit: Maximum results to return (default 8, max 50).

    Returns a JSON object with total, count and results. Each result carries the absolute file path,
    a local thumbnail URL and the Chinese caption/tags. Images currently use a single 0..0 shot;
    video will later add shot-level start_ms/end_ms ranges.
    """
    data = _get("/api/assets", {
        "q": query, "usage": usage, "tag": tag, "status": "done",
        "source_id": source_id or None, "limit": max(1, min(int(limit or 8), 50)),
    })
    items = data.get("items", [])
    result = {"total": data.get("total", 0), "count": len(items),
              "results": [_compact(a) for a in items]}
    return json.dumps(result, ensure_ascii=False)


@server.tool()
def get_asset(asset_id: int) -> str:
    """Get the complete feature record for one indexed asset (caption, tags, OCR, quality, file info and shots)."""
    asset = _get("/api/assets/%d" % int(asset_id))
    return json.dumps(asset, ensure_ascii=False)


@server.tool()
def list_sources() -> str:
    """List indexed source folders with scope (types, include/exclude, recursion, enabled) and per-source counts."""
    data = _get("/api/sources")
    return json.dumps({"sources": data.get("sources", [])}, ensure_ascii=False)


@server.tool()
def index_stats() -> str:
    """Return index counts, worker/queue state, scan state, current model readiness and data directory."""
    d = _get("/api/overview")
    out = {
        "stats": d.get("stats"),
        "worker": d.get("worker"),
        "scan": d.get("scan"),
        "model": d.get("settings", {}).get("model"),
        "model_ready": d.get("ollama", {}).get("model_ready"),
        "data_dir": d.get("app", {}).get("data_dir"),
        "video_ready": d.get("app", {}).get("video_ready"),
    }
    return json.dumps(out, ensure_ascii=False)


if __name__ == "__main__":
    server.run(transport="stdio")
