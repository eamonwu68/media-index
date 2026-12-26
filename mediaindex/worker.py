# -*- coding: utf-8 -*-
"""Single-worker background queue.

One image at a time is intentional: RTX 3050 8GB + 16GB RAM cannot hold two
VLM instances comfortably. Progress is written to SQLite after every image,
so stopping the app (or a reboot) resumes with the remaining pending rows.
"""
from __future__ import annotations

import os
import threading
import time

from . import analyzer, db

IDLE_SLEEP = 2.0

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _keep_awake(on: bool) -> None:
    """While a queue item is running, stop Windows from sleeping mid-batch."""
    if os.name != "nt":
        return
    try:
        import ctypes
        flags = (_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED) if on else _ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


class Worker:
    def __init__(self) -> None:
        self.paused = False
        self.manual_active = False
        self.busy = False
        self.current: dict | None = None
        self.loaded_model: str | None = None
        self.thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._started = False

    # ------------------------------------------------------------------ API
    def start_thread(self) -> None:
        if self._started:
            return
        self.thread = threading.Thread(target=self._loop, name="media-worker", daemon=True)
        self.thread.start()
        self._started = True

    def notify(self) -> None:
        self._wake.set()

    def start(self) -> dict:
        """User pressed 开始 / 继续: un-pause and process the queue until it is empty."""
        self.paused = False
        self.manual_active = True
        self.notify()
        return self.state()

    def pause(self) -> dict:
        self.paused = True
        self.manual_active = False
        return self.state()

    def state(self) -> dict:
        if self.paused:
            label = "已暂停"
        elif self.busy:
            label = "识别中"
        elif self.manual_active:
            label = "准备中"
        else:
            label = "空闲"
        return {
            "paused": self.paused,
            "busy": self.busy,
            "manual_active": self.manual_active,
            "current": self.current,
            "label": label,
            "thread_alive": bool(self.thread and self.thread.is_alive()),
        }

    # --------------------------------------------------------------- internals
    def _claim_next(self) -> dict | None:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT a.* FROM assets a JOIN sources s ON s.id = a.source_id
                   WHERE a.status='pending' AND a.media_type='image' AND s.enabled=1
                   ORDER BY a.id LIMIT 1"""
            ).fetchone()
            if not row:
                conn.rollback()
                return None
            conn.execute(
                "UPDATE assets SET status='processing', attempts=attempts+1, error=NULL, updated_at=? WHERE id=?",
                (db.now_iso(), row["id"]),
            )
            conn.commit()
            return dict(row)
        finally:
            conn.close()

    def _mark_failed(self, asset_id: int, message: str) -> None:
        conn = db.connect()
        try:
            conn.execute(
                "UPDATE assets SET status='failed', error=?, updated_at=? WHERE id=?",
                (message[:1500], db.now_iso(), asset_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _release_model(self, reason: str) -> None:
        """Free the GPU as soon as there is no queued work (or the user paused)."""
        model = self.loaded_model
        if not model:
            return
        self.loaded_model = None
        ok = analyzer.unload_model(model)
        if ok:
            db.log_event("info", "已释放视觉模型显存（%s）" % reason)
        else:
            db.log_event("error", "请求 Ollama 释放模型显存失败，最迟将在 keep_alive 到期后自动释放")

    def _loop(self) -> None:
        while True:
            try:
                if self.paused:
                    if not self.busy:
                        self._release_model("已暂停")
                    self._wake.wait(IDLE_SLEEP)
                    self._wake.clear()
                    continue
                settings = db.get_settings()
                auto = bool(settings.get("auto_process", True))
                if not auto and not self.manual_active:
                    if not self.busy:
                        self._release_model("自动分析已关闭")
                    self._wake.wait(IDLE_SLEEP)
                    self._wake.clear()
                    continue
                row = self._claim_next()
                if row is None:
                    if self.manual_active:
                        self.manual_active = False
                    self._release_model("队列已空")
                    self._wake.wait(IDLE_SLEEP)
                    self._wake.clear()
                    continue
                asset_id = row["id"]
                self.busy = True
                self.current = {
                    "id": asset_id,
                    "filename": row["filename"],
                    "started_at": db.now_iso(),
                }
                t0 = time.time()
                _keep_awake(True)
                try:
                    settings = db.get_settings()
                    self.loaded_model = settings.get("model") or "qwen3-vl:4b-instruct"
                    analysis, meta = analyzer.analyze_image(row["path"], settings)
                    analyzer.save_analysis(asset_id, analysis, meta, settings)
                    elapsed = time.time() - t0
                    self.current = None
                    caption = analysis.get("caption") or ""
                    db.log_event(
                        "success",
                        "识别完成：%s（%.1fs）%s" % (row["filename"], elapsed, (" — " + caption[:48]) if caption else ""),
                        asset_id,
                    )
                except Exception as exc:
                    elapsed = time.time() - t0
                    self._mark_failed(asset_id, "%s" % exc)
                    db.log_event(
                        "error",
                        "识别失败：%s（%.1fs）%s" % (row["filename"], elapsed, str(exc)[:240]),
                        asset_id,
                    )
                finally:
                    _keep_awake(False)
                    self.current = None
                    self.busy = False
            except Exception as exc:  # never let the worker thread die
                self.current = None
                self.busy = False
                try:
                    db.log_event("error", "后台队列异常：%s" % str(exc)[:400])
                except Exception:
                    pass
                time.sleep(1.0)


worker = Worker()
