import ast
import re
import unittest
from pathlib import Path

PDFRIEND_PATH = Path(__file__).resolve().parent.parent / "pdfriend.py"

_TARGET_SYMBOLS = {
    "_is_cjk_ideograph",
    "_is_cjk_char",
    "_NO_SPACE_AFTER",
    "_NO_SPACE_BEFORE",
    "_smart_join_words",
    "_BRACKET_PAIRS",
    "_CLOSER_TO_GROUP",
    "_GROUP_FULL",
    "_GROUP_HALF",
    "_normalize_brackets",
    "_normalize_colons",
    "_normalize_markdown_text",
    "_MONO_FONT_HINTS",
    "_is_valid_markdown_table",
    "_format_line_spans",
    "_sort_blocks_reading_order",
    "_PAGE_NUM_RE",
    "_CHAPTER_PREFIX_RE",
    "_PAGE_TAGGED_HEADER_LEAD_RE",
    "_PAGE_TAGGED_HEADER_TRAIL_RE",
    "_CHAPTER_WITH_TRAIL_PAGE_RE",
    "_NUMBERED_SECTION_RE",
    "_strip_md_decor",
    "_is_page_tagged_header",
    "_running_header_sigs",
    "_strip_headers_footers",
    "_TERMINAL_PUNCT",
    "_classify_line_break",
    "_extract_quote_bars",
    "_has_left_quote_bar",
    "_QUOTE_WRAP_PAIRS",
    "_is_sustained_quote_block",
    "_format_blockquote",
    "_VISION_SENTENCE_END_CHARS",
    "_VISION_CLOSING_CHARS",
    "_VISION_CONT_START_CHARS",
    "_VISION_HR_RE",
    "_TOP_NUMBERED_HEADING_RE",
    "_SUB_NUMBERED_HEADING_RE",
    "_is_fake_heading_text",
    "_is_running_header_candidate",
    "_is_markdown_block_line",
    "_ends_complete_sentence",
    "_clean_vision_markdown_chunk",
    "_strip_vision_running_headers_footers",
    "_normalize_vision_headings",
    "_join_vision_markdown_chunks",
}


def _load_helpers() -> dict:
    src = PDFRIEND_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    ns: dict = {"re": re}
    for node in tree.body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
        if name in _TARGET_SYMBOLS:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(PDFRIEND_PATH), "exec"), ns)
    return ns


_H = _load_helpers()
_normalize_markdown_text = _H["_normalize_markdown_text"]
_smart_join_words = _H["_smart_join_words"]
_is_valid_markdown_table = _H["_is_valid_markdown_table"]
_format_line_spans = _H["_format_line_spans"]
_sort_blocks_reading_order = _H["_sort_blocks_reading_order"]
_strip_headers_footers = _H["_strip_headers_footers"]
_classify_line_break = _H["_classify_line_break"]
_extract_quote_bars = _H["_extract_quote_bars"]
_has_left_quote_bar = _H["_has_left_quote_bar"]
_is_sustained_quote_block = _H["_is_sustained_quote_block"]
_format_blockquote = _H["_format_blockquote"]
_is_page_tagged_header = _H["_is_page_tagged_header"]
_is_fake_heading_text = _H["_is_fake_heading_text"]
_clean_vision_markdown_chunk = _H["_clean_vision_markdown_chunk"]
_strip_vision_running_headers_footers = _H["_strip_vision_running_headers_footers"]
_normalize_vision_headings = _H["_normalize_vision_headings"]
_join_vision_markdown_chunks = _H["_join_vision_markdown_chunks"]


class TestMarkdownNormalization(unittest.TestCase):
    def test_brackets_and_colons(self) -> None:
        cases = [
            ("這是(測試）", "這是（測試）"),
            ("這是（測試)", "這是（測試）"),
            ("[注意】事項", "【注意】事項"),
            ("【注意] 事項", "【注意】事項"),
            ("（ test ）", "(test)"),
            ("文字 （ 註解 ） 文字", "文字（註解）文字"),
            ("項目(1)說明", "項目（1）說明"),
            ("姓名: 張三", "姓名：張三"),
            ("姓名 :  張三", "姓名：張三"),
            ("日期:2026-12-24", "日期：2026-12-24"),
            ("Name：Alice", "Name: Alice"),
            ("Name :Alice", "Name: Alice"),
            ("Time：10：30", "Time: 10:30"),
            ("時間: 10：30", "時間：10:30"),
            ("https：//example.com:8080/a?x=1", "https://example.com:8080/a?x=1"),
            ("[連結文字](https://example.com)", "[連結文字](https://example.com)"),
            ("C:\\Users\\test", "C:\\Users\\test"),
            ("執行 `foo(bar):baz` 完成", "執行 `foo(bar):baz` 完成"),
        ]
        for inp, expected in cases:
            with self.subTest(inp=inp):
                self.assertEqual(_normalize_markdown_text(inp), expected)

    def test_smart_join_words(self) -> None:
        self.assertEqual(_smart_join_words(["exam-", "ple"], dehyphenate=True), "example")
        self.assertEqual(_smart_join_words(["(", "hello", ")"]), "(hello)")
        self.assertEqual(_smart_join_words(["項目", ":", "內容"]), "項目:內容")
        self.assertEqual(_smart_join_words(["中文", "English", "測試"]), "中文English測試")


class TestTableValidation(unittest.TestCase):
    def test_rejects_single_column_box(self) -> None:
        self.assertFalse(_is_valid_markdown_table([["Boxed line 1"], ["Boxed line 2"]]))

    def test_rejects_sparse_grid(self) -> None:
        sparse = [
            ["A", None, None, None],
            [None, None, None, None],
            [None, None, None, None],
            [None, None, None, "B"],
        ]
        self.assertFalse(_is_valid_markdown_table(sparse))

    def test_accepts_valid_table(self) -> None:
        valid = [
            ["Name", "Value"],
            ["Alpha", "100"],
        ]
        self.assertTrue(_is_valid_markdown_table(valid))


class TestInlineSpanFormatting(unittest.TestCase):
    def test_inline_styles_and_merging(self) -> None:
        spans = [
            {"text": "Hello ", "flags": 0, "font": "Helvetica", "size": 11.0},
            {"text": "bold", "flags": 16, "font": "Helvetica-Bold", "size": 11.0},
            {"text": " world", "flags": 16, "font": "Helvetica-Bold", "size": 11.0},
            {"text": " and ", "flags": 0, "font": "Helvetica", "size": 11.0},
            {"text": "italic", "flags": 2, "font": "Helvetica-Oblique", "size": 11.0},
            {"text": " + ", "flags": 0, "font": "Helvetica", "size": 11.0},
            {"text": "code(1)", "flags": 8, "font": "Courier", "size": 10.5},
        ]
        plain, styled, avg_size, is_bold = _format_line_spans(spans, 11.0)
        self.assertEqual(plain, "Hello bold world and italic + code(1)")
        self.assertEqual(styled, "Hello **bold world** and *italic* + `code(1)`")
        self.assertAlmostEqual(avg_size, 10.9, delta=0.2)
        self.assertFalse(is_bold)


class TestMultiColumnSorting(unittest.TestCase):
    def test_two_column_with_spanning_title(self) -> None:
        page_width = 600.0
        items = [
            ((50.0, 40.0, 550.0, 70.0), "Title"),
            ((320.0, 100.0, 550.0, 150.0), "R1"),
            ((50.0, 100.0, 280.0, 150.0), "L1"),
            ((320.0, 170.0, 550.0, 220.0), "R2"),
            ((50.0, 170.0, 280.0, 220.0), "L2"),
        ]
        ordered = _sort_blocks_reading_order(items, page_width)
        self.assertEqual([t for _b, t in ordered], ["Title", "L1", "L2", "R1", "R2"])

    def test_single_column_preserves_y_order(self) -> None:
        page_width = 600.0
        items = [
            ((60.0, 200.0, 540.0, 240.0), "B"),
            ((60.0, 100.0, 540.0, 140.0), "A"),
        ]
        ordered = _sort_blocks_reading_order(items, page_width)
        self.assertEqual([t for _b, t in ordered], ["A", "B"])


class TestHeaderFooterStripping(unittest.TestCase):
    def test_strips_repeated_headers_and_page_numbers(self) -> None:
        h = 800.0
        pages = [
            [
                ((50.0, 20.0, 300.0, 40.0), "Company Report 2026"),
                ((50.0, 150.0, 500.0, 200.0), "Page 1 body"),
                ((280.0, 760.0, 320.0, 780.0), "1"),
            ],
            [
                ((50.0, 20.0, 300.0, 40.0), "Company Report 2026"),
                ((50.0, 150.0, 500.0, 200.0), "Page 2 body"),
                ((280.0, 760.0, 320.0, 780.0), "Page 2 of 2"),
            ],
        ]
        cleaned = _strip_headers_footers(pages, [h, h])
        self.assertEqual([[t for _b, t in p] for p in cleaned], [["Page 1 body"], ["Page 2 body"]])

    def test_strips_alternating_book_headers_and_page_tagged_headers(self) -> None:
        h = 800.0
        pages = [
            [
                ((50.0, 20.0, 350.0, 42.0), "216 | 歷久常新的生命故事：約翰福音人物研究"),
                ((50.0, 150.0, 500.0, 200.0), "P1 body"),
            ],
            [
                ((50.0, 20.0, 350.0, 42.0), "第四章｜不落人後的婦女信徒 | 217"),
                ((50.0, 150.0, 500.0, 200.0), "P2 body"),
            ],
            [
                ((50.0, 20.0, 350.0, 42.0), "歷久常新的生命故事：約翰福音人物研究"),
                ((50.0, 150.0, 500.0, 200.0), "P3 body"),
            ],
            [
                ((50.0, 20.0, 350.0, 42.0), "不落人後的婦女信徒"),
                ((50.0, 150.0, 500.0, 200.0), "P4 body"),
            ],
        ]
        cleaned = _strip_headers_footers(pages, [h] * 4)
        self.assertEqual(
            [[t for _b, t in p] for p in cleaned],
            [["P1 body"], ["P2 body"], ["P3 body"], ["P4 body"]],
        )


class TestLineBreakClassification(unittest.TestCase):
    def test_soft_wrap_full_width_line(self) -> None:
        kind = _classify_line_break(
            prev_bbox=(50.0, 100.0, 540.0, 114.0),
            curr_bbox=(50.0, 118.0, 500.0, 132.0),
            prev_text="continues onto the next",
            left_margin=50.0,
            right_margin=550.0,
            content_width=500.0,
            body_size=12.0,
            normal_gap=4.0,
        )
        self.assertEqual(kind, "wrap")

    def test_hard_enter_short_line(self) -> None:
        kind = _classify_line_break(
            prev_bbox=(50.0, 100.0, 220.0, 114.0),
            curr_bbox=(50.0, 118.0, 240.0, 132.0),
            prev_text="Short line one",
            left_margin=50.0,
            right_margin=550.0,
            content_width=500.0,
            body_size=12.0,
            normal_gap=4.0,
        )
        self.assertEqual(kind, "hard")

    def test_hard_enter_terminal_punctuation(self) -> None:
        kind = _classify_line_break(
            prev_bbox=(50.0, 100.0, 520.0, 114.0),
            curr_bbox=(50.0, 118.0, 480.0, 132.0),
            prev_text="這是一句結束。",
            left_margin=50.0,
            right_margin=550.0,
            content_width=500.0,
            body_size=12.0,
            normal_gap=4.0,
        )
        self.assertEqual(kind, "hard")

    def test_paragraph_break_large_gap(self) -> None:
        kind = _classify_line_break(
            prev_bbox=(50.0, 100.0, 540.0, 114.0),
            curr_bbox=(50.0, 130.0, 540.0, 144.0),
            prev_text="end of paragraph",
            left_margin=50.0,
            right_margin=550.0,
            content_width=500.0,
            body_size=12.0,
            normal_gap=4.0,
        )
        self.assertEqual(kind, "paragraph")

    def test_paragraph_break_first_line_indent(self) -> None:
        kind = _classify_line_break(
            prev_bbox=(50.0, 100.0, 535.0, 114.0),
            curr_bbox=(74.0, 118.0, 540.0, 132.0),
            prev_text="上一段結尾",
            left_margin=50.0,
            right_margin=550.0,
            content_width=500.0,
            body_size=12.0,
            normal_gap=4.0,
        )
        self.assertEqual(kind, "paragraph")


class TestBlockquoteDetection(unittest.TestCase):
    def test_extract_and_match_left_quote_bar(self) -> None:
        drawings = [
            {"rect": (48.0, 100.0, 50.0, 140.0)},  # thin vertical quote bar
            {"rect": (50.0, 200.0, 500.0, 201.0)},  # horizontal divider (ignored)
            {"rect": (10.0, 10.0, 12.0, 780.0)},   # full-page border (ignored)
            {"rect": (198.0, 300.0, 200.0, 350.0)},  # inside table (ignored)
        ]
        bars = _extract_quote_bars(
            drawings,
            body_size=12.0,
            table_rects=[(190.0, 290.0, 450.0, 380.0)],
            page_height=800.0,
        )
        self.assertEqual(bars, [(48.0, 100.0, 50.0, 140.0)])
        self.assertTrue(_has_left_quote_bar((60.0, 102.0, 400.0, 116.0), bars, 12.0))
        self.assertFalse(_has_left_quote_bar((60.0, 160.0, 400.0, 174.0), bars, 12.0))

    def test_sustained_indented_quote_block(self) -> None:
        # Multi-line aligned indent is treated as a quote
        self.assertTrue(
            _is_sustained_quote_block(
                [(74.0, 100.0, 480.0, 114.0), (74.0, 118.0, 420.0, 132.0)],
                ["Quoted line one", "Quoted line two"],
                left_margin=50.0,
                content_width=500.0,
                body_size=12.0,
            )
        )
        # Normal first-line indent paragraph (second line returns to left_margin) is NOT a quote
        self.assertFalse(
            _is_sustained_quote_block(
                [(74.0, 100.0, 480.0, 114.0), (50.0, 118.0, 420.0, 132.0)],
                ["Normal first line", "Second line at margin"],
                left_margin=50.0,
                content_width=500.0,
                body_size=12.0,
            )
        )
        # Single indented line without quotation marks is NOT a quote
        self.assertFalse(
            _is_sustained_quote_block(
                [(74.0, 100.0, 300.0, 114.0)],
                ["Single short paragraph."],
                left_margin=50.0,
                content_width=500.0,
                body_size=12.0,
            )
        )
        # Single indented line wrapped in quotation marks IS a quote
        self.assertTrue(
            _is_sustained_quote_block(
                [(74.0, 100.0, 300.0, 114.0)],
                ["「這是一段引文。」"],
                left_margin=50.0,
                content_width=500.0,
                body_size=12.0,
            )
        )

    def test_format_blockquote(self) -> None:
        self.assertEqual(
            _format_blockquote("Line 1\n\nLine 2"),
            "> Line 1\n>\n> Line 2",
        )


class TestVisionMarkdownCleanup(unittest.TestCase):
    def test_demotes_fake_body_headings_and_keeps_real_headings(self) -> None:
        self.assertTrue(
            _is_fake_heading_text(
                "馬大對於信仰追求所具有的積極主動性，更是婦女信徒的好榜樣。在女性可能偏向感性的特質中，婦女信徒或許比較缺乏思考信仰理念的動機。"
            )
        )
        self.assertTrue(_is_fake_heading_text("威懇求的姿勢，或對於神的謙卑敬拜。"))
        self.assertTrue(_is_fake_heading_text("這段話還沒說完，"))
        self.assertFalse(_is_fake_heading_text("伯大尼的馬利亞：一位全然的敬拜者"))
        self.assertFalse(_is_fake_heading_text("1. 引言"))
        self.assertFalse(_is_fake_heading_text("4. 一件無意中作成的美事"))
        self.assertFalse(_is_fake_heading_text("為什麼我們需要禱告？"))

    def test_cleans_code_fence_page_number_and_footnotes(self) -> None:
        raw = (
            "```markdown\n"
            "219\n\n"
            "施納肯伯格說道：「只有肉身的死亡對人類所帶來的痛苦無法減低時，人們才能夠認知耶穌的偉大行動。」。^87\n\n"
            "---\n"
            "```"
        )
        cleaned = _clean_vision_markdown_chunk(raw)
        self.assertEqual(
            cleaned,
            "施納肯伯格說道：「只有肉身的死亡對人類所帶來的痛苦無法減低時，人們才能夠認知耶穌的偉大行動。」[87]",
        )

    def test_strips_mid_sentence_running_header_even_on_two_pages(self) -> None:
        chunks = [
            "莫理斯認為十一章中的馬利亞，在信仰圈裏佔",
            "## 歷久常新的生命故事：約翰福音人物研究\n\n較重要的地位，較馬大更能洞察耶穌的心意。^80",
        ]
        result = _join_vision_markdown_chunks(chunks)
        self.assertEqual(
            result,
            "莫理斯認為十一章中的馬利亞，在信仰圈裏佔較重要的地位，較馬大更能洞察耶穌的心意。[80]\n",
        )

    def test_preserves_real_chapter_heading_after_complete_sentence(self) -> None:
        chunks = [
            "表現出了奉獻的真意。",
            "## 4. 一件無意中作成的美事\n\n到底馬利亞膏抹耶穌時，她心中的意念為何？",
        ]
        result = _join_vision_markdown_chunks(chunks)
        self.assertNotIn("---", result)
        self.assertEqual(
            result,
            "表現出了奉獻的真意。\n\n## 4. 一件無意中作成的美事\n\n到底馬利亞膏抹耶穌時，她心中的意念為何？\n",
        )

    def test_full_book_spread_cleanup_and_heading_normalization(self) -> None:
        chunks = [
            (
                "## 馬大對於信仰追求所具有的積極主動性，更是婦女信徒的好榜樣。"
                "盼望每位婦女信徒都能夠成為眾人的祝福。\n\n"
                "### 伯大尼的馬利亞：一位全然的敬拜者\n\n"
                "#### 1. 引言\n\n"
                "她的生命讓我們了解殷勤伺候背"
            ),
            (
                "## 後的原動力（十二2），原來是那份對救主耶穌之身分及信仰本質的正確了解。"
                "相信在我們真誠的敬拜中，即使微不足道的小事都可以成為耶穌眼中的美事！\n\n"
                "### 2. 一種極致表現的尊崇\n\n"
                "莫理斯認為十一章中的馬利亞，在信仰圈裏佔"
            ),
            (
                "## 歷久常新的生命故事：約翰福音人物研究\n\n"
                "較重要的地位，較馬大更能洞察耶穌的心意。^80 當時，俯伏腳前可能代表對於權"
            ),
            (
                "## 不落人後的婦女信徒\n\n"
                "威懇求的姿勢。對我們而言，這位能夠與我"
            ),
            (
                "## 220 | 歷久常新的生命故事：約翰福音人物研究\n\n"
                "們感同身受的主就在我們身旁。\n\n"
                "### 3. 一項毫無保留的奉獻\n\n"
                "將伯大尼的筵席與前面祭司長及法利賽人欲捉拿耶穌的"
            ),
            (
                "## 第四章 不落人後的婦女信徒\n\n"
                "計謀連結在一起。^89 表現出了奉獻的真意。"
            ),
            (
                "## 4. 一件無意中作成的美事\n\n"
                "馬利亞抓住了最後的寶貴時刻，"
            ),
            (
                "## 歷久常新的生命故事：約翰福音人物研究\n\n"
                "與道成肉身活在世上的耶穌親近並相交。\n\n"
                "### 5. 伯大尼的馬利亞在上下文的角色\n\n"
                "理性的探討誠然重要，但是"
            ),
            (
                "## 第四章 不落人後的婦女信徒\n\n"
                "信仰如果只重頭腦的理解，那麼信仰的生命將成為單調的堅持。"
            ),
        ]
        result = _join_vision_markdown_chunks(chunks)

        # No running headers or horizontal dividers remain
        self.assertNotIn("歷久常新的生命故事", result)
        self.assertNotIn("不落人後的婦女信徒", result)
        self.assertNotIn("220 |", result)
        self.assertNotIn("\n---\n", result)

        # Fake body headings were demoted and merged seamlessly across page breaks
        self.assertTrue(result.startswith("馬大對於信仰追求所具有的積極主動性"))
        self.assertIn("殷勤伺候背後的原動力（十二2）", result)
        self.assertIn("在信仰圈裏佔較重要的地位", result)
        self.assertIn("代表對於權威懇求的姿勢", result)
        self.assertIn("這位能夠與我們感同身受的主", result)
        self.assertIn("欲捉拿耶穌的計謀連結在一起。[89]", result)
        self.assertIn("抓住了最後的寶貴時刻，與道成肉身活在世上的耶穌親近並相交。", result)
        self.assertIn("理性的探討誠然重要，但是信仰如果只重頭腦的理解", result)

        # Heading hierarchy is consistent: main title is ##, all numbered sections are ###
        self.assertIn("\n## 伯大尼的馬利亞：一位全然的敬拜者\n", result)
        self.assertIn("\n### 1. 引言\n", result)
        self.assertIn("\n### 2. 一種極致表現的尊崇\n", result)
        self.assertIn("\n### 3. 一項毫無保留的奉獻\n", result)
        self.assertIn("\n### 4. 一件無意中作成的美事\n", result)
        self.assertIn("\n### 5. 伯大尼的馬利亞在上下文的角色\n", result)

    def test_english_hyphen_dehyphenation_across_pages(self) -> None:
        chunks = [
            "This sentence splits an exam-",
            "ple word across a page break.",
        ]
        self.assertEqual(
            _join_vision_markdown_chunks(chunks),
            "This sentence splits an example word across a page break.\n",
        )

    def test_preserves_short_quoted_continuation_line_after_page_break(self) -> None:
        chunks = [
            "她說道：「這真是",
            "耶穌眼中的美事！」\n\n接著作者繼續說明。",
        ]
        self.assertEqual(
            _join_vision_markdown_chunks(chunks),
            "她說道：「這真是耶穌眼中的美事！」\n\n接著作者繼續說明。\n",
        )


if __name__ == "__main__":
    unittest.main()
