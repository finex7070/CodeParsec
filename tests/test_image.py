"""Tests for the image reader: header sizes, `codeparsec image`, and the PostToolUse swap of large images."""
import base64
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from PIL import Image  # noqa: E402

from codeparsec.core import config, paths  # noqa: E402
from codeparsec.engine import hooks, image  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402


def png_bytes(width: int, height: int, fmt: str = "PNG") -> bytes:
    img = Image.new("RGB", (width, height), (30, 90, 200))
    for x in range(0, width, 50):
        img.paste((200, 30, 30), (x, 0, x + 3, height))
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


def opened(path) -> tuple[tuple[int, int], str]:
    with Image.open(path) as img:
        return img.size, img.format


def read_response(data: bytes, media: str = "image/png") -> dict:
    w, h = Image.open(io.BytesIO(data)).size
    return {"type": "image", "file": {"base64": base64.b64encode(data).decode(), "type": media, "originalSize": len(data),
                                      "dimensions": {"originalWidth": w, "originalHeight": h,
                                                     "displayWidth": w, "displayHeight": h}}}


class HomeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        paths.ensure_dir(paths.data_home())

    def tearDown(self):
        if self._home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._home
        self._tmp.cleanup()


class HeaderSizeTest(HomeTest):
    def test_sizes_of_common_formats(self):
        for fmt in ("PNG", "JPEG", "GIF", "WEBP"):
            with self.subTest(fmt=fmt):
                self.assertEqual(image.header_size(png_bytes(321, 123, fmt)), (321, 123))

    def test_lossless_webp_and_files(self):
        img = Image.new("RGBA", (77, 55))
        buf = io.BytesIO()
        img.save(buf, "WEBP", lossless=True)
        self.assertEqual(image.header_size(buf.getvalue()), (77, 55))
        path = self.tmp / "a.png"
        path.write_bytes(png_bytes(2600, 1500))
        self.assertEqual(image.file_size(path), (2600, 1500))

    def test_unknown_or_missing(self):
        self.assertIsNone(image.header_size(b"hello world, not an image at all"))
        self.assertIsNone(image.header_size(b"\x89PNG\r\n\x1a\n"))
        self.assertIsNone(image.file_size(self.tmp / "missing.png"))

    def test_tokens_and_fit(self):
        self.assertEqual(image.tokens(2576, 1449), 4976)
        self.assertEqual(image.fit(2576, 1449, 1568), (1568, 882))
        self.assertEqual(image.fit(800, 600, 1568), (800, 600))


class CommandTest(HomeTest):
    def test_scales_several_files_into_the_cache(self):
        (self.tmp / "big.png").write_bytes(png_bytes(2600, 1500))
        (self.tmp / "photo.jpg").write_bytes(png_bytes(1000, 3000, "JPEG"))
        code, text = image.command(["big.png", "photo.jpg"], str(self.tmp), 1568)
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertIn("big.png 2600x1500 -> 1568x905: ", lines[0])
        self.assertIn("photo.jpg 1000x3000 -> 523x1568: ", lines[1])
        out = [Path(line.rsplit(": ", 1)[1]) for line in lines]
        self.assertTrue(all(p.parent == paths.cache_home() / "images" for p in out))
        self.assertEqual(opened(out[0]), ((1568, 905), "PNG"))
        self.assertEqual(opened(out[1]), ((523, 1568), "JPEG"))

    def test_crop_at_full_resolution_and_max(self):
        (self.tmp / "big.png").write_bytes(png_bytes(2600, 1500))
        code, text = image.command(["big.png", "--crop", "100,200,600,300"], str(self.tmp), 1568)
        self.assertEqual(code, 0)
        self.assertIn("crop 100,200,600,300 -> 600x300", text)
        self.assertEqual(opened(text.rsplit(": ", 1)[1])[0], (600, 300))
        code, text = image.command(["big.png", "--crop", "2000,0,5000,1500", "--max", "400"], str(self.tmp), 1568)
        self.assertIn("crop 2000,0,600,1500 -> 160x400", text)                  # clamped to the image, capped at --max
        code, text = image.command(["big.png", "--crop", "3000,0,10,10"], str(self.tmp), 1568)
        self.assertIn("outside the image", text)

    def test_small_image_missing_file_and_bad_options(self):
        (self.tmp / "small.png").write_bytes(png_bytes(800, 600))
        code, text = image.command(["small.png"], str(self.tmp), 1568)
        self.assertEqual(code, 0)
        self.assertIn("already within 1568 px", text)
        self.assertEqual(image.command(["missing.png"], str(self.tmp), 1568)[0], 1)
        (self.tmp / "text.png").write_text("not an image")
        self.assertIn("not an image", image.command(["text.png"], str(self.tmp), 1568)[1])
        self.assertEqual(image.command([], str(self.tmp), 1568)[0], 2)
        self.assertEqual(image.command(["small.png", "--crop", "1,2,3"], str(self.tmp), 1568)[0], 2)
        self.assertEqual(image.command(["small.png", "--max", "x"], str(self.tmp), 1568)[0], 2)

    def test_old_copies_are_pruned(self):
        old = paths.ensure_dir(paths.cache_home() / "images") / "old.png"
        old.write_bytes(b"x")
        os.utime(old, (1, 1))
        self.assertEqual(image.prune(), 1)
        self.assertFalse(old.exists())

    def test_without_pillow_the_command_says_why(self):
        original = image.pillow
        image.pillow = lambda: (None, "No module named 'PIL'")
        try:
            code, text = image.command(["a.png"], str(self.tmp), 1568)
            self.assertEqual(code, 1)
            self.assertIn("Pillow", text)
            self.assertIsNone(image.scale_response(read_response(png_bytes(2600, 1500)), 1600, 1568))
        finally:
            image.pillow = original


class HookTest(HomeTest):
    def setUp(self):
        super().setUp()
        self.engine = Engine()
        self.engine.register("s1", str(self.tmp))
        self.path = str(self.tmp / "shot.png")

    def tearDown(self):
        self.engine.close_store()
        self.engine.close_sessions_index()
        super().tearDown()

    def post(self, response, **tool_input):
        return hooks.post_tool_use(self.engine, {"session_id": "s1", "cwd": str(self.tmp), "tool_name": "Read",
                                                 "tool_input": {"file_path": self.path, **tool_input},
                                                 "tool_response": response})

    def test_large_image_is_swapped_in_the_same_shape(self):
        response = read_response(png_bytes(2576, 1449))
        answer = self.post(response)["hookSpecificOutput"]
        updated = answer["updatedToolOutput"]
        self.assertEqual(set(updated), set(response))
        self.assertEqual(set(updated["file"]), set(response["file"]))
        data = base64.b64decode(updated["file"]["base64"])
        self.assertEqual(image.header_size(data), (1568, 882))
        self.assertEqual(updated["file"]["type"], "image/png")
        self.assertEqual((updated["file"]["dimensions"]["displayWidth"], updated["file"]["dimensions"]["displayHeight"]), (1568, 882))
        self.assertEqual(answer["additionalContext"],
                         f'[CodeParsec: image 2576x1449 scaled to 1568x882 (coordinates x1.64 for the original). Full: codeparsec image "{self.path}" --full; detail: --crop x,y,w,h]')
        self.assertEqual(response["file"]["dimensions"]["displayWidth"], 2576)          # the input stays untouched
        events = [json.loads(line) for line in (paths.data_home() / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
        scaled = [e for e in events if e["event"] == "image_scaled"]
        self.assertEqual(scaled[0]["tokens_saved"], image.tokens(2576, 1449) - image.tokens(1568, 882))

    def test_full_copy_is_not_scaled(self):
        source = self.tmp / "shot.png"
        source.write_bytes(png_bytes(2600, 1500))
        code, text = image.command([str(source), "--full"], str(self.tmp), 1568)
        self.assertEqual(code, 0)
        self.assertIn("shot.png 2600x1500 full: ", text)
        copy_path = text.rsplit(": ", 1)[1].strip()
        self.assertEqual(image.file_size(Path(copy_path)), (2600, 1500))
        self.assertTrue(image.is_own_copy(copy_path))
        self.assertFalse(image.is_own_copy(str(source)))
        answer = hooks.post_tool_use(self.engine, {"session_id": "s1", "cwd": str(self.tmp), "tool_name": "Read",
                                                   "tool_input": {"file_path": copy_path},
                                                   "tool_response": read_response(png_bytes(2600, 1500))})
        self.assertEqual(answer, {})                                                     # a Read of the copy stays full

    def test_jpeg_stays_jpeg(self):
        updated = self.post(read_response(png_bytes(3000, 2000, "JPEG"), "image/jpeg"))["hookSpecificOutput"]["updatedToolOutput"]
        self.assertEqual(updated["file"]["type"], "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(updated["file"]["base64"]))).format, "JPEG")

    def test_small_forced_and_switched_off_pass(self):
        self.assertEqual(self.post(read_response(png_bytes(1600, 900))), {})            # at the threshold
        big = read_response(png_bytes(2600, 1500))
        self.assertEqual(self.post(big, offset=1), {})                                   # forced full image
        self.assertEqual(self.post(big, limit=10), {})
        config.set_value("switches", "image_reader", False)
        self.engine.refresh_resolutions()
        self.assertEqual(self.post(big), {})

    def test_threshold_setting_and_missing_dimensions(self):
        config.set_value("image_reader", "scale_above", 3000)
        self.engine.refresh_resolutions()
        self.assertEqual(self.post(read_response(png_bytes(2600, 1500))), {})
        config.set_value("image_reader", "scale_above", 1000)
        config.set_value("image_reader", "target_edge", 800)
        self.engine.refresh_resolutions()
        response = read_response(png_bytes(1200, 600))
        del response["file"]["dimensions"]                                               # size from the header instead
        updated = self.post(response)["hookSpecificOutput"]["updatedToolOutput"]
        self.assertEqual(image.header_size(base64.b64decode(updated["file"]["base64"])), (800, 400))
        self.assertNotIn("dimensions", updated["file"])

    def test_text_reads_and_broken_images_are_left_alone(self):
        broken = {"type": "image", "file": {"base64": base64.b64encode(b"\x89PNG\r\n\x1a\nbroken").decode(),
                                            "type": "image/png", "dimensions": {"displayWidth": 3000, "displayHeight": 2000}}}
        self.assertEqual(self.post(broken), {})


if __name__ == "__main__":
    unittest.main()
