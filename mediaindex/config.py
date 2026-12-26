# -*- coding: utf-8 -*-
"""MediaIndex configuration and constants.

Index data lives outside the source tree. The default location is
%LOCALAPPDATA%\\MediaIndex on Windows (XDG data dir elsewhere). An optional,
git-ignored ``config.local.json`` in the project root can override ``data_dir``
and ``first_source``; the MEDIAINDEX_DATA / MEDIAINDEX_FIRST_SOURCE environment
variables take precedence over it. Nothing in a source folder is ever modified.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_NAME = "MediaIndex"
APP_NAME_CN = "素材索引台"
APP_VERSION = "0.1.0"

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


def _load_local_overrides() -> dict:
    path = BASE_DIR / "config.local.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_LOCAL = _load_local_overrides()


def _default_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "MediaIndex"


def _expand(value) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(value))))


_data_override = os.environ.get("MEDIAINDEX_DATA") or _LOCAL.get("data_dir")
DATA_DIR = _expand(_data_override) if _data_override else _default_data_dir()
DB_PATH = DATA_DIR / "index.sqlite"
THUMBS_DIR = DATA_DIR / "thumbs"
LOGS_DIR = DATA_DIR / "logs"

HOST = "127.0.0.1"
PORT = int(os.environ.get("MEDIAINDEX_PORT", "8766"))
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")

MODEL_DEFAULT = "qwen3-vl:4b-instruct"
PROMPT_VERSION = "img-v2"


def _videos_dir() -> Path:
    """Resolve the user's Videos folder (it may have been moved off C:)."""
    if os.name == "nt":
        try:
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as reg:
                value, _ = winreg.QueryValueEx(reg, "My Video")
                if value:
                    return _expand(str(value))
        except Exception:
            pass
    return Path.home() / "Videos"


FIRST_SOURCE_NAME = "截图素材"
FIRST_SOURCE_PATH = str(
    _expand(os.environ.get("MEDIAINDEX_FIRST_SOURCE") or _LOCAL.get("first_source"))
    if (os.environ.get("MEDIAINDEX_FIRST_SOURCE") or _LOCAL.get("first_source"))
    else (_videos_dir() / "Captures")
)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
DEFAULT_INCLUDE = ["*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"]
DEFAULT_EXCLUDE: list[str] = []

CATEGORIES = [
    {"key": "subject", "label": "主体", "hint": "人物、角色、物件、生物、载具等"},
    {"key": "scene", "label": "场景", "hint": "地点、环境、背景空间"},
    {"key": "composition", "label": "构图与景别", "hint": "特写 / 中景 / 远景、视角、留白、布局"},
    {"key": "lighting_color", "label": "光线与色调", "hint": "明暗、光源、主色、对比度"},
    {"key": "style", "label": "风格与类型", "hint": "屏幕截图 / 软件界面 / 游戏画面 / 照片等，以及写实、二次元、3D 等"},
    {"key": "mood", "label": "情绪与氛围", "hint": "情绪、氛围、节奏感"},
    {"key": "usage", "label": "剪辑用途", "hint": "从固定用途词表里选，供 AI 选片"},
]
CATEGORY_KEYS = [c["key"] for c in CATEGORIES]
USAGE_OPTIONS = [
    "片头",
    "开场铺垫",
    "主体画面",
    "空镜",
    "转场",
    "封面",
    "背景",
    "氛围镜头",
    "参考素材",
]

DEFAULT_CUSTOM_INSTRUCTION = (
    "我主要做游戏视频剪辑。请重点标注适合片头、主体画面、空镜、转场、封面或氛围镜头的画面；"
    "软件 / 聊天 / 网页截图请如实标注为参考素材，不要当成实拍素材。"
)

DEFAULT_SETTINGS = {
    "model": MODEL_DEFAULT,
    "max_edge": 768,          # 送给模型前把图片长边缩到多少像素
    "num_ctx": 4096,          # Ollama 上下文长度；8GB 显存下 4096 较稳
    "max_tags": 5,            # 每个分类最多保留多少个标签
    "temperature": 0.2,
    "auto_process": True,     # 新素材入队后自动分析（适合挂机过夜）
    "auto_rescan_minutes": 10,  # 每隔多少分钟增量扫描一次；0 = 只在手动/启动时扫描
    "custom_instruction": DEFAULT_CUSTOM_INSTRUCTION,
    "prompt_version": PROMPT_VERSION,
}

ALLOWED_SETTINGS = set(DEFAULT_SETTINGS.keys())
