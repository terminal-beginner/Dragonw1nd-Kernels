#!/usr/bin/env python3
"""Offline contract tests for the Telegram distribution uploader."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".github" / "telegram"))
import telegram as tg
import build_info as bi


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        method = self.path.rsplit("/", 1)[-1]
        if self.headers["Content-Type"].startswith("multipart/"):
            mail = BytesParser(policy=policy.default).parsebytes(
                ("Content-Type: " + self.headers["Content-Type"] + "\r\n\r\n").encode() + raw)
            fields = {}
            for part in mail.iter_parts():
                name = part.get_param("name", header="content-disposition")
                fields[name] = (part.get_filename(), part.get_payload(decode=True))
        else:
            fields = json.loads(raw)
        self.server.requests.append((method, fields))
        status = 200
        result = {"ok": True, "result": {"message_id": 1}}
        if method == "sendDocument" and self.server.reject and fields["document"][0].startswith("bad"):
            status, result = 400, {"ok": False, "description": "Test refusal"}
        elif self.server.rate_limit:
            self.server.rate_limit = False
            status, result = 429, {"ok": False, "parameters": {"retry_after": 0}}
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

    def log_message(self, *_):
        pass


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests = []
        self.server.reject = False
        self.server.rate_limit = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.args = argparse.Namespace(
            product="OnePlus 12R 5G", release_type="none", release_tag="", lto="thin",
            optimize_level="O2", kernel_uname="Linux version 5.15.227-android13-Bright-Star+",
            clang_version="Android clang version 23.0.1 (long revision)", ksun_version="33776",
            ksun_commit_url="", feats=["susfs", "ath"], features_json=str(tg.HERE / "features.json"),
            build_start=1798695437, build_time="40m 12s", debug_bundle=False,
            bot_token="test-token", chat_id="-100123", thread_id="12",
            api_base=f"http://127.0.0.1:{self.server.server_port}",
        )
        self.ctx = bi.GitHubContext("terminal-beginner/Dragonw1nd-Kernels", "abcde123456", "abcde12",
                                    "98765", "153", "tester", "dev")
        self.env = patch.dict(os.environ, {"CODENAME": "aston", "OS_SHORT": "oos16",
                                          "OS": "OxygenOS 16", "GITHUB_RUN_ATTEMPT": "2"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def file(self, name, body):
        path = Path(self.dir.name) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return str(path)

    def uploads(self, filenames):
        return tg.uploads_for(bi.collect_files(filenames), tg.build_suffix(self.args, self.ctx))

    def deliver(self, filenames):
        uploads = self.uploads(filenames)
        tg.deliver(self.args, self.ctx, uploads, tg.build_suffix(self.args, self.ctx))
        return uploads

    def test_standard_files_and_exact_checksums(self):
        raw = os.urandom(tg.CHUNK + 33)
        files = [self.file("vendor_boot.img", raw), self.file("gki-modules.tar.gz", b"archive")]
        uploads = self.deliver(files)
        requests = self.server.requests
        self.assertEqual([r[0] for r in requests],
                         ["sendMessage", "sendDocument", "sendDocument", "sendDocument"])
        summary = requests[0][1]
        self.assertEqual(summary["message_thread_id"], 12)
        self.assertIn("Run #153", summary["text"])
        self.assertIn("Clang 23.0.1", summary["text"])
        self.assertNotIn("long revision", summary["text"])
        self.assertEqual(len(summary["reply_markup"]["inline_keyboard"]), 2)
        doc = requests[1][1]
        self.assertEqual(doc["chat_id"][1], b"-100123")
        self.assertEqual(doc["message_thread_id"][1], b"12")
        self.assertEqual(doc["document"], ("vendor_boot-aston-oos16-r153-a2.img", raw))
        self.assertEqual(requests[2][1]["document"][0], "gki-modules-aston-oos16-r153-a2.tar.gz")
        self.assertEqual(requests[3][1]["document"][1].decode(), tg.checksum_text(uploads))
        self.assertIn(hashlib.sha256(raw).hexdigest(), tg.checksum_text(uploads))
        self.assertEqual(Path(files[0]).name, "vendor_boot.img")

    def test_debug_is_single_document_with_digest(self):
        self.args.debug_bundle = True
        self.args.thread_id = ""
        upload = self.deliver([self.file("debug.zip", b"debug")])[0]
        self.assertEqual(len(self.server.requests), 1)
        method, fields = self.server.requests[0]
        self.assertEqual(method, "sendDocument")
        self.assertNotIn("message_thread_id", fields)
        self.assertIn(upload.sha256.encode(), fields["caption"][1])

    def test_rate_limit_is_retried(self):
        self.server.rate_limit = True
        with patch.object(tg.time, "sleep") as sleep:
            self.deliver([self.file("boot.img", b"boot")])
        sleep.assert_called_once_with(1)
        self.assertEqual([x[0] for x in self.server.requests],
                         ["sendMessage", "sendMessage", "sendDocument", "sendDocument"])

    def test_partial_failure_does_not_drop_remaining_docs(self):
        self.server.reject = True
        self.deliver([self.file("bad.img", b"bad"), self.file("good.img", b"good")])
        requests = self.server.requests
        self.assertEqual([x[0] for x in requests],
                         ["sendMessage", "sendDocument", "sendDocument", "sendDocument", "sendMessage"])
        self.assertNotIn(b"bad-aston", requests[3][1]["document"][1])
        self.assertIn(b"good-aston", requests[3][1]["document"][1])
        self.assertIn("bad-aston", requests[4][1]["text"])

    def test_names_differ_across_attempts_and_collision(self):
        files = [self.file("a/boot.img", b"a"), self.file("b/boot.img", b"b")]
        first = self.uploads(files)
        self.assertNotEqual(first[0].filename, first[1].filename)
        with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "3"}):
            self.assertNotEqual(first[0].filename, self.uploads(files)[0].filename)

    def test_timeout_not_retried(self):
        with patch.object(tg.urllib.request, "urlopen", side_effect=TimeoutError) as opener:
            self.assertFalse(tg.Telegram(self.args).message("hello"))
        opener.assert_called_once()

    def test_html_escaped(self):
        self.args.product = "A < B & C"
        text, _ = tg.build_message(self.args, self.ctx, [])
        self.assertIn("A &lt; B &amp; C", text)


if __name__ == "__main__":
    unittest.main()
