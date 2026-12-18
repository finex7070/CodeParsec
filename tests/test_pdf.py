"""Tests for the PDF reader: the PostToolUse swap of a PDF for its text and `codeparsec pdf`."""
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from PIL import Image  # noqa: E402

from codeparsec.core import config, paths  # noqa: E402
from codeparsec.engine import commands, hooks, image, pdf  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402


def make_pdf(pages: list[bytes]) -> bytes:
    """A minimal PDF, one content stream per page, Helvetica as /F1."""
    n = len(pages)
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>".encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, content in enumerate(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {5 + 2 * i} 0 R >>".encode())
        objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs):
        offsets.append(len(out))
        out += f"{i + 1} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def text_page(tag: str, lines: int = 12) -> bytes:
    body = [f"({tag} line {j}:   some    words of handout text here) Tj T*" for j in range(lines)]
    return ("BT /F1 11 Tf 50 800 Td 14 TL\n" + "\n".join(body) + "\nET").encode()


def drawing_page() -> bytes:
    lines = [f"{50 + i * 20} 100 m 300 {700 - i * 25} l S" for i in range(15)]
    return ("2 w\n" + "\n".join(lines) + "\n100 300 200 200 re S\nBT /F1 14 Tf 60 760 Td (Figure 1) Tj ET").encode()


def read_response(path: Path) -> dict:
    data = path.read_bytes()
    return {"type": "pdf", "file": {"filePath": str(path), "base64": base64.b64encode(data).decode(), "originalSize": len(data)}}


class HomeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        paths.ensure_dir(paths.data_home())
        self.doc = self.tmp / "handout.pdf"
        self.doc.write_bytes(make_pdf([text_page("P1"), text_page("P2"), drawing_page(), text_page("P4")]))

    def tearDown(self):
        if self._home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._home
        self._tmp.cleanup()


class TextTest(HomeTest):
    def test_collapse_and_pages(self):
        self.assertEqual(pdf.collapse("  a   b \r\n\r\n\tc  d  \n"), "a b\nc d")
        self.assertEqual(pdf.parse_pages("1,3-5,4"), [1, 3, 4, 5])
        for bad in ("0", "3-1", "x", "1,,2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pdf.parse_pages(bad)

    def test_text_response(self):
        updated, info = pdf.text_response(read_response(self.doc), 200, 100)
        self.assertEqual(updated["type"], "text")
        content = updated["file"]["content"]
        self.assertTrue(content.startswith("--- page 1 ---\nP1 line 0: some words of handout text here\n"))
        self.assertIn("--- page 3 ---\nFigure 1\n--- page 4 ---", content)
        self.assertEqual(updated["file"]["numLines"], content.count("\n") + 1)
        self.assertEqual(updated["file"]["filePath"], str(self.doc))
        self.assertEqual((info["pages"], info["visual"]), (4, [3]))
        self.assertEqual(info["tokens_after"], len(content) // 4)
        self.assertEqual(info["tokens_before"], pdf.page_tokens(pdf.page_texts(pdf.pdfium()[0], str(self.doc))))

    def test_mostly_visual_too_many_pages_and_broken(self):
        scan = self.tmp / "scan.pdf"
        scan.write_bytes(make_pdf([drawing_page(), drawing_page(), text_page("P3")]))
        self.assertIsNone(pdf.text_response(read_response(scan), 200, 100))
        self.assertIsNone(pdf.text_response(read_response(self.doc), 200, 3))
        broken = {"type": "pdf", "file": {"base64": base64.b64encode(b"%PDF-1.4 broken").decode()}}
        self.assertIsNone(pdf.text_response(broken, 200, 100))
        self.assertIsNone(pdf.text_response({"type": "text", "file": {}}, 200, 100))


class CommandTest(HomeTest):
    def test_text_of_chosen_pages(self):
        code, text = pdf.command(["handout.pdf", "--pages", "2,9"], str(self.tmp))
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertEqual(lines[0], "handout.pdf: 4 pages (no page 9)")
        self.assertEqual(lines[1], "--- page 2 ---")
        self.assertEqual(lines[2], "P2 line 0: some words of handout text here")
        self.assertNotIn("P1 line", text)
        code, text = pdf.command(["handout.pdf"], str(self.tmp))
        self.assertEqual(text.count("--- page "), 4)

    def test_images_render_pages_into_the_cache(self):
        code, text = pdf.command(["handout.pdf", "--pages", "1,3", "--images"], str(self.tmp))
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertEqual(lines[0], "handout.pdf: 4 pages")
        self.assertTrue(lines[1].startswith("page 1 1108x1568: "))
        self.assertTrue(lines[2].startswith("page 3 1108x1568: "))
        out = Path(lines[2].split(": ", 1)[1])
        self.assertEqual(out.parent, paths.cache_home() / "pdf")
        with Image.open(out) as img:
            self.assertEqual((img.size, img.format), ((1108, 1568), "PNG"))
        code, text = pdf.command(["handout.pdf", "--pages", "3", "--images", "--max", "400"], str(self.tmp))
        self.assertIn("page 3 283x400: ", text)

    def test_full_copy_missing_bad_options_and_pruning(self):
        code, text = pdf.command(["handout.pdf", "--full"], str(self.tmp))
        self.assertEqual(code, 0)
        copy_path = Path(text.split("full: ", 1)[1])
        self.assertEqual(copy_path.read_bytes(), self.doc.read_bytes())
        self.assertEqual(pdf.command(["missing.pdf"], str(self.tmp))[0], 1)
        (self.tmp / "not.pdf").write_text("hello")
        self.assertIn("not a PDF", pdf.command(["not.pdf"], str(self.tmp))[1])
        self.assertEqual(pdf.command([], str(self.tmp))[0], 2)
        self.assertEqual(pdf.command(["handout.pdf", "--pages", "x"], str(self.tmp))[0], 2)
        self.assertEqual(pdf.command(["handout.pdf", "--max", "8"], str(self.tmp))[0], 2)
        os.utime(copy_path, (1, 1))
        self.assertEqual(pdf.prune(), 1)

    def test_without_pypdfium2_the_command_says_why(self):
        original = pdf.pdfium
        pdf.pdfium = lambda: (None, "No module named 'pypdfium2'")
        try:
            code, text = pdf.command(["handout.pdf"], str(self.tmp))
            self.assertEqual(code, 1)
            self.assertIn("pypdfium2", text)
            self.assertIsNone(pdf.text_response(read_response(self.doc), 200, 100))
        finally:
            pdf.pdfium = original


class HookTest(HomeTest):
    def setUp(self):
        super().setUp()
        self.engine = Engine()
        self.engine.register("s1", str(self.tmp))

    def tearDown(self):
        self.engine.close_store()
        self.engine.close_sessions_index()
        super().tearDown()

    def post(self, response, path=None, **tool_input):
        return hooks.post_tool_use(self.engine, {"session_id": "s1", "cwd": str(self.tmp), "tool_name": "Read",
                                                 "tool_input": {"file_path": str(path or self.doc), **tool_input},
                                                 "tool_response": response})

    def test_pdf_is_swapped_for_text(self):
        answer = self.post(read_response(self.doc))["hookSpecificOutput"]
        updated = answer["updatedToolOutput"]
        self.assertEqual(set(updated), {"type", "file"})
        self.assertEqual(set(updated["file"]), {"filePath", "content", "numLines", "startLine", "totalLines"})
        events = [json.loads(line) for line in (paths.data_home() / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
        ev = next(e for e in events if e["event"] == "pdf_text")
        self.assertEqual((ev["pages"], ev["visual_pages"]), (4, 1))
        self.assertEqual(ev["tokens_saved"], ev["tokens_before"] - ev["tokens_after"])
        self.assertEqual(answer["additionalContext"],
                         f'[CodeParsec: PDF 4 pages as text. Page 3 visual. '
                         f'Page image: codeparsec pdf "{self.doc}" --pages 3 --images | original: codeparsec pdf "{self.doc}" --full]')

    def test_note_without_visual_pages(self):
        plain = self.tmp / "plain.pdf"
        plain.write_bytes(make_pdf([text_page("P1")]))
        note = self.post(read_response(plain), plain)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("PDF 1 page as text", note)
        self.assertIn(f'Page image: codeparsec pdf "{plain}" --pages <n> --images | original:', note)

    def test_explicit_pages_scans_and_switch_off_pass(self):
        response = read_response(self.doc)
        self.assertEqual(self.post(response, pages="1-2"), {})
        scan = self.tmp / "scan.pdf"
        scan.write_bytes(make_pdf([drawing_page(), drawing_page(), text_page("P3")]))
        self.assertEqual(self.post(read_response(scan), scan), {})
        config.set_value("pdf_reader", "min_page_chars", 5)
        self.engine.refresh_resolutions()
        self.assertNotIn("visual",self.post(response)["hookSpecificOutput"]["additionalContext"])
        config.set_value("switches", "pdf_reader", False)
        self.engine.refresh_resolutions()
        self.assertEqual(self.post(response), {})

    def test_own_copies_are_left_alone(self):
        code, text = pdf.command(["handout.pdf", "--full"], str(self.tmp))
        copy_path = text.split("full: ", 1)[1]
        self.assertEqual(self.post(read_response(Path(copy_path)), copy_path), {})
        code, text = pdf.command(["handout.pdf", "--pages", "3", "--images"], str(self.tmp))
        page_png = text.splitlines()[1].split(": ", 1)[1]
        self.assertTrue(image.is_own_copy(page_png))
        with Image.open(page_png) as img:
            img.resize((2600, 3600)).save(page_png)                                     # large enough to be scaled
        data = Path(page_png).read_bytes()
        big = {"type": "image", "file": {"base64": base64.b64encode(data).decode(), "type": "image/png",
                                         "dimensions": {"displayWidth": 2600, "displayHeight": 3600}}}
        self.assertEqual(self.post(big, page_png), {})
        self.assertIn("updatedToolOutput", self.post(big, self.tmp / "other.png")["hookSpecificOutput"])

    def test_command_respects_the_switch(self):
        self.assertEqual(commands.run(self.engine, ["pdf", "handout.pdf", "--pages", "1"], str(self.tmp))[0], 0)
        config.set_value("switches", "pdf_reader", False)
        self.engine.refresh_resolutions()
        code, text = commands.run(self.engine, ["pdf", "handout.pdf"], str(self.tmp))
        self.assertEqual((code, text), (1, "The PDF reader is switched off (switch pdf_reader)."))


if __name__ == "__main__":
    unittest.main()
