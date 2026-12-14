from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from production.dashboard_server import create_server, sanitize_filename

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class DashboardServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server, self.state = create_server(self.root, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, resp_headers, data

    def test_dashboard_starts_and_serves_ui_and_health(self):
        status, headers, data = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"Memecoin Clipping Agent", data)

        status_h, _, data_h = self._req("GET", "/api/health")
        self.assertEqual(status_h, 200)
        self.assertEqual(json.loads(data_h)["status"], "ok")

    def test_filename_sanitization_and_invalid_extension_error(self):
        self.assertEqual(sanitize_filename(r"C:\fakepath\my clip!!.mp4"), "my clip__.mp4")
        with self.assertRaises(ValueError):
            sanitize_filename("notes.txt")

        status, _, data = self._req(
            "POST",
            "/api/jobs/create",
            body=json.dumps({"mode": "manual", "filename": "bad.txt"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertIn("Unsupported video format", json.loads(data)["error"])

    def test_large_chunked_upload_and_job_reopen(self):
        status, _, data = self._req(
            "POST",
            "/api/jobs/create",
            body=json.dumps({"mode": "automatic", "filename": "../../large_demo.mp4", "campaign_brief": "Track $SOL"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)
        created = json.loads(data)
        job_id = created["job_id"]
        self.assertEqual(created["filename"], "large_demo.mp4")

        # Stream 2.5 MB in chunks via HTTP without buffering a single 2.5 MB object on server
        total_size = 2_500_000
        chunk = b"0" * 65_536
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.putrequest("POST", created["upload_url"])
        conn.putheader("Content-Length", str(total_size))
        conn.endheaders()
        sent = 0
        while sent < total_size:
            part = chunk[: min(len(chunk), total_size - sent)]
            conn.send(part)
            sent += len(part)
        resp = conn.getresponse()
        up_data = json.loads(resp.read())
        conn.close()

        self.assertEqual(resp.status, 200)
        self.assertEqual(up_data["bytes_written"], total_size)
        self.assertEqual(Path(up_data["source_video"]).stat().st_size, total_size)

        # Reopen job list and detail
        st_list, _, list_raw = self._req("GET", "/api/jobs")
        self.assertEqual(st_list, 200)
        self.assertEqual(json.loads(list_raw)["jobs"][0]["job_id"], job_id)

        st_det, _, det_raw = self._req("GET", f"/api/jobs/{job_id}")
        self.assertEqual(st_det, 200)
        self.assertEqual(json.loads(det_raw)["stage"], "ready_to_analyze")

    def test_automatic_and_manual_dispatch_via_dashboard(self):
        for mode in ("automatic", "manual"):
            _, _, c_raw = self._req(
                "POST",
                "/api/jobs/create",
                body=json.dumps({"mode": mode, "filename": "clip.mp4", "no_render": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            job_id = json.loads(c_raw)["job_id"]
            self._req("POST", f"/api/jobs/{job_id}/upload", body=b"fake_mp4_bytes", headers={"Content-Length": "14"})

            with patch("production.dashboard_server.coord.run_job") as run_mock:
                run_mock.side_effect = lambda m, src, **kw: kw["job"].transition("completed")
                st_start, _, _ = self._req("POST", f"/api/jobs/{job_id}/start")
                self.assertEqual(st_start, 202)
                for _ in range(30):
                    _, _, det_raw = self._req("GET", f"/api/jobs/{job_id}")
                    if json.loads(det_raw)["manifest"]["status"] == "completed":
                        break
                    time.sleep(0.05)
                self.assertTrue(run_mock.called)
                self.assertEqual(run_mock.call_args.args[0], mode)


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for end-to-end dashboard test")
class DashboardEndToEndTests(unittest.TestCase):
    def test_real_manual_job_upload_results_range_preview_and_edit_plan_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "input.mp4"
            subprocess.run([
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3",
                "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(sample),
            ], check=True)

            server, _ = create_server(root, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                conn.request(
                    "POST",
                    "/api/jobs/create",
                    body=json.dumps({"mode": "manual", "filename": "clip.mp4", "campaign_brief": "Mention $PEPE"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                created = json.loads(conn.getresponse().read())
                job_id = created["job_id"]

                video_bytes = sample.read_bytes()
                conn.request("POST", created["upload_url"], body=video_bytes, headers={"Content-Length": str(len(video_bytes))})
                self.assertEqual(conn.getresponse().status, 200)

                conn.request("POST", created["start_url"])
                self.assertEqual(conn.getresponse().status, 202)

                detail = {}
                for _ in range(120):
                    conn.request("GET", f"/api/jobs/{job_id}")
                    detail = json.loads(conn.getresponse().read())
                    if detail["manifest"]["status"] in {"completed", "failed"}:
                        break
                    time.sleep(0.25)

                self.assertEqual(detail["manifest"]["status"], "completed")
                self.assertIsNotNone(detail["video_analysis"])
                self.assertIsNotNone(detail["edit_plan"])
                self.assertEqual(detail["edit_plan"]["campaign_compliance"]["mandatory_messages"], ["Mention $PEPE"])

                # HTTP Range preview on source video
                conn.request("GET", f"/api/jobs/{job_id}/source", headers={"Range": "bytes=0-1023"})
                r_resp = conn.getresponse()
                r_body = r_resp.read()
                self.assertEqual(r_resp.status, 206)
                self.assertEqual(len(r_body), 1024)

                # Download edit_plan.json
                ep_file = next(f for f in detail["files"] if f["name"] == "edit_plan.json")
                conn.request("GET", ep_file["download_url"])
                dl_resp = conn.getresponse()
                dl_body = dl_resp.read()
                self.assertEqual(dl_resp.status, 200)
                self.assertIn("attachment", dl_resp.getheader("Content-Disposition", ""))
                self.assertEqual(json.loads(dl_body)["job_id"], job_id)
                conn.close()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
