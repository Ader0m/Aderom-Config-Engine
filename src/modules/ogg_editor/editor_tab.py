# -*- coding: utf-8 -*-
"""Вкладка редактора комментариев .ogg с прослушиванием звука."""

from __future__ import annotations

import hashlib
import io
import tempfile
import uuid
import wave
from pathlib import Path
from typing import Optional

from PyQt5.QtCore import Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QFontDatabase
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QShortcut,
    QSlider,
    QVBoxLayout,
    QWidget,
)


from .ogg import (
    CommentFormatError,
    OggCrcError,
    OggError,
    describe_comment,
    extract_game_type,
    format_editor_text,
    parse_editor_text,
    parse_xray_comment,
    read_comments,
    read_stream_info,
    replace_game_type,
    rewrite_engine_comment,
    validate_crc,
)
from .sound_types_ui import SoundTypeField
from .tasks import TaskRunnerMixin

try:
    from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
except Exception:  # pragma: no cover - QtMultimedia может отсутствовать
    QMediaContent = None
    QMediaPlayer = None

try:
    import soundfile as _soundfile
except Exception:  # pragma: no cover - необязательное расширение
    _soundfile = None


def _error_payload(load_error: str) -> dict:
    """Единый payload вкладки для ошибки чтения/загрузки."""
    return {
        "data": b"",
        "load_error": str(load_error or ""),
        "crc_ok": True,
        "crc_error": "",
        "comments": None,
        "stream_info": None,
        "binary_mode": True,
    }


def _decode_ogg_to_wav(data, temp_dir):
    """Декодировать OGG в WAV во временный каталог (вне UI-потока)."""
    if _soundfile is None:
        return None
    digest = hashlib.sha1(bytes(data)).hexdigest()[:16]
    target = Path(temp_dir) / ("preview_%s.wav" % digest)
    if target.is_file():
        return target
    try:
        with _soundfile.SoundFile(io.BytesIO(bytes(data))) as source:
            with wave.open(str(target), "wb") as handle:
                handle.setnchannels(int(source.channels))
                handle.setsampwidth(2)
                handle.setframerate(int(source.samplerate))
                while True:
                    block = source.read(
                        65536,
                        dtype="int16",
                        always_2d=True,
                    )
                    if len(block) == 0:
                        break
                    handle.writeframes(block.tobytes())
        return target
    except Exception:
        try:
            target.unlink()
        except OSError:
            pass
        return None


def _parse_payload(data: bytes) -> dict:
    """Единственный разбор Ogg-байтов в payload вкладки.

    Возвращает данные, CRC-статус, Vorbis-комментарии, метаданные
    потока и режим редактора. Используется и загрузкой из проекта, и
    применением внешней правки.
    """
    data = bytes(data)
    crc_ok = True
    crc_error = ""
    try:
        validate_crc(data)
    except OggCrcError as exc:
        crc_ok = False
        crc_error = str(exc)
    except OggError:
        # Структурную ошибку покажет read_comments ниже.
        pass

    comments = None
    load_error = ""
    binary_mode = True
    try:
        comments = read_comments(data)
        binary_mode = (
            not comments.engine_comment
            or parse_xray_comment(comments.engine_comment) is not None
        )
    except Exception as exc:
        comments = None
        load_error = "Ошибка Ogg/Vorbis: %s" % exc

    stream_info = None
    try:
        stream_info = read_stream_info(data)
    except Exception:
        stream_info = None

    return {
        "data": data,
        "load_error": load_error,
        "crc_ok": crc_ok,
        "crc_error": crc_error,
        "comments": comments,
        "stream_info": stream_info,
        "binary_mode": binary_mode,
    }


class OggEditorTab(TaskRunnerMixin, QWidget):
    """Текст комментария + плеер. Сохраняет байты в черновик проекта."""

    status_changed = pyqtSignal(str)

    def __init__(self, ctx, tab_id, path, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.tab_id = tab_id
        self.path = Path(path)

        self._loading = False
        self._readonly = True
        self._loaded = False
        self._data = b""
        self._comments = None
        self._stream_info = None
        self._binary_mode = True
        self._crc_ok = True
        self._crc_error = ""
        self._load_error = "Загрузка…"
        self._syncing_type = False
        self._play_temp_dir: Optional[str] = None
        self._play_handle = None
        self._player = None
        self._disposed = False
        self._load_handle = None
        self._parse_handle = None
        # UI-состояние, не источник данных: идентификатор проекта и
        # последняя применённая ревизия сохранения. Данные и сохранённое
        # состояние принадлежат черновику проекта (ctx.projects/documents).
        self._project_id = ""
        self._saved_revision = -1
        self._unsynced_text = False

        self._build_ui()
        self._init_player()
        self._init_shortcuts()
        self._apply_editable()
        self._start_load()

    # ------------------------------------------------------------ данные
    def _draft_info(self):
        key = self.ctx.paths.key(self.path)
        for draft in self.ctx.projects.project_asset_drafts():
            if self.ctx.paths.key(draft.path) == key:
                return draft
        return None

    def _draft_dirty(self) -> bool:
        info = self._draft_info()
        return bool(info.dirty) if info is not None else False

    def _draft_changed(self) -> bool:
        info = self._draft_info()
        if info is None:
            return False
        return bool(info.changed or info.is_new or info.dirty)

    def _read_payload(self, _log=None):
        """Прочитать и разобрать .ogg в рабочем потоке."""
        try:
            effective = self.ctx.documents.read_effective_bytes(self.path)
        except OSError as exc:
            return _error_payload(
                "Не удалось прочитать файл: %s" % exc
            )
        if not effective.exists:
            return _error_payload(
                "Не удалось прочитать файл: файл не найден"
            )
        return _parse_payload(bytes(effective.data))

    def _start_load(
        self,
        *,
        token: str = "",
        status_message: str = "",
        guard_revision=None,
    ):
        project_id = self._project_id

        def on_loaded(payload, error):
            self._on_loaded(
                payload,
                error,
                project_id,
                guard_revision,
                status_message,
            )

        def start_error(exc):
            self._on_loaded(
                None,
                exc,
                project_id,
                guard_revision,
                status_message,
                prefix="Не удалось запустить загрузку: ",
            )

        operation_key = "ogg.load:%s" % self.ctx.paths.key(self.path)
        if token:
            operation_key = "%s:%s" % (operation_key, token)
        handle = self._run_task(
            self._read_payload,
            on_loaded,
            operation_key=operation_key,
            title="Загрузка .ogg: %s" % self.path.name,
            cancel_handle=self._load_handle,
            on_error=start_error,
        )
        if handle is not False:
            self._load_handle = None if handle is True else handle

    def _on_loaded(
        self,
        payload,
        error,
        project_id=None,
        guard_revision=None,
        status_message="",
        prefix="Ошибка загрузки: ",
    ):
        if self._disposed:
            return
        if project_id is not None and project_id != self._project_id:
            return
        if guard_revision is not None:
            if self._saved_revision != guard_revision:
                return
            if self.is_dirty():
                return
        if error is not None:
            self._apply_loaded(_error_payload("%s%s" % (prefix, error)))
            return
        self._apply_loaded(payload or {}, status_message=status_message)

    def _apply_loaded(self, payload, status_message=""):
        if self._disposed:
            return
        self._data = bytes(payload.get("data") or b"")
        self._load_error = str(payload.get("load_error") or "")
        self._crc_ok = bool(payload.get("crc_ok", True))
        self._crc_error = str(payload.get("crc_error") or "")
        self._comments = payload.get("comments")
        self._stream_info = payload.get("stream_info")
        self._binary_mode = bool(payload.get("binary_mode", True))
        self._loaded = True
        self._readonly = not bool(self.ctx.ui.is_project_active())
        self._unsynced_text = False

        self._set_editor_text(self._initial_text())
        self._refresh_summary()
        self._sync_game_type_from_text()
        self._apply_editable()
        self.ctx.ui.set_editor_tab_dirty(self.tab_id, self.is_dirty())
        if status_message:
            self._update_status(status_message)

    def _set_editor_text(self, text: str):
        self._loading = True
        try:
            self.editor.setPlainText(text)
        finally:
            self._loading = False

    def _initial_text(self) -> str:
        if self._comments is not None:
            return format_editor_text(self._comments)
        return self._load_error

    def _theme(self, token) -> str:
        return self.ctx.ui.theme_color(token, "")

    def refresh_theme(self):
        muted = self._theme("text_muted")
        self.path_label.setStyleSheet(
            "padding: 4px; background-color: %s;"
            % self._theme("bg_panel")
        )
        self.summary_label.setStyleSheet("color: %s;" % muted)
        self.play_button.setStyleSheet(
            "QPushButton {"
            " background-color: %s;"
            " color: %s;"
            " font-weight: 600;"
            " padding: 5px 14px;"
            " border: none;"
            " border-radius: 4px;"
            "}"
            "QPushButton:disabled { background-color: %s; }"
            % (
                self._theme("accent_green"),
                self._theme("text_bright"),
                muted,
            )
        )
        self.hint_label.setStyleSheet("color: %s;" % muted)
        self.status_label.setStyleSheet("color: %s;" % muted)
        # Только перекраска: не перечитываем поток при смене темы.
        self._apply_metadata_theme()

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        self.path_label = QLabel(str(self.path))
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setStyleSheet(
            "padding: 4px; background-color: %s;"
            % self._theme("bg_panel")
        )
        layout.addWidget(self.path_label)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet(
            "color: %s;" % self._theme("text_muted")
        )
        layout.addWidget(self.summary_label)

        self.metadata_label = QLabel("")
        self.metadata_label.setWordWrap(True)
        layout.addWidget(self.metadata_label)

        type_row = QHBoxLayout()
        type_row.setSpacing(6)
        type_row.addWidget(QLabel("Тип звука:"))
        self.sound_type_combo = SoundTypeField(
            allow_none=True,
            open_window=self.ctx.ui.open_window,
        )
        self.sound_type_combo.setMinimumWidth(360)
        self.sound_type_combo.valueChanged.connect(
            self._on_sound_type_changed
        )
        type_row.addWidget(self.sound_type_combo, 1)
        layout.addLayout(type_row)

        controls = QHBoxLayout()
        controls.setSpacing(6)

        # Цвет успешного действия берётся из общего токена темы.
        green = self._theme("accent_green")
        bright = self._theme("text_bright")
        self.play_button = QPushButton("▶  Слушать")
        self.play_button.setToolTip("Воспроизвести звук с начала")
        self.play_button.setStyleSheet(
            "QPushButton {"
            " background-color: %s;"
            " color: %s;"
            " font-weight: 600;"
            " padding: 5px 14px;"
            " border: none;"
            " border-radius: 4px;"
            "}"
            "QPushButton:disabled { background-color: %s; }"
            % (green, bright, self._theme("text_muted"))
        )
        self.play_button.clicked.connect(self._play)
        controls.addWidget(self.play_button)

        self.pause_button = QPushButton("❚❚  Пауза")
        self.pause_button.setToolTip("Приостановить или продолжить")
        self.pause_button.clicked.connect(self._toggle_pause)
        self.pause_button.hide()
        controls.addWidget(self.pause_button)

        self.stop_button = QPushButton("■  Стоп")
        self.stop_button.setToolTip("Остановить и вернуться в начало")
        self.stop_button.clicked.connect(self._stop)
        self.stop_button.hide()
        controls.addWidget(self.stop_button)

        self.position_slider = QSlider(Qt.Horizontal)
        self.position_slider.setRange(0, 0)
        self.position_slider.sliderMoved.connect(self._seek)
        self.position_slider.hide()
        controls.addWidget(self.position_slider, 1)

        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setMinimumWidth(90)
        controls.addWidget(self.time_label)

        self.volume_label = QLabel("Громкость:")
        controls.addWidget(self.volume_label)
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setMaximumWidth(110)
        self.volume_slider.valueChanged.connect(self._set_volume)
        controls.addWidget(self.volume_slider)

        layout.addLayout(controls)

        hint = QLabel(
            "Текст — это Vorbis-комментарий движка. Поля X-Ray "
            "(version, min_dist, max_dist, base_volume, game_type, "
            "max_ai_dist) записываются в бинарную структуру; строки без "
            "полей — пояснения и в бинарный комментарий не попадают. "
            "Обычный текстовый комментарий сохраняется как UTF-8. "
            "Аудиоданные не перекодируются."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: %s;" % self._theme("text_muted"))
        layout.addWidget(hint)
        self.hint_label = hint

        self.editor = QPlainTextEdit()
        fixed = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        self.editor.setFont(fixed)
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._set_editor_text(self._initial_text())
        self.editor.textChanged.connect(self._on_text_changed)
        layout.addWidget(self.editor, 1)

        bottom = QHBoxLayout()
        self.save_button = QPushButton("Сохранить в проект")
        self.save_button.clicked.connect(self.save)
        bottom.addWidget(self.save_button)
        bottom.addStretch(1)
        self.status_label = QLabel("")
        self.status_label.setStyleSheet(
            "color: %s;" % self._theme("text_muted")
        )
        bottom.addWidget(self.status_label)
        layout.addLayout(bottom)

        self._refresh_summary()
        self._sync_game_type_from_text()
        self._update_status()

    def _init_shortcuts(self):
        QShortcut(
            "Ctrl+S",
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.save,
        )

    def _update_status(self, message: str = ""):
        if message:
            self.status_label.setText(message)
            self.status_changed.emit(message)
            return

        if self._load_error:
            self.status_label.setText(self._load_error)
        elif not self._crc_ok:
            self.status_label.setText(
                "Запись запрещена: %s" % self._crc_error
            )
        elif not self.ctx.ui.is_project_active():
            self.status_label.setText(
                "Режим чтения: создайте или загрузите проект"
            )
        elif self.is_dirty():
            self.status_label.setText("Есть несохранённые изменения")
        else:
            self.status_label.setText("Сохранено в проекте")

    # ------------------------------------------------------------ плеер
    def _init_player(self):
        if QMediaPlayer is None or QMediaContent is None:
            self.play_button.setEnabled(False)
            self.play_button.setToolTip("QtMultimedia недоступен")
            return

        self._player = QMediaPlayer(self)
        self._player.setVolume(100)
        self._player.positionChanged.connect(self._on_position)
        self._player.durationChanged.connect(self._on_duration)
        self._player.stateChanged.connect(self._on_player_state)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        try:
            self._player.error.connect(self._on_player_error)
        except Exception:
            pass

    def _prepare_media_sync(self, data, path, temp_dir, draft_changed):
        """Подготовить файл для QMediaPlayer в фоновой задаче."""
        decoded = _decode_ogg_to_wav(data, temp_dir)
        if decoded is not None:
            return decoded
        if not draft_changed:
            return path
        target = Path(temp_dir) / ("preview_" + Path(path).name)
        try:
            target.write_bytes(data)
            return target
        except OSError:
            return None

    def _play(self):
        if self._player is None:
            return
        if self._comments is None:
            self._update_status("Файл не является корректным Ogg Vorbis")
            return

        if self._play_temp_dir is None:
            self._play_temp_dir = tempfile.mkdtemp(prefix="ace_ogg_")
        data = bytes(self._data)
        path = self.path
        temp_dir = self._play_temp_dir
        draft_changed = self._draft_changed()

        def work(_log):
            return self._prepare_media_sync(
                data,
                path,
                temp_dir,
                draft_changed,
            )

        def done(media_path, error):
            if self._disposed or self._player is None:
                return
            if error is not None:
                self.ctx.log(
                    "ogg_editor: подготовка звука не удалась: %s" % error
                )
                return
            if media_path is None:
                self._update_status("Не удалось подготовить звук")
                return
            self._player.stop()
            self._player.setMedia(
                QMediaContent(QUrl.fromLocalFile(str(media_path)))
            )
            self._player.setPosition(0)
            self._player.play()

        self._cancel_task_handle(self._play_handle)
        self._play_handle = self._run_task(
            work,
            done,
            operation_key="ogg_editor.play:%s"
            % self.ctx.paths.key(self.path),
            title="OGG: подготовка воспроизведения",
            on_error=lambda exc: self.ctx.log(
                "ogg_editor: подготовка воспроизведения не запущена: %s"
                % exc
            ),
        )

    def _toggle_pause(self):
        if self._player is None:
            return
        if self._player.state() == QMediaPlayer.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _stop(self):
        if self._player is None:
            return
        self._player.stop()
        self._player.setPosition(0)
        self._set_transport_visible(False)
        self.position_slider.setValue(0)
        self.time_label.setText("0:00 / %s" % self._format_time(self._duration()))

    def _seek(self, position):
        if self._player is not None:
            self._player.setPosition(position)

    def _set_volume(self, value):
        if self._player is not None:
            self._player.setVolume(int(value))

    def _duration(self) -> int:
        return int(self._player.duration()) if self._player is not None else 0

    def _on_duration(self, duration):
        self.position_slider.setRange(0, max(0, int(duration)))
        self.time_label.setText(
            "%s / %s"
            % (
                self._format_time(self._player.position()),
                self._format_time(duration),
            )
        )

    def _on_position(self, position):
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(int(position))
        self.time_label.setText(
            "%s / %s"
            % (
                self._format_time(position),
                self._format_time(self._duration()),
            )
        )
        if int(position) > 0:
            self._set_transport_visible(True)

    def _on_player_state(self, state):
        if state == QMediaPlayer.PlayingState:
            self._set_transport_visible(True)
        elif state == QMediaPlayer.PausedState:
            self._set_transport_visible(True)
        elif state == QMediaPlayer.StoppedState:
            if self._player.position() <= 0:
                self._set_transport_visible(False)

    def _on_media_status(self, status):
        if QMediaPlayer is None:
            return
        if status == QMediaPlayer.InvalidMedia:
            self._update_status(
                "QtMultimedia не смог открыть .ogg. Проверьте кодек Vorbis "
                "в системе."
            )
        elif status == QMediaPlayer.EndOfMedia:
            self._stop()

    def _on_player_error(self, *_args):
        self._update_status(
            "Ошибка воспроизведения: %s" % self._player.errorString()
        )

    def _set_transport_visible(self, visible):
        self.pause_button.setVisible(bool(visible))
        self.stop_button.setVisible(bool(visible))
        self.position_slider.setVisible(bool(visible))

    @staticmethod
    def _format_time(value) -> str:
        try:
            total = max(0, int(value)) // 1000
        except (TypeError, ValueError):
            total = 0
        return "%d:%02d" % (total // 60, total % 60)

    # ------------------------------------------------------------ правка
    def _on_text_changed(self):
        if self._loading:
            return

        self._sync_game_type_from_text()

        if self._readonly or self._load_error:
            self._update_status()
            return

        pending = self._pending_bytes()
        if pending is None:
            # Текст отличается от черновика, даже если его пока нельзя
            # превратить в корректный комментарий.
            self._unsynced_text = True
            self.ctx.ui.set_editor_tab_dirty(self.tab_id, True)
            return

        if self.ctx.projects.update_project_asset(self.path, pending):
            self._data = pending
            self._unsynced_text = False
            self.ctx.ui.set_editor_tab_dirty(
                self.tab_id,
                self.is_dirty(),
            )
            self._update_status()
        else:
            self._unsynced_text = True
            self.ctx.ui.set_editor_tab_dirty(self.tab_id, True)

    def _pending_bytes(self) -> Optional[bytes]:
        text = self.editor.toPlainText()
        try:
            comment = parse_editor_text(text, xray_only=self._binary_mode)
            return rewrite_engine_comment(self._data, comment)
        except (CommentFormatError, OggError) as exc:
            self._update_status("Проверьте текст: %s" % exc)
            return None
        except Exception as exc:
            self._update_status("Не удалось пересобрать Ogg: %s" % exc)
            return None

    def save(self):
        if not self._crc_ok:
            self._update_status(
                "Запись запрещена: %s" % self._crc_error
            )
            return
        if self._readonly:
            self._update_status(
                "Создайте или загрузите проект, чтобы сохранять изменения"
            )
            return

        data = self._pending_bytes()
        if data is None:
            return
        was_dirty = self.is_dirty()

        def done(ok, error=None):
            if self._disposed:
                return
            if not ok:
                self._unsynced_text = True
                self._update_status(
                    "Не удалось сохранить в проект: %s"
                    % (error or "неизвестная ошибка")
                )
                self.ctx.ui.set_editor_tab_dirty(self.tab_id, True)
                return
            self._data = data
            self._unsynced_text = False
            self.ctx.ui.set_editor_tab_dirty(
                self.tab_id,
                self.is_dirty(),
            )
            self._refresh_summary()
            self._update_status("Сохранено в проекте")

        try:
            started = self.ctx.projects.save_project_asset(
                self.path,
                data,
                on_done=done,
            )
        except Exception as exc:
            started = False
            self._update_status(
                "Не удалось сохранить в проект: %s" % exc
            )
            return
        if not started:
            self._update_status("Не удалось сохранить в проект")
            return
        if was_dirty:
            self._update_status("Сохранение в проект…")

    def _refresh_summary(self):
        comments = self._comments
        if comments is None:
            return
        text = describe_comment(comments)
        extra = max(0, len(comments.comments) - 1)
        if extra:
            text += " | дополнительных комментариев: %d (сохраняются)" % extra
        self.summary_label.setText(text)
        self._refresh_metadata()

    def _refresh_metadata(self):
        info = self._stream_info
        if info is None:
            self.metadata_label.setText("Метаданные: недоступны")
            self._apply_metadata_theme()
            return

        bitrate = (
            "%.0f kbps" % info.bitrate_kbps
            if info.bitrate_kbps
            else "не указан"
        )
        self.metadata_label.setText(
            "Каналы: %d | Частота: %d Гц | Битрейт: %s | "
            "Serial: 0x%08X | Vendor: %s | Длительность: %s"
            % (
                info.channels,
                info.sample_rate,
                bitrate,
                info.serial,
                info.vendor or "не указан",
                self._format_time(int(info.duration * 1000)),
            )
        )
        self.metadata_label.setToolTip(
            "CRC: %s" % ("OK" if info.crc_ok else self._crc_error)
        )
        self._apply_metadata_theme()

    def _apply_metadata_theme(self):
        info = self._stream_info
        if info is not None and not info.crc_ok:
            self.metadata_label.setStyleSheet(
                "color: %s; font-weight: 600;"
                % self._theme("accent_red")
            )
        else:
            self.metadata_label.setStyleSheet(
                "color: %s;" % self._theme("text_muted")
            )

    def _sync_game_type_from_text(self):
        if self._syncing_type:
            return
        value = extract_game_type(self.editor.toPlainText())
        self._syncing_type = True
        try:
            self.sound_type_combo.set_value(value)
        finally:
            self._syncing_type = False

    def _on_sound_type_changed(self, value):
        if self._syncing_type or value is None:
            return

        text = self.editor.toPlainText()
        updated = replace_game_type(text, value)
        if updated == text:
            return

        position = self.editor.textCursor().position()
        self.editor.setPlainText(updated)
        cursor = self.editor.textCursor()
        cursor.setPosition(min(position, len(updated)))
        self.editor.setTextCursor(cursor)

    def apply_external_data(self, data):
        """Обновить вкладку после правки параметров из дерева."""
        if self._disposed:
            return
        data = bytes(data)
        project_id = self._project_id
        request = {"handle": None}

        def work(_log):
            return _parse_payload(data)

        def done(payload, error):
            expected = request["handle"]
            if expected is not None and expected is not self._parse_handle:
                return
            if self._disposed or error is not None or not payload:
                return
            if project_id != self._project_id:
                return
            self._apply_loaded(
                payload,
                status_message="Обновлено из дерева",
            )

        handle = self._run_task(
            work,
            done,
            operation_key="ogg.parse:%s:%s" % (
                self.ctx.paths.key(self.path),
                uuid.uuid4().hex[:12],
            ),
            title="Разбор .ogg: %s" % self.path.name,
            cancel_handle=self._parse_handle,
        )
        if handle is not False:
            self._parse_handle = None if handle is True else handle
            request["handle"] = self._parse_handle

    def apply_project_saved(self, event):
        """Применить ревизию PROJECT_SAVED к UI-состоянию вкладки.

        Данные остаются у черновика проекта; вкладка лишь принимает
        ревизию, отбрасывает устаревшие события и перечитывает
        сохранённый черновик, если нет несохранённого текста.
        """
        if self._disposed:
            return False
        revision = int(event.revision)
        if revision <= self._saved_revision:
            return False
        self._saved_revision = revision
        if self.is_dirty():
            self._update_status()
            return False
        self._unsynced_text = False
        self.ctx.ui.set_editor_tab_dirty(self.tab_id, False)
        self._update_status("Сохранено в проекте")
        self._start_load(
            token="saved:%d" % revision,
            status_message="Сохранено в проекте",
            guard_revision=revision,
        )
        return True

    def apply_project_changed(self, project):
        """Сменить проект: сбросить UI-снимок и перечитать данные."""
        if self._disposed:
            return
        project_id = (
            str(project.project_id) if project is not None else ""
        )
        self._project_id = project_id
        self._saved_revision = -1
        self._unsynced_text = False
        self._cancel_task_handle(self._parse_handle)
        self._parse_handle = None
        self._loaded = False
        self._readonly = True
        self._data = b""
        self._comments = None
        self._stream_info = None
        self._binary_mode = True
        self._crc_ok = True
        self._crc_error = ""
        self._load_error = "Загрузка…"
        self._set_editor_text("")
        self._apply_editable()
        self.ctx.ui.set_editor_tab_dirty(self.tab_id, False)
        self._start_load(token="project:%s" % project_id)

    def mark_clean(self):
        self._unsynced_text = False
        self.ctx.ui.set_editor_tab_dirty(
            self.tab_id,
            self.is_dirty(),
        )
        self._update_status()

    def set_editable(self, editable):
        self._readonly = not (bool(editable) and self._crc_ok)
        self._apply_editable()

    def _apply_editable(self):
        if not self._loaded:
            self.editor.setReadOnly(True)
            self.save_button.setEnabled(False)
            self.sound_type_combo.setEnabled(False)
            self._update_status("Загрузка .ogg…")
            return
        if not self._crc_ok:
            self._readonly = True
        self.editor.setReadOnly(self._readonly)
        self.save_button.setEnabled(not self._readonly)
        self.sound_type_combo.setEnabled(not self._readonly)
        if self._readonly:
            if not self._crc_ok:
                self._update_status(
                    "Запись запрещена: %s" % self._crc_error
                )
            else:
                self._update_status(
                    "Режим чтения: создайте или загрузите проект"
                )
        else:
            self._update_status()

    def is_dirty(self) -> bool:
        if self._unsynced_text:
            return True
        return self._loaded and self._draft_dirty()

    def closeEvent(self, event):
        self.dispose()
        super().closeEvent(event)

    def dispose(self):
        """Освободить задачи и временный файл плеера."""
        if self._disposed:
            return
        self._disposed = True
        self._cancel_task_handle(self._load_handle)
        self._cancel_task_handle(self._parse_handle)
        self._load_handle = None
        self._parse_handle = None
        self._cleanup_player()

    def _cleanup_player(self):
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setMedia(QMediaContent())
            except Exception:
                pass
        if self._play_temp_dir:
            import shutil

            try:
                shutil.rmtree(self._play_temp_dir, ignore_errors=True)
            except Exception:
                pass
            self._play_temp_dir = None
