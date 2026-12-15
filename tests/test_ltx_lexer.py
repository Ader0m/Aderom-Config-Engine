# -*- coding: utf-8 -*-
import unittest

from tests.support import SRC  # noqa: F401

from PyQt5.Qsci import QsciScintilla

from tests.qt_support import qapp
from ui import lexers
from ui.platform.theme import theme_service


def styles(line):
    return [(start, end, style) for start, end, style in lexers.tokenize_line(line)]


class LtxLexerRestyleTest(unittest.TestCase):
    """Правка фрагмента строки должна перекрашивать строку целиком."""

    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def test_last_byte_does_not_restart_lexer_forever(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        lexer = lexers.LtxLexer(editor)
        editor.setLexer(lexer)
        editor.setText("key = value\n")
        lexer.stop()

        total = int(editor.SendScintilla(QsciScintilla.SCI_GETLENGTH))
        lexer._total = total
        lexer._next = (total - 1, total)
        lexer._continue_styling()

        self.assertIsNone(lexer._next)
        self.assertFalse(lexer._timer.isActive())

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

    def test_progress_reaches_total_across_partial_calls(self):
        editor = QsciScintilla()
        self.addCleanup(editor.deleteLater)
        editor.setText(
            "\n".join("key%d = value" % index for index in range(200)) + "\n"
        )

        lexer = lexers.LtxLexer(editor)
        editor.setLexer(lexer)
        self.addCleanup(lexer.stop)
        lexer.stop()

        total = int(editor.SendScintilla(QsciScintilla.SCI_GETLENGTH))
        values = []
        lexer.progress.connect(
            lambda done, size: values.append((done, size))
        )
        # Scintilla может вызвать styleText на несколько диапазонов.
        lexer.styleText(0, total // 2)
        lexer.styleText(total // 2, total)

        self.assertTrue(values)
        self.assertEqual(values[-1][0], total)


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
