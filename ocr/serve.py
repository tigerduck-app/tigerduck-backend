"""Reads the course evaluation captcha: ddddocr's default model limited to
digits, behind `POST /v1/read` on the backend's internal network. It answers
what the model read and, for each CTC frame, its most likely label with that
label's probability; the backend decides whether to trust the read
(server/course_evaluations/captcha.py)."""

from __future__ import annotations

import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import ddddocr
import numpy as np

PORT = 40003
MAX_BODY_BYTES = 64 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def captcha_sized(image: bytes) -> bool:
    """ddddocr scales an image to 64 pixels high keeping its shape, so a long
    thin PNG would take gigabytes; the backend applies the same bounds."""
    if len(image) < 24 or image[12:16] != b"IHDR":
        return False
    width, height = struct.unpack(">II", image[16:24])
    return 16 <= height <= 512 and 16 <= width <= 1024 and width <= 16 * height


def make_handler(ocr: ddddocr.DdddOcr) -> type[BaseHTTPRequestHandler]:
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                self.send(200, {"status": "ok"})
            else:
                self.send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != "/v1/read":
                return self.send(404, {"error": "not_found"})
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.send(411, {"error": "length_required"})
            if not 0 < length <= MAX_BODY_BYTES:
                return self.send(413, {"error": "too_large"})
            image = self.rfile.read(length)
            if not image.startswith(PNG_SIGNATURE):
                return self.send(415, {"error": "not_png"})
            if not captcha_sized(image):
                return self.send(413, {"error": "too_large"})
            try:
                # One model, shared by the server's threads.
                with lock:
                    result = ocr.classification(image, probability=True)
            except Exception:  # noqa: BLE001 - ddddocr documents no exception types
                return self.send(422, {"error": "unreadable"})
            # The model's whole charset is 8,210 labels; each frame's best one
            # is all the backend reads.
            probabilities = np.asarray(result["probabilities"], dtype=float)
            probabilities = probabilities.reshape(probabilities.shape[0], -1)
            best = probabilities.argmax(axis=1)
            self.send(200, {
                "text": result["text"],
                "confidence": float(result["confidence"]),
                "frames": [
                    [result["charset"][i], float(row[i])] for i, row in zip(best, probabilities)
                ],
            })

        def send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def digit_reader() -> ddddocr.DdddOcr:
    ocr = ddddocr.DdddOcr(show_ad=False)
    ocr.set_ranges("0123456789")
    return ocr


def main() -> None:
    # Only the backend's internal network reaches the container.
    server = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(digit_reader()))
    print(f"captcha-ocr on :{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
