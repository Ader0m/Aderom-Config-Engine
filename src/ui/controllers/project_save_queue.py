# -*- coding: utf-8 -*-
"""Единое состояние очереди сохранения проекта в UI-платформе.

Класс хранит только платформенное состояние очереди: активные/отложенные
текстовые записи и ожидающие result-callback'и asset-сохранений. Сами
черновики и запись на диск принадлежат ``ProjectService``/``DraftStore``;
модули не создают собственных очередей и обращаются только к SDK.
"""

from __future__ import annotations


class ProjectSaveQueue:
    """Платформенная очередь фоновых сохранений проекта."""

    def __init__(self):
        self.jobs = {}
        self.pending = {}
        self.waiters = []
        # Состояние общего прохода сохранения (request_project_save).
        self.activation_active = False
        self.autosave_running = False
        self.autosave_pending = False
        self.autosave_project = None
        self.autosave_pending_project = None
        self.save_reason = ""
        self.save_pending_reason = ""

    # -------------------------------------------------- текстовые записи
    def has_jobs(self) -> bool:
        return bool(self.jobs)

    def has_pending(self) -> bool:
        return bool(self.pending)

    def has_key(self, key) -> bool:
        return key in self.jobs or key in self.pending

    def get_job(self, key):
        return self.jobs.get(key)

    def set_job(self, key, job):
        self.jobs[key] = job

    def pop_job(self, key, expected=None):
        if expected is not None and self.jobs.get(key) is not expected:
            return None
        return self.jobs.pop(key, None)

    def jobs_items(self):
        return list(self.jobs.items())

    def job_values(self):
        return list(self.jobs.values())

    def clear_jobs(self):
        self.jobs.clear()

    def set_pending(self, key, request):
        self.pending[key] = request

    def get_pending(self, key):
        return self.pending.get(key)

    def pop_pending(self, key, expected=None):
        if expected is not None and self.pending.get(key) is not expected:
            return None
        return self.pending.pop(key, None)

    def pending_items(self):
        return list(self.pending.items())

    def clear_pending(self):
        self.pending.clear()

    # -------------------------------------------------- ожидание результата
    def add_waiter(self, waiter) -> None:
        self.waiters.append(waiter)

    def waiters_for(self, project):
        return [
            waiter
            for waiter in self.waiters
            if waiter.get("project") is project
        ]

    def remove_waiter(self, waiter) -> None:
        try:
            self.waiters.remove(waiter)
        except ValueError:
            pass

    def clear_waiters(self, project=None):
        if project is None:
            removed = list(self.waiters)
            self.waiters.clear()
            return removed
        removed = []
        kept = []
        for waiter in self.waiters:
            if waiter.get("project") is project:
                removed.append(waiter)
            else:
                kept.append(waiter)
        self.waiters = kept
        return removed
