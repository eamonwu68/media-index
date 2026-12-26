# -*- coding: utf-8 -*-
"""Local visual analysis through Ollama (Qwen3-VL by default)."""
from __future__ import annotations

import base64
import io
import json
import re
import time

import requests
from PIL import Image, ImageOps

from . import config, db

# The schema is sent to Ollama's `format` field, which constrains decoding.
SCHEMA_TEMPLATE = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "summary": {"type": "string"},
        "tags": {
            "type": "object",
            "properties": {
                "subject": {"type": "array", "items": {"type": "string"}},
                "scene": {"type": "array", "items": {"type": "string"}},
                "composition": {"type": "array", "items": {"type": "string"}},
                "lighting_color": {"type": "array", "items": {"type": "string"}},
                "style": {"type": "array", "items": {"type": "string"}},
                "mood": {"type": "array", "items": {"type": "string"}},
                "usage": {"type": "array", "items": {"type": "string"}},
            },
            "required": [c["key"] for c in config.CATEGORIES],
        },
        "ocr_text": {"type": "string"},
        "quality": {
            "type": "object",
            "properties": {
                "score": {"type": "integer"},
                "issues": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["score", "issues"],
        },
    },
    "required": ["caption", "summary", "tags", "ocr_text", "quality"],
}

SYSTEM_PROMPT = "你是严谨的本地视觉素材标注助手。只输出符合给定 JSON schema 的内容，不输出 Markdown。"


class AnalysisError(RuntimeError):
    pass


def build_prompt(settings: dict) -> str:
    max_tags = int(settings.get("max_tags", 5))
    usage = "、".join(config.USAGE_OPTIONS)
    custom = (settings.get("custom_instruction") or "").strip()
    lines = [
        "任务：为本地素材索引标注这张图片，输出用于 AI 理解、检索和选片的简体中文元数据。",
        "只描述画面中能确认的内容，不要猜测看不见的人物身份、游戏名或出处。",
        "",
        "字段要求：",
        "1. caption：15-30 字的一句话概述，直接说明这是什么画面。",
        "2. summary：30-70 字，说明主体、场景、构图、画面类型或可见的关键信息。",
        "3. tags：7 类短标签数组，每类尽量填 1-%d 个（确实没有合适词才留空），标签 2-8 字、不重复、不加 #：" % max_tags,
        "   subject：画面主体，如 人物、角色、聊天界面、AI 助手、图表、手柄、枪械；",
        "   scene：环境或语境，如 软件界面、游戏画面、桌面、室内、夜景、网页；",
        "   composition：构图 / 景别 / 布局，如 全屏、三栏布局、居中、特写、远景、留白；",
        "   lighting_color：光线、色调、主色，如 深色主题、冷色调、高对比、暖光、黑白；",
        "   style：风格与媒体类型，如 屏幕截图、软件界面、UI、游戏画面、照片、二次元、3D；",
        "   mood：氛围与情绪，如 科技感、专业、轻松、紧张、安静；",
        "   usage：剪辑用途，必须从这些词中选 1-3 个：[%s]。软件截图通常选 参考素材，若适合封面 / 背景 / 转场可加选。" % usage,
        "4. ocr_text：摘录画面中清晰可见的关键文字，保留原词，用空格或换行分隔，最多 120 字；没有就留空，不要猜。",
        "5. quality：score 为 1-5 的清晰度 / 可用性评分；issues 列出 模糊、过曝、欠曝、水印、文字太小、被裁切 等问题，没有就空数组。",
        "标签要具体、有区分度，避免“图片”“内容”等空泛词；不要输出 JSON 以外的任何文字。",
    ]
    if custom:
        lines += ["", "补充偏好：" + custom]
    return "\n".join(lines)


def prepare_image(path: str, max_edge: int) -> tuple[bytes, tuple[int, int]]:
    """Return JPEG bytes resized for the model. The original file is only read."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        rgb = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
            rgba = im.convert("RGBA")
            rgb.paste(rgba, mask=rgba.split()[-1])
        else:
            rgb = im.convert("RGB")
        if max(im.size) > max_edge:
            rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        size = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=85)
        return buf.getvalue(), size


def _post_chat(payload: dict, timeout_s: int = 1200) -> dict:
    session = requests.Session()
    session.trust_env = False  # never send localhost Ollama calls through a VPN/HTTP proxy
    try:
        resp = session.post(config.OLLAMA_URL + "/api/chat", json=payload, timeout=(10, timeout_s))
    except requests.RequestException as exc:
        raise AnalysisError("无法连接本地 Ollama：%s" % exc) from exc
    if resp.status_code != 200:
        raise AnalysisError("Ollama 返回 HTTP %d：%s" % (resp.status_code, resp.text[:500]))
    try:
        data = resp.json()
    except Exception as exc:
        raise AnalysisError("Ollama 响应不是 JSON：%s" % resp.text[:300]) from exc
    if "error" in data:
        raise AnalysisError("Ollama 错误：%s" % str(data["error"])[:500])
    return data


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            pass
    raise AnalysisError("模型输出不是可解析的 JSON：%s" % text[:300])


def _clean_tags(values, max_n: int) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    seen = set()
    for v in values:
        if not isinstance(v, (str, int, float)):
            continue
        s = str(v).strip().lstrip("#＃").strip()
        s = re.sub(r"\s+", " ", s)
        if not s or s.casefold() in {"无", "暂无", "不适用", "未知", "无特别", "none", "n/a", "na", "null", "-", "—"}:
            continue
        if len(s) > 24:
            s = s[:24]
        key = s.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(s)
        if len(result) >= max_n:
            break
    return result


def normalise_analysis(raw: dict, settings: dict) -> dict:
    if not isinstance(raw, dict):
        raise AnalysisError("模型输出顶层不是 JSON 对象")
    max_tags = max(1, min(int(settings.get("max_tags", 5)), 8))
    caption = str(raw.get("caption") or "").strip()
    summary = str(raw.get("summary") or "").strip()
    ocr_text = str(raw.get("ocr_text") or "").strip()[:2000]
    raw_tags = raw.get("tags") if isinstance(raw.get("tags"), dict) else {}
    tags: dict[str, list[str]] = {}
    for cat in config.CATEGORY_KEYS:
        tags[cat] = _clean_tags(raw_tags.get(cat), max_tags)
    # Hard whitelist for the fixed usage vocabulary.
    tags["usage"] = [t for t in tags["usage"] if t in config.USAGE_OPTIONS]
    quality_raw = raw.get("quality") if isinstance(raw.get("quality"), dict) else {}
    try:
        score = int(quality_raw.get("score", 3))
    except Exception:
        score = 3
    score = max(1, min(5, score))
    issues = _clean_tags(quality_raw.get("issues", []), 6)
    if not caption and not summary:
        raise AnalysisError("模型返回的描述为空")
    return {
        "caption": caption,
        "summary": summary,
        "ocr_text": ocr_text,
        "tags": tags,
        "quality": {"score": score, "issues": issues},
    }


def analyze_image(path: str, settings: dict) -> tuple[dict, dict]:
    """Call the local model for one image. Returns (normalised_analysis, meta)."""
    try:
        image_bytes, prepared_size = prepare_image(path, int(settings.get("max_edge", 768)))
    except Exception as exc:
        raise AnalysisError("读取图片失败：%s" % exc) from exc
    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": settings.get("model") or config.MODEL_DEFAULT,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_prompt(settings), "images": [b64]},
        ],
        "stream": False,
        "think": False,
        "format": SCHEMA_TEMPLATE,
        "options": {
            "temperature": float(settings.get("temperature", 0.2)),
            "num_ctx": int(settings.get("num_ctx", 4096)),
            "num_predict": 650,
        },
        # Keep the model warm between images of a running batch. The worker explicitly
        # unloads it as soon as the queue is empty/paused, so this is only a safety cap
        # in case the app process dies mid-batch.
        "keep_alive": "10m",
    }
    t0 = time.time()
    data = _post_chat(payload)
    elapsed = time.time() - t0
    content = (data.get("message") or {}).get("content") or ""
    raw = _extract_json(content)
    analysis = normalise_analysis(raw, settings)
    meta = {
        "elapsed_s": round(elapsed, 2),
        "elapsed_ms": int(elapsed * 1000),
        "total_duration_s": round(data.get("total_duration", 0) / 1e9, 3),
        "load_duration_s": round(data.get("load_duration", 0) / 1e9, 3),
        "eval_count": data.get("eval_count"),
        "prepared_size": list(prepared_size),
        "model": payload["model"],
    }
    return analysis, meta


def save_analysis(asset_id: int, analysis: dict, meta: dict, settings: dict) -> None:
    """Persist one image's analysis: assets row + its single shot row + tags."""
    now = db.now_iso()
    model = meta.get("model") or settings.get("model") or config.MODEL_DEFAULT
    prompt_version = str(settings.get("prompt_version") or config.PROMPT_VERSION)
    payload = json.dumps(analysis, ensure_ascii=False)
    tags = analysis.get("tags", {})
    flat: list[str] = []
    for cat in config.CATEGORY_KEYS:
        flat.extend(tags.get(cat, []))
    tags_text = " ".join(flat)
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        asset = conn.execute("SELECT id, thumb_path FROM assets WHERE id=?", (asset_id,)).fetchone()
        if not asset:
            conn.rollback()
            return
        conn.execute("DELETE FROM shots WHERE asset_id=?", (asset_id,))
        cur = conn.execute(
            """INSERT INTO shots(asset_id, idx, start_ms, end_ms, keyframe_ms, thumb_path,
                                 caption, summary, ocr_text, analysis_json, tags_text,
                                 model, prompt_version, created_at)
               VALUES(?, 0, 0, 0, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                asset_id, asset["thumb_path"], analysis.get("caption"), analysis.get("summary"),
                analysis.get("ocr_text"), payload, tags_text, model, prompt_version, now,
            ),
        )
        shot_id = cur.lastrowid
        for cat in config.CATEGORY_KEYS:
            for name in tags.get(cat, []):
                norm = name.casefold()
                conn.execute(
                    "INSERT OR IGNORE INTO tags(name, category, normalized) VALUES(?,?,?)",
                    (name, cat, norm),
                )
                tag_row = conn.execute(
                    "SELECT id FROM tags WHERE name=? AND category=?", (name, cat)
                ).fetchone()
                if tag_row:
                    conn.execute(
                        "INSERT OR IGNORE INTO shot_tags(shot_id, tag_id) VALUES(?,?)",
                        (shot_id, tag_row["id"]),
                    )
        conn.execute(
            """UPDATE assets SET status='done', error=NULL, caption=?, summary=?, ocr_text=?,
                   analysis_json=?, model=?, prompt_version=?, analyzed_at=?, elapsed_ms=?, updated_at=?
               WHERE id=?""",
            (
                analysis.get("caption"), analysis.get("summary"), analysis.get("ocr_text"),
                payload, model, prompt_version, now, int(meta.get("elapsed_ms") or 0), now, asset_id,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def check_ollama(timeout: float = 2.0) -> dict:
    """Small cached health check for the dashboard."""
    s = requests.Session()
    s.trust_env = False
    out = {"ok": False, "url": config.OLLAMA_URL, "version": None, "models": [], "error": None}
    try:
        r = s.get(config.OLLAMA_URL + "/api/tags", timeout=timeout)
        r.raise_for_status()
        data = r.json()
        out["ok"] = True
        out["models"] = [
            {"name": m.get("name"), "size": m.get("size"), "family": (m.get("details") or {}).get("family")}
            for m in sorted(data.get("models", []), key=lambda x: x.get("name", ""))
        ]
        try:
            out["version"] = s.get(config.OLLAMA_URL + "/api/version", timeout=timeout).json().get("version")
        except Exception:
            pass
    except Exception as exc:
        out["error"] = str(exc)[:300]
    return out


def unload_model(model: str, timeout: float = 15.0) -> bool:
    """Ask Ollama to release a model's VRAM immediately (keep_alive=0)."""
    if not model:
        return False
    session = requests.Session()
    session.trust_env = False
    try:
        r = session.post(
            config.OLLAMA_URL + "/api/generate",
            json={"model": model, "keep_alive": 0, "prompt": "", "stream": False},
            timeout=(3, timeout),
        )
        return r.status_code == 200
    except Exception:
        return False
