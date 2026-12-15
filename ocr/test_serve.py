"""The pinned reader behind the handler, on a captcha-sized PNG drawn here. The answer must keep
the shape `server/course_evaluations/captcha.py` reads: its frames spell its text the way
`weakest_digit` collapses them."""

from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from PIL import Image, ImageDraw, ImageFont
from serve import digit_reader, make_handler


def drawn(text: str, size: tuple[int, int] = (120, 40)) -> bytes:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((12, 4), text, fill="black", font=ImageFont.load_default(size=28))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def spelled(frames: list[list[object]]) -> str:
    chars: list[str] = []
    previous = ""
    for label, _ in frames:
        if label and label != previous:
            chars.append(str(label))
        previous = str(label)
    return "".join(chars)


class ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(digit_reader()))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1/read"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, body: bytes) -> tuple[int, dict]:
        request = urllib.request.Request(self.url, data=body, headers={"Content-Type": "image/png"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_a_drawn_code_reads_as_digits_its_frames_spell(self) -> None:
        status, answer = self.post(drawn("4729"))
        self.assertEqual(status, 200)
        self.assertEqual(set(answer), {"text", "confidence", "frames"})
        self.assertRegex(answer["text"], r"^[0-9]*$")
        self.assertIsInstance(answer["confidence"], float)
        self.assertTrue(0 <= answer["confidence"] <= 1)
        self.assertTrue(answer["frames"])
        for label, probability in answer["frames"]:
            self.assertIn(label, ["", *"0123456789"])
            self.assertIsInstance(probability, float)
            self.assertTrue(0 <= probability <= 1)
        self.assertEqual(spelled(answer["frames"]), answer["text"])

    def test_what_is_not_a_captcha_is_refused_before_the_model(self) -> None:
        self.assertEqual(self.post(b"GIF89a")[0], 415)
        self.assertEqual(self.post(drawn("1", size=(1024, 16)))[0], 413)


if __name__ == "__main__":
    unittest.main()
