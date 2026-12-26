# -*- coding: utf-8 -*-
"""Read-only folder scanner. Originals are never renamed or moved."""
from __future__ import annotations

import fnmatch
import json
import os
import time
from pathlib import Path

from PIL import Image, ImageOps

from . import config, db

THUMB_EDGE = 720


def _load_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(x) for x in value]
    try:
        return [str(x) for x in json.loads(value or "[]")]
    except Exception:
        return []


def _pattern_matches(filename: str, rel_path: str, pattern: str) -> bool:
    pat = pattern.strip().lower().replace("/", "\\")
    if not pat:
        return False
    name = filename.lower()
    rel = rel_path.lower().replace("/", "\\")
    if "\\" in pat:
        if pat.startswith("**\\"):
            pat2 = pat[3:]
            if fnmatch.fnmatch(rel, pat2) or fnmatch.fnmatch(rel, "**\\" + pat2):
                return True
        return fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, "**\\" + pat)
    return fnmatch.fnmatch(name, pat)


def _is_excluded_dir(dirname: str, patterns: list[str]) -> bool:
    d = dirname.lower()
    for pat in patterns:
        p = pat.lower().replace("/", "\\").strip("\\")
        if not p:
            continue
        leaf = p.strip("\\*")
        if leaf == d:
            return True
        if p.startswith("**\\") and leaf == d:
            return True
    return False


def _orientation(width: int | None, height: int | None) -> str | None:
    if not width or not height:
        return None
    if height > width * 1.05:
        return "竖屏"
    if width > height * 1.05:
        return "横屏"
    return "方形"


def _make_thumbnail(path: str, asset_id: int) -> dict:
    """Create <data>/thumbs/<id>.jpg and return image metadata. Never writes next to the original."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        width, height = im.size
        rgb = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
            rgba = im.convert("RGBA")
            rgb.paste(rgba, mask=rgba.split()[-1])
        else:
            rgb = im.convert("RGB")
        rgb.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.Resampling.LANCZOS)
        out = config.THUMBS_DIR / ("%d.jpg" % asset_id)
        rgb.save(out, "JPEG", quality=86, optimize=True)
    return {
        "width": width,
        "height": height,
        "orientation": _orientation(width, height),
        "thumb_path": str(out),
    }


def scan_source(source_id: int) -> dict:
    """Discover image files under a source. Inserts pending rows; does not call the model."""
    started = time.time()
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            raise ValueError("来源不存在")
        source = dict(row)
        if not source["enabled"]:
            return {"source_id": source_id, "enabled": False, "seen": 0, "added": 0, "queued": 0, "missing": 0}
        root = Path(source["path"])
        if not root.is_dir():
            msg = "来源「%s」的文件夹不存在：%s" % (source["name"], root)
            db._insert_event(conn, "error", msg)
            conn.commit()
            return {"source_id": source_id, "error": msg, "seen": 0, "added": 0, "queued": 0, "missing": 0}

        types = set(_load_list(source["types"]))
        include = _load_list(source["include"])
        exclude = _load_list(source["exclude"])
        allowed_exts: set[str] = set()
        if "image" in types:
            allowed_exts |= config.IMAGE_EXTS
        if "video" in types:
            allowed_exts |= config.VIDEO_EXTS
        recursive = bool(source["recursive"])

        seen: set[str] = set()
        added = queued = skipped_videos = failed_thumbs = 0
        processed = 0
        root_str = str(root)

        for dirpath, dirnames, filenames in os.walk(root_str, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not _is_excluded_dir(d, exclude))
            if not recursive:
                # only the top-level directory; os.walk's dirnames is cleared after first level
                pass
            for fname in sorted(filenames):
                low = fname.lower()
                if low in ("desktop.ini", "thumbs.db") or low.startswith("."):
                    continue
                ext = os.path.splitext(low)[1]
                rel = os.path.relpath(os.path.join(dirpath, fname), root_str)
                if ext in config.VIDEO_EXTS and ext not in allowed_exts:
                    if not exclude or not any(_pattern_matches(fname, rel, p) for p in exclude):
                        skipped_videos += 1
                    continue
                if ext not in allowed_exts:
                    continue
                if include and not any(_pattern_matches(fname, rel, p) for p in include):
                    continue
                if exclude and any(_pattern_matches(fname, rel, p) for p in exclude):
                    continue
                full = os.path.abspath(os.path.join(dirpath, fname))
                seen.add(full)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                existing = conn.execute(
                    "SELECT id, size_bytes, mtime_ns, status FROM assets WHERE path=?", (full,)
                ).fetchone()
                if existing is None:
                    now = db.now_iso()
                    cur = conn.execute(
                        """INSERT INTO assets(source_id, path, rel_path, filename, ext, media_type,
                                              size_bytes, mtime_ns, status, created_at, updated_at)
                           VALUES(?, ?, ?, ?, ?, 'image', ?, ?, 'pending', ?, ?)""",
                        (source_id, full, rel, fname, ext, st.st_size, st.st_mtime_ns, now, now),
                    )
                    asset_id = cur.lastrowid
                    added += 1
                else:
                    asset_id = existing["id"]
                    if existing["status"] == "missing":
                        conn.execute("UPDATE assets SET status='pending', updated_at=? WHERE id=?", (db.now_iso(), asset_id))
                        queued += 1
                    elif existing["size_bytes"] != st.st_size or existing["mtime_ns"] != st.st_mtime_ns:
                        conn.execute(
                            "UPDATE assets SET size_bytes=?, mtime_ns=?, status='pending', error=NULL, "
                            "updated_at=? WHERE id=?",
                            (st.st_size, st.st_mtime_ns, db.now_iso(), asset_id),
                        )
                        queued += 1
                    else:
                        # unchanged; still make sure a thumbnail exists (e.g. after a crash)
                        thumb = config.THUMBS_DIR / ("%d.jpg" % asset_id)
                        if not thumb.exists() and existing["status"] in ("pending", "failed"):
                            pass
                        else:
                            continue
                try:
                    meta = _make_thumbnail(full, asset_id)
                    conn.execute(
                        "UPDATE assets SET width=?, height=?, orientation=?, thumb_path=? WHERE id=?",
                        (meta["width"], meta["height"], meta["orientation"], meta["thumb_path"], asset_id),
                    )
                except Exception as exc:  # unreadable / unsupported image
                    failed_thumbs += 1
                    conn.execute(
                        "UPDATE assets SET status='failed', error=?, updated_at=? WHERE id=?",
                        ("无法读取图片，生成缩略图失败：%s" % str(exc)[:300], db.now_iso(), asset_id),
                    )
                processed += 1
                if processed % 100 == 0:
                    conn.commit()
            if not recursive:
                break

        # Files that disappeared from an enabled source become "missing", not deleted.
        missing = 0
        for existing in conn.execute(
            "SELECT id, path, status FROM assets WHERE source_id=?", (source_id,)
        ).fetchall():
            if existing["path"] not in seen and existing["status"] not in ("processing", "missing"):
                conn.execute(
                    "UPDATE assets SET status='missing', updated_at=? WHERE id=?",
                    (db.now_iso(), existing["id"]),
                )
                missing += 1
        conn.execute("UPDATE sources SET last_scan_at=? WHERE id=?", (db.now_iso(), source_id))
        parts = ["扫描「%s」：共 %d 个图片，新增 %d，排队 %d" % (source["name"], len(seen), added, queued)]
        if missing:
            parts.append("标记失效 %d" % missing)
        if skipped_videos:
            parts.append("跳过视频 %d" % skipped_videos)
        if failed_thumbs:
            parts.append("缩略图失败 %d" % failed_thumbs)
        parts.append("耗时 %.1fs" % (time.time() - started))
        db._insert_event(conn, "info", "，".join(parts))
        conn.commit()
        return {
            "source_id": source_id, "seen": len(seen), "added": added, "queued": queued,
            "missing": missing, "skipped_videos": skipped_videos, "failed_thumbs": failed_thumbs,
            "elapsed_s": round(time.time() - started, 1),
        }
    finally:
        conn.close()


def scan_sources(source_ids: list[int] | None = None) -> list[dict]:
    """Scan the given (or all enabled) sources sequentially."""
    results = []
    sources = db.list_sources()
    for s in sources:
        if not s["enabled"]:
            continue
        if source_ids is not None and s["id"] not in source_ids:
            continue
        try:
            results.append(scan_source(s["id"]))
        except Exception as exc:
            db.log_event("error", "扫描「%s」失败：%s" % (s["name"], str(exc)[:500]))
            results.append({"source_id": s["id"], "error": str(exc)})
    return results
