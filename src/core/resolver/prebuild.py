# -*- coding: utf-8 -*-
"""Фоновая предсборка резолвера.

Запускается после построения дерева и складывает в общий ResolvedCache
(память + диск):

- LTX-корни (файлы, которые дают итоговые конфиги); include-файлы
  отдельно не резолвятся, их содержимое уже входит в итоговый текст корня;
- все XML-файлы леса (include-сборка + DXML), иначе поиск по XML
  в графе связей каждый раз читает и разбирает их заново.

Для многоядерной сборки используется пул процессов: Resolver4 и
XmlResolver — Python-код, поэтому потоки не дают ускорения из-за GIL.
По умолчанию берётся ~75% логических процессоров, но всегда оставляется
хотя бы один для UI/ОС.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import threading
import time
from pathlib import Path

from core.tools.parallel import create_process_pool, default_workers
from core.tools.paths import path_key

logger = logging.getLogger(__name__)

_WORKER_STATE = {}


def resolved_ltx_roots(forest):
    """LTX-корни леса без XML и без дублей.

    Только корни дают итоговые конфиги. Include-файлы отдельно не
    резолвятся: их содержимое уже входит в текст корня.
    """
    seen = set()
    out = []

    for path in (getattr(forest, "roots", ()) or ()):
        path = Path(path)
        if path.suffix.lower() != ".ltx":
            continue
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(path)

    return out


def _default_workers():
    return default_workers("ACE_PREBUILD_WORKERS")


def _init_worker(resolver_script, source_map, abs_map):
    """Инициализация процесса-воркера (один раз на процесс)."""
    from core.resolver.ltx import LtxResolverAdapter

    _WORKER_STATE["adapter"] = LtxResolverAdapter(
        resolver_script,
    )
    _WORKER_STATE["source_map"] = source_map
    _WORKER_STATE["abs_map"] = abs_map


def _worker_resolve(job):
    """Резолв одного LTX-корня в дочернем процессе."""
    root_path, key, overlay = job
    try:
        value = _WORKER_STATE["adapter"].assemble_resolved(
            str(root_path),
            _WORKER_STATE["source_map"],
            _WORKER_STATE["abs_map"],
            overlay=overlay,
        )
        return root_path, key, value, None
    except Exception as exc:
        return root_path, key, None, str(exc)


def _xml_overlay(overlay):
    """Оставить в overlay только XML-черновики проекта."""
    from core.xml.overlay import xml_overlay_scope

    return xml_overlay_scope(overlay)


def _init_xml_worker(config_dir, overlay=None):
    """Инициализация XML-резолвера в процессе-воркере."""
    from core.xml.resolver import XmlResolver

    _WORKER_STATE["xml"] = XmlResolver(config_dir=config_dir)
    _WORKER_STATE["xml_overlay"] = overlay


def _worker_resolve_xml(job):
    """Резолв одного XML-файла в дочернем процессе."""
    path, key, snapshot_id = job
    try:
        value = _WORKER_STATE["xml"].resolve_output(
            path,
            overlay=_WORKER_STATE.get("xml_overlay"),
            snapshot_id=snapshot_id,
        )
        return path, key, value, None
    except Exception as exc:
        return path, key, None, str(exc)


class PrebuildService:
    """Фоновая предсборка LTX-корней и XML-файлов.

    Запросы не прерывают уже идущую сборку: новый ``start`` складывается
    в очередь, а последний запрос заменяет предыдущий отложенный. Так
    правка проекта не убивает пул процессов и не теряет уже собранные
    результаты; новая ревизия overlay собирается следующим проходом.
    """

    def __init__(
        self,
        resolver,
        xml_resolver=None,
        workers=None,
        budget=None,
    ):
        self._resolver = resolver
        self._xml_resolver = xml_resolver
        self._workers = workers
        self._budget = budget
        self._lock = threading.RLock()
        self._thread = None
        self._pool = None
        # Событие текущего прохода. Новый запрос получает своё событие,
        # чтобы запоздавшие результаты старого прохода не трогали
        # прогресс нового.
        self._stop = threading.Event()

        # Последний отложенный запрос:
        # (forest, config_dir, overlay, roots, generation).
        self._pending = None
        self._generation = 0
        self._done_generation = 0

        self._state = "idle"      # idle | running | done
        self._done = 0
        self._total = 0
        self._error = None

    # -------------------------------------------------- управление
    def start(self, forest, config_dir, overlay=None, roots=None):
        """Поставить предсборку в очередь.

        ``roots`` — необязательный набор корней. Для точечной инвалидации
        после проекта пересобираются только они; XML-файлы при этом не
        трогаются, потому что overlay проекта в XML-резолв не входит.

        Если сборка уже идёт, она не прерывается: запрос запоминается и
        выполняется сразу после текущего прохода. Более новый запрос
        заменяет предыдущий отложенный.
        """
        if roots is not None:
            roots = frozenset(Path(path) for path in roots)

        with self._lock:
            self._generation += 1
            generation = self._generation
            self._pending = (
                forest,
                config_dir,
                overlay,
                roots,
                generation,
            )
            self._state = "running"
            if self._thread is None or not self._thread.is_alive():
                stop_event = threading.Event()
                self._stop = stop_event
                thread = threading.Thread(
                    target=self._run,
                    args=(stop_event,),
                    name="ltx-prebuild",
                    daemon=True,
                )
                self._thread = thread
                # Стартуем под локом: иначе wait() может увидеть поток,
                # который ещё не запущен, и упасть на join().
                thread.start()

        logger.info(
            "Фоновая сборка поставлена в очередь: ревизия %d, roots=%s%s",
            generation,
            "all" if roots is None else len(roots),
            " (только затронутые корни)" if roots is not None else "",
        )

    def stop(self):
        """Остановить текущую сборку и отменить отложенную."""
        with self._lock:
            self._pending = None
            stop_event = self._stop
            pool = self._pool

        if stop_event is not None:
            stop_event.set()
        if pool is not None:
            try:
                pool.terminate()
            except Exception:
                pass

    def wait(self, log=None, timeout=None):
        """Дождаться окончания фоновой сборки (для графа связей).

        Ждёт не только текущий проход, но и отложенный запрос: иначе
        вызывающий код решил бы, что кэш уже соответствует последней
        ревизии overlay.

        ``timeout`` — защита от вечного ожидания: зависший один корень не
        должен блокировать граф связей навсегда.
        """
        started_at = time.monotonic()
        if log:
            snapshot = self.status()
            log(
                "Ожидание фоновой сборки… (state=%s, done=%s/%s, "
                "pending=%s, generation=%s)"
                % (
                    snapshot.get("state"),
                    snapshot.get("done"),
                    snapshot.get("total"),
                    "да" if snapshot.get("pending") else "нет",
                    snapshot.get("generation"),
                )
            )

        deadline = (
            time.monotonic() + float(timeout)
            if timeout is not None
            else None
        )
        while True:
            with self._lock:
                thread = self._thread
                pending = self._pending is not None

            if not pending and (thread is None or not thread.is_alive()):
                break

            if deadline is not None and time.monotonic() >= deadline:
                if log:
                    log(
                        "Фоновая сборка не завершилась за %.0f с "
                        "(ожидание %.2f с); граф продолжит работу "
                        "по кэшу/по требованию"
                        % (
                            float(timeout),
                            time.monotonic() - started_at,
                        )
                    )
                return

            if thread is not None:
                thread.join(timeout=0.2)
            else:
                # Между «нет потока» и «есть запрос» окна быть не должно,
                # но не крутимся вхолостую, если оно всё же возникнет.
                time.sleep(0.05)

        if log:
            final = self.status()
            log(
                "Фоновая сборка завершена за %.2f с "
                "(state=%s, done=%s/%s)"
                % (
                    time.monotonic() - started_at,
                    final.get("state"),
                    final.get("done"),
                    final.get("total"),
                )
            )

    def status(self):
        with self._lock:
            return {
                "state": self._state,
                "done": self._done,
                "total": self._total,
                "error": self._error,
                "pending": self._pending is not None,
                "generation": self._generation,
                "done_generation": self._done_generation,
            }

    def _prepare_targets(self, forest, roots):
        """Список LTX-корней и XML-файлов для одного прохода."""
        ltx_targets = resolved_ltx_roots(forest)
        if roots is not None:
            wanted = {str(Path(path)).lower() for path in roots}
            ltx_targets = [
                path for path in ltx_targets
                if str(path).lower() in wanted
            ]

        xml_targets = []
        if roots is None and self._xml_resolver is not None:
            if hasattr(self._xml_resolver, "refresh"):
                self._xml_resolver.refresh()
            seen = set()
            for path in (getattr(forest, "xml_files", ()) or ()):
                path = Path(path)
                key = str(path).lower()
                if key in seen:
                    continue
                seen.add(key)
                # Виртуальный XML проекта может ещё не существовать на
                # диске; его разрешение не нужно для каталога ресурсов.
                if not path.is_file():
                    continue
                xml_targets.append(path)

        def _size(path):
            try:
                return path.stat().st_size
            except OSError:
                return 0

        # Сначала system.ltx и корни: именно их чаще всего открывают.
        # Внутри группы — мелкие файлы: они быстрее дают прогресс.
        system_root = getattr(forest, "system_root", None)
        system_key = path_key(system_root) if system_root else ""
        root_keys = {
            path_key(path)
            for path in (getattr(forest, "roots", ()) or ())
        }

        def _priority(path):
            key = path_key(path)
            rank = 0 if key == system_key else 1 if key in root_keys else 2
            return (rank, _size(path))

        ltx_targets.sort(key=_priority)
        xml_targets.sort(key=_size)
        return ltx_targets, xml_targets

    # -------------------------------------------------- рабочий поток
    def _run(self, stop_event):
        """Обработать текущий запрос и все отложенные после него."""
        generation = None
        try:
            while True:
                with self._lock:
                    request = self._pending
                    self._pending = None
                    if request is None:
                        # Решение «работы больше нет» и снятие ссылки на
                        # поток выполняются под одним локом. Иначе start()
                        # между проверкой очереди и выходом потерял бы
                        # запрос: увидел живой поток и не создал новый.
                        if self._thread is threading.current_thread():
                            self._thread = None
                        if self._stop is stop_event:
                            self._state = (
                                "idle" if stop_event.is_set() else "done"
                            )
                        return

                    (
                        forest,
                        config_dir,
                        overlay,
                        roots,
                        generation,
                    ) = request

                    if self._stop is not stop_event:
                        stop_event = threading.Event()
                        self._stop = stop_event

                    self._state = "running"
                    self._done = 0
                    self._total = 0
                    self._error = None

                try:
                    ltx_targets, xml_targets = self._prepare_targets(
                        forest,
                        roots,
                    )
                    with self._lock:
                        if self._stop is stop_event:
                            self._total = (
                                len(ltx_targets) + len(xml_targets)
                            )

                    logger.info(
                        "Фоновая сборка запущена: LTX %d, XML %d, "
                        "процессов: %d, roots=%s%s",
                        len(ltx_targets),
                        len(xml_targets),
                        self._workers or _default_workers(),
                        "all" if roots is None else len(roots),
                        " (только затронутые корни)"
                        if roots is not None else "",
                    )

                    if not stop_event.is_set():
                        self._run_ltx(
                            forest,
                            config_dir,
                            ltx_targets,
                            stop_event,
                            overlay=overlay,
                        )
                    if not stop_event.is_set():
                        self._run_xml(
                            config_dir,
                            xml_targets,
                            stop_event,
                            overlay=overlay,
                            snapshot_id=str(
                                getattr(forest, "cache_id", "") or ""
                            ),
                        )
                except Exception as exc:
                    with self._lock:
                        if self._stop is stop_event:
                            self._error = str(exc)
                    logger.exception("Фоновая сборка прервана")
                finally:
                    with self._lock:
                        self._pool = None
                        if self._stop is stop_event:
                            if not stop_event.is_set():
                                self._done_generation = generation
                            done = self._done
                            total = self._total
                        else:
                            done = total = None

                    if done is not None:
                        logger.info(
                            "Фоновая сборка: ревизия %s завершена (%d/%d)",
                            generation,
                            done,
                            total,
                        )
        except BaseException:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                if self._stop is stop_event:
                    self._state = "idle"
            raise

    def _overlay_for_root(self, forest, path, overlay):
        """Overlay для ключа/значения одного корня.

        У настоящего ResolverService есть фильтрация по поддереву. У
        тестовых/альтернативных реализаций её может не быть — тогда
        используем overlay как есть.
        """
        fn = getattr(self._resolver, "overlay_for_root", None)
        if callable(fn):
            return fn(forest, path, overlay)
        return overlay

    def _run_ltx(self, forest, config_dir, targets, stop_event,
                 overlay=None):
        # Подпись Resolver4.py входит в ключ кэша, поэтому адаптер
        # должен быть найден до расчёта ключей.
        adapter = self._resolver.ensure_adapter(forest, config_dir)

        missing = []
        cached = 0
        for path in targets:
            if stop_event.is_set():
                break
            # Ключ и значение обязаны считаться по одному и тому же
            # overlay. Для каждого корня отбрасываем resolved-правки,
            # которые к его поддереву не относятся.
            root_overlay = self._overlay_for_root(
                forest,
                path,
                overlay,
            )
            key = self._resolver.resolved_key(
                path,
                forest,
                config_dir,
                overlay=root_overlay,
            )
            if self._resolver.has_resolved_key(key):
                cached += 1
                self._advance(stop_event)
            else:
                missing.append((path, key, root_overlay))

        logger.info(
            "Предсборка LTX: кэш %d, вычислить %d из %d",
            cached,
            len(missing),
            len(targets),
        )
        if not missing or stop_event.is_set():
            return

        workers = self._workers or _default_workers()

        def load(job):
            path, key, root_overlay = job
            return self._resolver.assemble_resolved(
                path,
                forest,
                config_dir,
                log=None,
                key=key,
                overlay=root_overlay,
            )

        if workers > 1 and adapter is not None:
            source_map, abs_map = self._resolver.source_maps(forest)

            self._run_parallel(
                missing,
                stop_event,
                workers,
                initializer=_init_worker,
                initargs=(
                    str(adapter.resolver_script),
                    source_map,
                    abs_map,
                ),
                worker=_worker_resolve,
                store=lambda path, key, value: self._resolver.store_resolved(
                    path,
                    forest,
                    config_dir,
                    value,
                    key=key,
                    overlay=None,
                ),
                label="Предсборка",
                fallback=lambda: self._run_sequential(
                    missing,
                    stop_event,
                    load,
                    "Предсборка",
                    break_on_missing_resolver=True,
                ),
            )
        else:
            self._run_sequential(
                missing,
                stop_event,
                load,
                "Предсборка",
                break_on_missing_resolver=True,
            )

    def _run_xml(self, config_dir, targets, stop_event, overlay=None,
                 snapshot_id=""):
        if self._xml_resolver is None or not targets:
            return

        overlay = _xml_overlay(overlay)
        snapshot_id = str(snapshot_id or "")
        missing = []
        for path in targets:
            if stop_event.is_set():
                break
            key = self._xml_resolver.cache_key(
                path,
                config_dir,
                overlay=overlay,
            )
            if self._xml_resolver.has_resolved_by_key(
                key,
                snapshot_id=snapshot_id,
            ):
                self._advance(stop_event)
            else:
                missing.append((path, key, snapshot_id))

        if not missing or stop_event.is_set():
            return

        workers = self._workers or _default_workers()

        def load(job):
            path, key, job_snapshot = job
            return self._xml_resolver.resolve_output(
                path,
                config_dir,
                log=None,
                key=key,
                overlay=overlay,
                snapshot_id=job_snapshot,
            )

        if workers > 1:
            canonical = config_dir
            if hasattr(self._xml_resolver, "effective_config_dir"):
                canonical = self._xml_resolver.effective_config_dir(
                    config_dir
                )

            self._run_parallel(
                missing,
                stop_event,
                workers,
                initializer=_init_xml_worker,
                initargs=(str(canonical), overlay),
                worker=_worker_resolve_xml,
                store=lambda path, key, value: (
                    self._xml_resolver.store_output_by_key(
                        key,
                        value,
                        snapshot_id=snapshot_id,
                    )
                ),
                label="Предсборка XML",
                fallback=lambda: self._run_sequential(
                    missing,
                    stop_event,
                    load,
                    "Предсборка XML",
                ),
            )
        else:
            self._run_sequential(
                missing,
                stop_event,
                load,
                "Предсборка XML",
            )

    def _advance(self, stop_event):
        with self._lock:
            if self._stop is stop_event:
                self._done += 1

    def _run_sequential(
        self,
        jobs,
        stop_event,
        load,
        label,
        break_on_missing_resolver=False,
    ):
        for job in jobs:
            if stop_event.is_set():
                break
            path = job[0]
            try:
                load(job)
            except Exception as exc:
                with self._lock:
                    if self._stop is stop_event:
                        self._error = str(exc)
                logger.warning("%s %s: %s", label, path, exc)
                if (
                    break_on_missing_resolver
                    and "Resolver4.py не найден" in str(exc)
                ):
                    break

            self._advance(stop_event)
            self._log_progress(stop_event, jobs)

    def _run_parallel(
        self,
        missing,
        stop_event,
        workers,
        initializer,
        initargs,
        worker,
        store,
        label,
        fallback,
    ):
        jobs = [
            (str(path), key, *rest)
            for path, key, *rest in missing
        ]
        pool = None
        budget_granted = 0
        try:
            if self._budget is not None:
                budget_granted = self._budget.acquire(
                    min(workers, max(1, len(jobs))),
                    stop_event,
                )
                if budget_granted <= 0:
                    return
            else:
                budget_granted = min(workers, max(1, len(jobs)))

            if stop_event.is_set():
                return

            ctx = mp.get_context("spawn")
            try:
                pool = create_process_pool(
                    ctx,
                    processes=budget_granted,
                    initializer=initializer,
                    initargs=initargs,
                )
            except Exception as exc:
                logger.warning(
                    "Не удалось создать пул процессов (%s), "
                    "перехожу на один поток",
                    exc,
                )
                fallback()
                return

            with self._lock:
                if self._stop is stop_event:
                    self._pool = pool

            for path, key, value, error in pool.imap_unordered(
                worker,
                jobs,
                chunksize=1,
            ):
                if stop_event.is_set():
                    break

                if error is not None:
                    with self._lock:
                        if self._stop is stop_event:
                            self._error = error
                    logger.warning("%s %s: %s", label, path, error)
                elif value is not None:
                    store(path, key, value)

                self._advance(stop_event)
                self._log_progress(stop_event, jobs)
        finally:
            self._close_pool(pool, stop_event)
            if self._budget is not None and budget_granted:
                self._budget.release(budget_granted)

    @staticmethod
    def _close_pool(pool, stop_event):
        if pool is None:
            return
        try:
            if stop_event.is_set():
                pool.terminate()
            else:
                pool.close()
            pool.join()
        except Exception:
            pass

    def _log_progress(self, stop_event, targets):
        with self._lock:
            if self._stop is not stop_event:
                return
            done = self._done
            total = self._total

        if total and (done % 25 == 0 or done == total):
            logger.info("Фоновая сборка: %d/%d", done, total)
