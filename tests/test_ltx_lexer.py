# -*- coding: utf-8 -*-
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from PyQt5.Qsci import QsciScintilla

from tests.qt_support import qapp
from app import lexing
from ui import lexers
from ui.platform.theme import theme_service


def styles(line):
    return [(start, end, style) for start, end, style in lexers.tokenize_line(line)]


class LtxLexerRestyleTest(unittest.TestCase):
    """Правка фрагмента строки должна перекрашивать строку целиком."""

    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def test_view_request_at_last_byte_styles_whole_line(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        lexer = lexers.LtxLexer(editor)
        editor.setLexer(lexer)
        editor.setText("key = value\n")
        lexer.stop()

        total = int(editor.SendScintilla(QsciScintilla.SCI_GETLENGTH))
        lexer.styleText(total - 1, total)

        styles = [
            int(editor.SendScintilla(QsciScintilla.SCI_GETSTYLEAT, pos))
            for pos in range(0, 3)
        ]
        self.assertEqual(styles, [lexers.STYLE_KEY] * 3)

    def test_incremental_recolor_starts_at_line_boundary(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        lexer = lexers.LtxLexer(editor)
        editor.setLexer(lexer)

        text = "allow_repair = false\n"
        editor.setText(text)
        editor.SendScintilla(QsciScintilla.SCI_COLOURISE, 0, -1)

        editor.setSelection(0, 15, 0, 20)
        editor.replaceSelectedText("12345")
        text = editor.text()
        changed = text.index("12345")

        # Scintilla запрашивает только изменённый фрагмент, начиная с
        # середины строки. Лексер обязан разобрать строку с её начала.
        lexer.styleText(changed, len(text))

        start = int(
            editor.SendScintilla(
                QsciScintilla.SCI_POSITIONFROMLINE,
                0,
            )
        )
        result = [
            int(
                editor.SendScintilla(
                    QsciScintilla.SCI_GETSTYLEAT,
                    start + index,
                )
            )
            for index in range(len(text.rstrip("\n")))
        ]
        self.assertEqual(
            result[changed:changed + 5],
            [lexers.STYLE_NUMBER] * 5,
        )
        self.assertEqual(
            result[:12],
            [lexers.STYLE_KEY] * 12,
        )


class LtxLexerPaintOrderTest(unittest.TestCase):
    """Видимое окно красится раньше начала файла, прогресс — по позиции."""

    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    @staticmethod
    def _style(editor, line):
        position = int(
            editor.SendScintilla(
                QsciScintilla.SCI_POSITIONFROMLINE,
                line,
            )
        )
        return int(
            editor.SendScintilla(QsciScintilla.SCI_GETSTYLEAT, position)
        )

    def test_visible_line_is_painted_before_file_start(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        editor.setText(
            "\n".join("[section%d]" % index for index in range(6000)) + "\n"
        )
        editor.setFirstVisibleLine(5000)
        self.app.processEvents()

        lexer = lexers.LtxLexer(editor)
        editor.setLexer(lexer)
        self.addCleanup(lexer.stop)

        visible = editor.firstVisibleLine()
        # Видимая строка уже окрашена, хотя базовый проход дошёл только
        # до первой порции (строка перед окном ещё впереди).
        self.assertNotEqual(
            self._style(editor, visible),
            lexers.STYLE_DEFAULT,
        )
        self.assertEqual(
            self._style(editor, visible - 100),
            lexers.STYLE_DEFAULT,
        )

    def test_full_request_paints_only_viewport_in_ui_thread(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        editor.setText(
            "\n".join(
                "key%d = value_%d" % (index, index)
                for index in range(4000)
            ) + "\n"
        )
        editor.setFirstVisibleLine(3000)
        self.app.processEvents()

        lexer = lexers.LtxLexer(editor)
        editor.setLexer(lexer)
        self.addCleanup(lexer.stop)

        self.assertNotEqual(
            self._style(editor, editor.firstVisibleLine()),
            lexers.STYLE_DEFAULT,
        )
        # Строка далеко за пределами viewport не размечена синхронно:
        # её подготовит фоновый процессный проход.
        self.assertEqual(
            self._style(editor, 0),
            lexers.STYLE_DEFAULT,
        )

    def test_cached_background_styles_are_applied_to_viewport(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        text = "key = 123\n"
        editor.setText(text)
        chunks = [
            lexing.tokenize_ltx_chunk(job)
            for job in lexing.split_ltx_chunks(text)
        ]
        lexer = lexers.LtxLexer(editor)
        lexer.set_style_chunks(chunks)
        editor.setLexer(lexer)
        self.addCleanup(lexer.stop)
        lexer.styleText(0, len(text.encode("utf-8")))

        # Стиль числа взят из готового фонового результата.
        self.assertEqual(
            int(editor.SendScintilla(QsciScintilla.SCI_GETSTYLEAT, 6)),
            lexers.STYLE_NUMBER,
        )

    def test_background_chunks_are_64kb_and_roundtrip_styles(self):
        self.assertEqual(lexing.LTX_CHUNK_BYTES, 64 * 1024)
        text = "".join(
            "key%d = value_%d\n" % (index, index)
            for index in range(12000)
        )
        chunks = lexing.split_ltx_chunks(text)
        self.assertGreater(len(chunks), 1)
        expected_offset = 0
        total_styles = 0
        for offset, raw in chunks:
            self.assertEqual(offset, expected_offset)
            self.assertLessEqual(len(raw), lexing.LTX_CHUNK_BYTES)
            result = lexing.tokenize_ltx_chunk((offset, raw))
            result_offset, length, encoded = result
            self.assertEqual(result_offset, offset)
            self.assertEqual(length, len(raw))
            runs = lexing.decode_style_runs(encoded)
            self.assertEqual(sum(length for length, _ in runs), len(raw))
            self.assertTrue(any(style != lexers.STYLE_DEFAULT
                                for _, style in runs))
            total_styles += sum(length for length, _ in runs)
            expected_offset += len(raw)
        self.assertEqual(expected_offset, len(text.encode("utf-8")))
        self.assertEqual(total_styles, expected_offset)


class LtxLexerBackgroundSchedulerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def test_background_result_becomes_style_cache_without_ui_tokens(self):
        from ui.editor import _LexerScheduler

        class _Executor:
            def map(self, worker, jobs, **kwargs):
                progress = kwargs.get("progress")
                results = []
                for index, job in enumerate(jobs, 1):
                    if kwargs.get("should_stop") and kwargs["should_stop"]():
                        return []
                    if progress is not None:
                        progress(index, len(jobs), "paint")
                    results.append(worker(job))
                return results

        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        editor.setText("key = 123\n")
        holder = {"lexer": None}

        def set_lexer(lexer):
            holder["lexer"] = lexer
            editor.setLexer(lexer)

        scheduler = _LexerScheduler(
            editor,
            set_lexer,
            process_executor=_Executor(),
        )
        self.addCleanup(scheduler.stop)
        with patch("ui.editor.can_use_process_tokenizer", return_value=True):
            scheduler.schedule(Path("system.ltx"), "key = 123\n")
        for _ in range(200):
            self.app.processEvents()
            lexer = holder["lexer"]
            if lexer is not None and lexer.has_style_chunks():
                break
            time.sleep(0.005)

        self.assertTrue(holder["lexer"].has_style_chunks())


class LtxLexerTest(unittest.TestCase):
    def test_comments(self):
        self.assertEqual(styles("; comment"), [(0, 9, lexers.STYLE_COMMENT)])
        self.assertEqual(styles("  // comment"), [(2, 12, lexers.STYLE_COMMENT)])

    def test_section_kinds(self):
        self.assertEqual(styles("[sec]")[0][2], lexers.STYLE_SECTION)
        self.assertEqual(styles("![sec]")[0][2], lexers.STYLE_SECTION_OVERRIDE)
        self.assertEqual(styles("!![sec]")[0][2], lexers.STYLE_SECTION_DELETE)
        self.assertEqual(styles("@[sec]")[0][2], lexers.STYLE_SECTION_SAFE)

    def test_parents_and_removed_parent(self):
        tokens = styles("[sec]:base, !old")
        self.assertIn((6, 10, lexers.STYLE_PARENT), tokens)
        self.assertIn((12, 13, lexers.STYLE_PARENT_DELETE), tokens)
        self.assertIn((13, 16, lexers.STYLE_PARENT), tokens)

    def test_key_operators(self):
        self.assertEqual(styles("key = value")[0][2], lexers.STYLE_KEY)
        self.assertEqual(styles("!key")[0][2], lexers.STYLE_KEY_DELETE)
        self.assertEqual(styles(">key = value")[0][2], lexers.STYLE_KEY_INSERT)
        self.assertEqual(styles("<key = value")[0][2], lexers.STYLE_KEY_REMOVE)

    def test_values(self):
        tokens = styles("key = 123, 1.5, true, word")
        self.assertIn((6, 9, lexers.STYLE_NUMBER), tokens)
        self.assertIn((11, 14, lexers.STYLE_NUMBER), tokens)
        self.assertIn((16, 20, lexers.STYLE_CONSTANT), tokens)
        self.assertIn((22, 26, lexers.STYLE_LIST_VALUE), tokens)

    def test_comma_separated_list(self):
        tokens = styles(
            "bones = bip01_r_calf,bip01_l_calf,bip01_r_forearm"
        )
        values = [
            (start, end, style)
            for start, end, style in tokens
            if style == lexers.STYLE_LIST_VALUE
        ]
        self.assertEqual(
            values,
            [
                (8, 20, lexers.STYLE_LIST_VALUE),
                (21, 33, lexers.STYLE_LIST_VALUE),
                (34, 49, lexers.STYLE_LIST_VALUE),
            ],
        )
        self.assertTrue(
            any(style == lexers.STYLE_ASSIGN for _, _, style in tokens)
        )

    def test_include(self):
        tokens = styles('#include "configs/defines.ltx"')
        self.assertIn((0, 8, lexers.STYLE_DIRECTIVE), tokens)
        self.assertIn((9, 30, lexers.STYLE_INCLUDE_PATH), tokens)
        self.assertEqual(
            lexers._style_color(lexers.STYLE_DIRECTIVE),
            theme_service().palette.syn_include,
        )

    def test_comment_inside_quotes_is_not_comment(self):
        tokens = styles('key = "a;//b"')
        self.assertFalse(any(style == lexers.STYLE_COMMENT for _, _, style in tokens))


if __name__ == "__main__":
    unittest.main()
