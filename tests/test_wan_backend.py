from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from mmv.render import CATALOG, get_backend
from mmv.wan_backend import WaveSpeedWanBackend, to_wan_prompt
from webapp.mondo_web import create_app


class WanBackendTests(unittest.TestCase):
    def test_registry_capabilities_and_math(self):
        self.assertIn("wan_2_6", CATALOG)
        backend = get_backend("wan_2_6")
        self.assertIsInstance(backend, WaveSpeedWanBackend)
        caps = backend.capabilities()
        self.assertEqual(caps["backend"], "wan_2_6")
        self.assertEqual(caps["resolutions"], ["720p", "1080p"])
        # WaveSpeed's reference-to-video takes 5 or 10 s, up to three files, and no square size.
        self.assertEqual(caps["frame_lattice"]["allowed_seconds"], [5, 10])
        self.assertEqual(caps["max_reference_images"], 3)
        self.assertEqual(caps["aspect_ratios"], ["16:9", "9:16"])

        # Snapping: 100 frames (4.17s) snaps up to 5s (120 frames); 150 frames snaps to 10s (240 frames)
        self.assertEqual(backend.snap_gen_frames(100), 120)
        self.assertEqual(backend.duration_input_for(120), 5.0)
        self.assertEqual(backend.snap_gen_frames(150), 240)
        self.assertEqual(backend.duration_input_for(240), 10.0)

        # Resolution & cost
        self.assertEqual(backend.plan_resolution(16, 9, resolution="720p"), (1280, 720))
        self.assertEqual(backend.plan_resolution(16, 9, resolution="1080p"), (1920, 1080))
        # No square size: a square request is planned at the shape the clip will really have.
        square = backend.plan_resolution(1, 1, resolution="720p")
        self.assertIn(square, [(1280, 720), (720, 1280)])
        self.assertEqual(backend.size_for("720p", backend.nearest_aspect(*square)), f"{square[0]}*{square[1]}")
        self.assertEqual(backend.cost_for(5.0, "720p"), 0.5)
        self.assertEqual(backend.cost_for(10.0, "1080p"), 1.5)
        # With references the published rate card bills the duration plus 5 s: $1.00 for 5 s at 720p, $2.25 for 10 s at 1080p.
        self.assertEqual(backend.cost_for(5.0, "720p", 1), 1.0)
        self.assertEqual(backend.cost_for(10.0, "1080p", 3), 2.25)
        request = backend.build_request(prompt="character1 walks", duration_input=5, resolution="1080p",
                                        aspect_ratio="9:16", image_urls=["https://cdn.example.invalid/a.png"], seed=3)
        self.assertEqual(request, {"prompt": "character1 walks", "duration": 5, "size": "1080*1920",
                                   "enable_prompt_expansion": False,
                                   "reference_files": ["https://cdn.example.invalid/a.png"], "seed": 3})

    def test_to_wan_prompt_translates_house_tags(self):
        house = (
            "subject_definitions:\n"
            "<Subject 1> is <Picture 1> (Ada).\n"
            "<Audio 1> is music.\n\n"
            "summary:\nSlow calm walk.\n\n"
            "detailed_description:\n"
            "[Shot 1] At 00:00.0, <Subject 1> walks slowly beside <Audio 1>.\n\n"
            "overall_soundscape:\nSoft crickets."
        )
        translated = to_wan_prompt(house, 5)
        self.assertIn("character1", translated)
        self.assertNotIn("@Image", translated)
        self.assertIn("Subject 1", translated)
        self.assertIn("the music", translated)
        self.assertNotIn("<Picture 1>", translated)
        self.assertNotIn("<Subject 1>", translated)

    def test_mock_render_t2v_and_r2v_with_upload_cache(self):
        requests = []

        class MockWanHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                if self.path == "/media/upload/binary":
                    requests.append((self.path, None))
                    body = {"data": {"download_url": "https://cdn.example.invalid/ref1.png"}}
                else:
                    body_in = json.loads(raw.decode("utf-8"))
                    requests.append((self.path, body_in))
                    body = {"data": {"id": "wan-job-1"}}
                out = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):
                if self.path == "/predictions/wan-job-1/result":
                    base = f"http://127.0.0.1:{self.server.server_port}"
                    out = json.dumps({"data": {"status": "completed", "outputs": [f"{base}/clip.mp4"]}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                elif self.path == "/clip.mp4":
                    payload = b"ftypmp42-mock-wan-video"
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), MockWanHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                ref = tmp_path / "ref.png"
                ref.write_bytes(b"fake-png")
                out_dir = tmp_path / "renders"

                with patch.dict(os.environ, {"WAVESPEED_BASE_URL": f"http://127.0.0.1:{server.server_port}", "WAVESPEED_API_KEY": "test-wan-key"}):
                    backend = WaveSpeedWanBackend()
                    # T2V call (0 references)
                    t2v = backend.generate(prompt="Calm garden", duration_input=5, resolution="720p", out_dir=out_dir, poll_s=0.01)
                    self.assertTrue(Path(t2v["video"]).is_file())
                    self.assertEqual(requests[-1][0], "/alibaba/wan-2.6/text-to-video")

                    # R2V lifecycle with upload caching across two segments
                    backend.open_render(slug="test", out_dir=out_dir, cast_sheets=[("ada", ref)])
                    seg1 = backend.render_segment(segment_id="seg000", prompt="Ada walks", duration_input=5, width=1280, height=720, seed=7, images=[("ada", ref)])
                    seg2 = backend.render_segment(segment_id="seg001", prompt="Ada pauses", duration_input=5, width=1280, height=720, seed=8, images=[("ada", ref)])
                    backend.close_render()
                    self.assertEqual(seg1["backend"], "wan_2_6")
                    self.assertTrue(Path(seg2["video"]).is_file())
                    upload_calls = [r for r in requests if r[0] == "/media/upload/binary"]
                    self.assertEqual(len(upload_calls), 1)
                    r2v_calls = [r for r in requests if r[0] == "/alibaba/wan-2.6/reference-to-video"]
                    self.assertEqual(len(r2v_calls), 2)
                    self.assertEqual(r2v_calls[0][1]["seed"], 7)
                    self.assertEqual(r2v_calls[0][1]["reference_files"], ["https://cdn.example.invalid/ref1.png"])
                    self.assertNotIn("images", r2v_calls[0][1])
                    receipt = json.loads((out_dir / "seg000.wan-request.json").read_text())
                    self.assertEqual(receipt["request_id"], "wan-job-1")

                    # A later run with the same inputs fetches the accepted job instead of paying again.
                    backend.open_render(slug="test", out_dir=out_dir, cast_sheets=[("ada", ref)])
                    backend.render_segment(segment_id="seg000", prompt="Ada walks", duration_input=5, width=1280, height=720, seed=7, images=[("ada", ref)])
                    self.assertEqual(len([r for r in requests if r[0] == "/alibaba/wan-2.6/reference-to-video"]), 2)
                    # Changed inputs set the old receipt aside and submit anew.
                    backend.render_segment(segment_id="seg000", prompt="Ada runs", duration_input=5, width=1280, height=720, seed=7, images=[("ada", ref)])
                    backend.close_render()
                    self.assertEqual(len([r for r in requests if r[0] == "/alibaba/wan-2.6/reference-to-video"]), 3)
                    self.assertTrue((out_dir / "seg000.wan-request.superseded-1.json").is_file())

                    # A submission whose reply never arrived may be billed: it is never sent again blind.
                    (out_dir / "seg000.wan-request.json").write_text(json.dumps(
                        {**json.loads((out_dir / "seg000.wan-request.json").read_text()), "request_id": ""}))
                    backend.open_render(slug="test", out_dir=out_dir, cast_sheets=[("ada", ref)])
                    with self.assertRaisesRegex(Exception, "no known outcome"):
                        backend.render_segment(segment_id="seg000", prompt="Ada runs", duration_input=5, width=1280, height=720, seed=7, images=[("ada", ref)])
                    self.assertEqual(len([r for r in requests if r[0] == "/alibaba/wan-2.6/reference-to-video"]), 3)

                    # A changed reference picture under the same file name is a different request.
                    ref.write_bytes(b"another-png")
                    backend.render_segment(segment_id="seg000", prompt="Ada runs", duration_input=5, width=1280, height=720, seed=7, images=[("ada", ref)])
                    backend.close_render()
                    self.assertEqual(len([r for r in requests if r[0] == "/alibaba/wan-2.6/reference-to-video"]), 4)
        finally:
            server.shutdown()
            server.server_close()

    def test_catalog_and_quote_endpoint_for_wan_2_6(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"WAVESPEED_API_KEY": "test-wan-key"}), TestClient(create_app(Path(tmp), test_hosts=True)) as client:
            catalog = client.get("/api/catalog").json()
            self.assertIn("wan_2_6", catalog["backends"])
            client.patch("/api/settings", json={"writer_model": "mock-writer"})
            quote = client.post(
                "/api/quote",
                json={
                    "kind": "ident",
                    "title": "Wan Lullaby",
                    "direction": "Calm moonlight nursery",
                    "backend": "wan_2_6",
                    "resolution": "1080p",
                    "ident_seconds": 5,
                },
            )
            quote.raise_for_status()
            q = quote.json()
            self.assertEqual(q["estimate_usd"], 0.75)
            self.assertEqual(q["segments"][0]["duration_input"], 5.0)


if __name__ == "__main__":
    unittest.main()
