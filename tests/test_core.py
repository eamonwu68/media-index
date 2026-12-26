# -*- coding: utf-8 -*-
"""Offline unit tests for the public core: no GPU, Ollama server or network needed."""
from __future__ import annotations

import io
import json

from PIL import Image

from mediaindex import analyzer, config, db, scanner


def _raw_analysis():
    return {
        "caption": "蓝色几何图形示例截图",
        "summary": "深色背景上的蓝色三角形与圆形，居中构图。",
        "tags": {
            "subject": ["##蓝色", "蓝色", "几何图形", "图形", "抽象", "无"],
            "scene": ["测试场景"],
            "composition": ["居中构图", "极简"],
            "lighting_color": ["冷色调"],
            "style": ["屏幕截图", "UI"],
            "mood": ["安静"],
            "usage": ["封面", "不存在的用途", "片头", "封面"],
        },
        "ocr_text": "HELLO 2026",
        "quality": {"score": 99, "issues": ["模糊", "模糊", "无"]},
    }


def test_extract_json_handles_fenced_blocks():
    fenced = "```json\n" + json.dumps({"a": 1, "中文": "值"}, ensure_ascii=False) + "\n```"
    assert analyzer._extract_json(fenced) == {"a": 1, "中文": "值"}
    assert analyzer._extract_json('前缀 {"ok": true} 后缀') == {"ok": True}


def test_normalise_analysis_cleans_tags_and_whitelists_usage():
    out = analyzer.normalise_analysis(_raw_analysis(), {"max_tags": 3})
    assert out["caption"] == "蓝色几何图形示例截图"
    # '##蓝色' -> '蓝色' duplicate removed, placeholder '无' filtered, max 3 tags kept
    assert out["tags"]["subject"] == ["蓝色", "几何图形", "图形"]
    # unknown usage is removed, duplicates removed, whitelist preserved
    assert out["tags"]["usage"] == ["封面", "片头"]
    assert out["quality"]["score"] == 5
    assert out["quality"]["issues"] == ["模糊"]
    assert out["ocr_text"] == "HELLO 2026"


def test_build_prompt_includes_options_and_custom_instruction():
    prompt = analyzer.build_prompt({"max_tags": 4, "custom_instruction": "重点找适合封面的图"})
    assert "重点找适合封面的图" in prompt
    assert "参考素材" in prompt and "封面" in prompt
    assert "1-4" in prompt


def test_prepare_image_resizes_and_flattens_alpha(tmp_path):
    src = tmp_path / "alpha.png"
    Image.new("RGBA", (300, 180), (10, 20, 30, 128)).save(src)
    data, size = analyzer.prepare_image(str(src), 120)
    assert max(size) == 120
    out = Image.open(io.BytesIO(data))
    assert out.format == "JPEG"
    assert out.mode == "RGB"
    assert max(out.size) == 120


def test_scanner_glob_and_orientation_helpers():
    assert scanner._pattern_matches("Shot.PNG", "Shot.PNG", "*.png")
    assert scanner._pattern_matches("cover.jpg", r"sub\cover.jpg", r"sub\*.jpg")
    assert not scanner._pattern_matches("notes.txt", "notes.txt", "*.png")
    assert scanner._is_excluded_dir("temp", [r"*\temp\*"])
    assert not scanner._is_excluded_dir("captures", [r"*\temp\*"])
    assert scanner._orientation(1600, 900) == "横屏"
    assert scanner._orientation(900, 1600) == "竖屏"
    assert scanner._orientation(100, 100) == "方形"


def test_public_static_assets_exist():
    index = (config.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="view-overview"' in index and 'id="view-library"' in index
    assert (config.STATIC_DIR / "app.js").is_file()
    assert (config.STATIC_DIR / "style.css").is_file()


def test_scan_analyze_search_round_trip(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    source_dir = tmp_path / "shots"
    source_dir.mkdir()
    (source_dir / "nested").mkdir()
    Image.new("RGB", (320, 200), (20, 80, 140)).save(source_dir / "blue.png")
    Image.new("RGB", (200, 320), (230, 180, 40)).save(source_dir / "nested" / "yellow.png")
    (source_dir / "notes.txt").write_text("not an image", encoding="utf-8")

    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_PATH", data_dir / "index.sqlite")
    monkeypatch.setattr(config, "THUMBS_DIR", data_dir / "thumbs")
    monkeypatch.setattr(config, "LOGS_DIR", data_dir / "logs")
    monkeypatch.setattr(config, "FIRST_SOURCE_PATH", str(tmp_path / "does-not-exist"))
    db._initialised = False
    try:
        db.init_storage()
        source = db.create_source({
            "name": "测试来源", "path": str(source_dir), "types": ["image"],
            "include": list(config.DEFAULT_INCLUDE), "exclude": [], "recursive": True, "enabled": True,
        })
        sid = source["id"]

        first = scanner.scan_source(sid)
        assert first["seen"] == 2 and first["added"] == 2 and first["queued"] == 0
        assert db.get_stats()["pending"] == 2 and db.get_stats()["total"] == 2
        pending = db.list_assets(status="pending", limit=10)["items"]
        asset = next(a for a in pending if a["filename"] == "blue.png")
        assert asset["width"] == 320 and asset["orientation"] == "横屏"
        thumb = config.THUMBS_DIR / ("%d.jpg" % asset["id"])
        assert thumb.is_file()

        # Rescanning unchanged files is idempotent.
        second = scanner.scan_source(sid)
        assert second["added"] == 0 and second["queued"] == 0 and second["seen"] == 2

        analysis = analyzer.normalise_analysis(_raw_analysis(), {"max_tags": 5})
        analyzer.save_analysis(asset["id"], analysis, {"elapsed_ms": 123, "model": "test-model"}, db.get_settings())
        saved = db.get_asset(asset["id"])
        assert saved["status"] == "done" and saved["model"] == "test-model"
        shots = db.get_shots(asset["id"])
        assert len(shots) == 1
        assert shots[0]["start_ms"] == 0 and shots[0]["end_ms"] == 0
        assert shots[0]["caption"] == analysis["caption"]

        # Search hits caption/summary/tags/OCR; usage/tag filters are exact.
        assert db.list_assets(q="蓝色几何图形")["total"] == 1
        assert db.list_assets(q="HELLO 2026")["total"] == 1
        assert db.list_assets(q="蓝色几何图形", usage="封面", tag="冷色调")["total"] == 1
        assert db.list_assets(usage="不存在的用途")["total"] == 0
        assert db.list_assets(q="完全不存在的词")["total"] == 0
        assert db.list_assets(status="all", limit=10)["total"] == 2

        # Removing a source from disk marks its index record missing (never auto-deleted).
        (source_dir / "blue.png").unlink()
        third = scanner.scan_source(sid)
        assert third["missing"] == 1
        statuses = {a["filename"]: a["status"] for a in db.list_assets(status="all", limit=10)["items"]}
        assert statuses["blue.png"] == "missing"
        assert statuses["yellow.png"] == "pending"

        # Deleting a source cascades its assets/shots but leaves the source folder alone.
        assert db.delete_source(sid) is True
        assert db.get_stats()["total"] == 0
        assert (source_dir / "nested" / "yellow.png").is_file()
    finally:
        db._initialised = False
