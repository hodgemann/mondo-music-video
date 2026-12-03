import email.message
import email.utils
from pathlib import Path
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from mmv import setup as mmv_setup
from mmv import writer_usage
from mmv.agent import AgentClient
from mmv.services import check_required_services
from mmv.storage import Storage, read_json, write_json
from mmv.worker import _call_writer_with_retry, _format_render_error
from webapp.mondo_web import create_app
import test_public_app as fixtures


class FeedbackImprovementsTests(unittest.TestCase):
    def test_runtime_source_info_and_doctor_and_status(self):
        info = mmv_setup.runtime_source_info()
        self.assertEqual(set(info.keys()), {"python_executable", "package_path", "install_mode"})
        self.assertIn(info["install_mode"], ("editable-or-source", "site-packages"))
        with tempfile.TemporaryDirectory() as tmp:
            store = Storage(Path(tmp))
            doc = mmv_setup.doctor(store)
            self.assertEqual(doc["python_executable"], info["python_executable"])
            self.assertEqual(doc["package_path"], info["package_path"])
            self.assertEqual(doc["install_mode"], info["install_mode"])
            with TestClient(create_app(Path(tmp), test_hosts=True)) as client:
                status = client.get("/api/status").json()
                self.assertEqual(status["runtime"], info)

    def test_parse_retry_after(self):
        self.assertEqual(writer_usage.parse_retry_after("45", fallback=60), 45.0)
        self.assertEqual(writer_usage.parse_retry_after("0.2", fallback=60), 1.0)
        self.assertEqual(writer_usage.parse_retry_after("999", fallback=60, maximum=300), 300.0)
        self.assertEqual(writer_usage.parse_retry_after("invalid", fallback=120), 120.0)
        self.assertEqual(writer_usage.parse_retry_after(None, fallback=240), 240.0)
        now = 1_800_000_000.0
        http_date = email.utils.formatdate(now + 90.0, usegmt=True)
        parsed = writer_usage.parse_retry_after(http_date, fallback=60, now=now)
        self.assertAlmostEqual(parsed, 90.0, delta=1.0)

    def test_observe_captures_http_error_status_and_retry_after(self):
        headers = email.message.Message()
        headers["Retry-After"] = "75"

        def raise_429(*_args, **_kwargs):
            raise urllib.error.HTTPError("https://api.example.invalid/v1/chat/completions", 429, "Too Many Requests", headers, None)

        captured = {}

        def run():
            try:
                urllib.request.urlopen("https://api.example.invalid/v1/chat/completions")
                return True, "ok", None
            except urllib.error.HTTPError as exc:
                return False, None, f"HTTP {exc.code}"

        with patch("urllib.request.urlopen", side_effect=raise_429):
            ok, text, error = writer_usage.observe(run, captured)
        self.assertFalse(ok)
        self.assertIsNone(text)
        self.assertEqual(error, "HTTP 429")
        self.assertEqual(captured.get("http_status"), 429)
        self.assertEqual(captured.get("retry_after"), "75")

    def test_call_writer_with_retry_opt_in_and_backoff(self):
        headers = email.message.Message()
        headers["Retry-After"] = "15"

        class OkResponse:
            def __init__(self, body):
                self._body = body

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        # Off by default: single attempt, no sleep
        sleeps = []
        calls = 0

        def always_429(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError("https://api.example.invalid", 429, "Too Many", headers, None)

        def call_fn():
            try:
                urllib.request.urlopen("https://api.example.invalid")
                return True, '{"choices":[]}', None
            except urllib.error.HTTPError as exc:
                return False, None, f"HTTP {exc.code}"

        with patch("urllib.request.urlopen", side_effect=always_429):
            ok, _text, error, _cap = _call_writer_with_retry(call_fn, {"writer_retry_429": False}, sleep_fn=sleeps.append, log_fn=lambda *_a, **_k: None)
        self.assertFalse(ok)
        self.assertEqual(calls, 1)
        self.assertEqual(sleeps, [])
        self.assertIn("429", error)

        # Enabled: retries once using Retry-After (15s) and succeeds
        sleeps = []
        seq = [
            urllib.error.HTTPError("https://api.example.invalid", 429, "Too Many", headers, None),
            OkResponse(b'{"choices":[{"message":{"content":"ok"}}]}'),
        ]

        def flaky_429(*_args, **_kwargs):
            item = seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def call_flaky():
            try:
                with urllib.request.urlopen("https://api.example.invalid") as resp:
                    return True, resp.read().decode("utf-8"), None
            except urllib.error.HTTPError as exc:
                return False, None, f"HTTP {exc.code}"

        with patch("urllib.request.urlopen", side_effect=flaky_429):
            ok, text, error, _cap = _call_writer_with_retry(call_flaky, {"writer_retry_429": True}, sleep_fn=sleeps.append, log_fn=lambda *_a, **_k: None)
        self.assertTrue(ok)
        self.assertIsNone(error)
        self.assertIn("ok", text)
        self.assertEqual(sleeps, [15.0])

        # Enabled: exhausts all 3 retries with fallback backoff (60, 120, 240) when Retry-After missing
        sleeps = []
        calls = 0

        def always_429_no_header(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError("https://api.example.invalid", 429, "Too Many", email.message.Message(), None)

        with patch("urllib.request.urlopen", side_effect=always_429_no_header):
            ok, _text, _error, _cap = _call_writer_with_retry(call_fn, {"writer_retry_429": True}, sleep_fn=sleeps.append, log_fn=lambda *_a, **_k: None)
        self.assertFalse(ok)
        self.assertEqual(calls, 4)
        self.assertEqual(sleeps, [60.0, 120.0, 240.0])

        # Non-429 errors (e.g. 400) never retry even when enabled
        sleeps = []
        calls = 0

        def always_400(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError("https://api.example.invalid", 400, "Bad Request", email.message.Message(), None)

        with patch("urllib.request.urlopen", side_effect=always_400):
            ok, _text, _error, _cap = _call_writer_with_retry(call_fn, {"writer_retry_429": True}, sleep_fn=sleeps.append, log_fn=lambda *_a, **_k: None)
        self.assertFalse(ok)
        self.assertEqual(calls, 1)
        self.assertEqual(sleeps, [])

    def test_format_render_error_moderation_vs_other(self):
        err = _format_render_error(
            RuntimeError("WaveSpeed failed request 1a38c604e9d8401f82de14b1a2a059c9: sensitive content rejected"),
            "seg01",
            "wavespeed",
            Path("/tmp/run/prompts.json"),
        )
        self.assertIsNotNone(err)
        self.assertIn("seg01", str(err))
        self.assertIn("wavespeed", str(err))
        self.assertIn("1a38c604e9d8401f82de14b1a2a059c9", str(err))
        self.assertIn("prompts.json", str(err))

        self.assertIsNone(_format_render_error(RuntimeError("Timeout waiting for video"), "seg01", "wavespeed", Path("/tmp/run/prompts.json")))

    def test_settings_writer_retry_429_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp, TestClient(create_app(Path(tmp), test_hosts=True)) as client:
            initial = client.get("/api/settings").json()
            self.assertFalse(initial["settings"]["writer_retry_429"])
            self.assertEqual(initial["settings"]["writer_retry_delays"], "60,120,240")
            res = client.patch("/api/settings", json={"writer_retry_429": True, "writer_retry_delays": "5, 15.5"})
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()["ok"])
            updated = client.get("/api/settings").json()["settings"]
            self.assertTrue(updated["writer_retry_429"])
            self.assertEqual(updated["writer_retry_delays"], "5,15.5")
            bad_alpha = client.patch("/api/settings", json={"writer_retry_delays": "0,abc"})
            self.assertEqual(bad_alpha.status_code, 400)
            self.assertIn("retry delay", bad_alpha.json().get("detail", "").lower())
            self.assertEqual(client.patch("/api/settings", json={"writer_retry_delays": "abc"}).status_code, 400)
            self.assertEqual(client.patch("/api/settings", json={"writer_retry_delays": "9999"}).status_code, 400)

    def test_parse_retry_delays_and_503_custom_schedule(self):
        self.assertEqual(writer_usage.parse_retry_delays("5, 15, 30"), (5.0, 15.0, 30.0))
        self.assertEqual(writer_usage.parse_retry_delays("invalid"), (60.0, 120.0, 240.0))
        self.assertEqual(writer_usage.parse_retry_delays(None), (60.0, 120.0, 240.0))

        class OkResponse:
            def __init__(self, body):
                self._body = body

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        seq = [
            urllib.error.HTTPError("https://api.example.invalid", 503, "Service Unavailable", email.message.Message(), None),
            urllib.error.HTTPError("https://api.example.invalid", 503, "Service Unavailable", email.message.Message(), None),
            OkResponse(b'{"choices":[{"message":{"content":"ok"}}]}'),
        ]

        def flaky_503(*_args, **_kwargs):
            item = seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def call_flaky():
            try:
                with urllib.request.urlopen("https://api.example.invalid") as resp:
                    return True, resp.read().decode("utf-8"), None
            except urllib.error.HTTPError as exc:
                return False, None, f"HTTP {exc.code}"

        sleeps = []
        with patch("urllib.request.urlopen", side_effect=flaky_503):
            ok, text, error, _cap = _call_writer_with_retry(
                call_flaky,
                {"writer_retry_429": True, "writer_retry_delays": "5,15", "writer_mode": "local"},
                sleep_fn=sleeps.append,
                log_fn=lambda *_a, **_k: None,
            )
        self.assertTrue(ok)
        self.assertIsNone(error)
        self.assertIn("ok", text)
        self.assertEqual(sleeps, [5.0, 15.0])

        # An API writer's gateway error may follow a billed call, so it is never resent: paid work is not retried.
        api_calls = 0

        def always_503(*_args, **_kwargs):
            nonlocal api_calls
            api_calls += 1
            raise urllib.error.HTTPError("https://api.example.invalid", 503, "Service Unavailable", email.message.Message(), None)

        sleeps = []
        with patch("urllib.request.urlopen", side_effect=always_503):
            ok, _text, _error, _cap = _call_writer_with_retry(
                call_flaky,
                {"writer_retry_429": True, "writer_retry_delays": "5,15", "writer_mode": "api"},
                sleep_fn=sleeps.append,
                log_fn=lambda *_a, **_k: None,
            )
        self.assertFalse(ok)
        self.assertEqual((api_calls, sleeps), (1, []))

    def test_check_required_services_skips_comfy_for_prompts_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Storage(Path(tmp))
            fake_services = {
                "writer": {"available": True, "has_launch": False},
                "laya": {"available": True},
                "comfy": {"available": False, "has_launch": False, "url": "http://127.0.0.1:8188"},
                "vision_quality": {"available": False, "has_launch": False},
            }
            with patch("mmv.services.check_services", return_value=fake_services):
                normal_errors = check_required_services(store, {"kind": "video", "backend": "local_h3", "vision_quality_check": True}, resume=False)
                self.assertEqual(len(normal_errors), 2)
                prompts_only_errors = check_required_services(store, {"kind": "video", "backend": "local_h3", "vision_quality_check": True, "prompts_only": True}, resume=False)
                self.assertEqual(prompts_only_errors, [])

    def test_new_default_settings_keep_existing_approvals_valid(self):
        from mmv import pipeline
        with tempfile.TemporaryDirectory() as tmp:
            store = Storage(Path(tmp))
            request = {"kind": "ident", "backend": "wavespeed"}
            prepared = {"references": [], "settings": {"writer_mode": "local"}}
            before = pipeline.fingerprint(store, request, prepared)
            upgraded = {**prepared, "settings": {**prepared["settings"], "writer_retry_429": False, "writer_retry_delays": "60,120,240"}}
            self.assertEqual(pipeline.fingerprint(store, request, upgraded), before)
            turned_on = {**prepared, "settings": {**prepared["settings"], "writer_retry_429": True}}
            self.assertNotEqual(pipeline.fingerprint(store, request, turned_on), before)

    def test_agent_client_prompts_only_methods(self):
        client = AgentClient("http://127.0.0.1:8091")
        with patch.object(client, "_json", return_value={"ok": True}) as call:
            client.read_run_prompts("run_1")
            call.assert_called_with("GET", "/api/runs/run_1/prompts")
            client.update_run_prompt("run_1", "seg001", "Edited text")
            call.assert_called_with("PUT", "/api/runs/run_1/prompts/seg001",
                                    {"prompt": "Edited text", "confirm": False, "accept_writer_cost": False})
            client.update_run_prompt("run_1", "seg001", "Edited text", confirm=True, accept_writer_cost=True)
            call.assert_called_with("PUT", "/api/runs/run_1/prompts/seg001",
                                    {"prompt": "Edited text", "confirm": True, "accept_writer_cost": True})
            client.preview_render_prompts("run_1")
            call.assert_called_with("POST", "/api/runs/run_1/render/quote", {})
            client.preview_render_prompts("run_1", segments=["seg000"])
            call.assert_called_with("POST", "/api/runs/run_1/render/quote", {"segments": ["seg000"]})
        with patch.object(client, "_save", return_value={"file": "clip.mp4", "bytes": 1}) as save:
            client.download_run_clip("run_1", "seg000", "clip.mp4")
            save.assert_called_with("GET", "/api/runs/run_1/renders/seg000", "clip.mp4")


class PromptsOnlyWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.PublicAppTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        fixtures.PublicAppTests.tearDownClass()

    def setUp(self):
        self.f = fixtures.PublicAppTests("test_version_matches_package_and_readme")
        self.f.setUp()

    def tearDown(self):
        self.f.tearDown()

    def test_prompts_only_stops_before_render_allows_edit_and_quotes_render(self):
        f = self.f
        ref = f.client.post("/api/upload/reference", files={"file": ("r0.png", fixtures.picture(), "image/png")}).json()["file"]
        request = {
            "kind": "ident",
            "title": "LULLABY",
            "direction": "Calm moonlight nursery scene",
            "references": [ref],
            "ident_seconds": 4,
            "prompts_only": True,
        }
        quote = f.client.post("/api/quote", json=request)
        quote.raise_for_status()
        q = quote.json()
        self.assertEqual(q["estimate_usd"], q["writer_estimate_usd"])
        self.assertIn("Prompts-only mode", q["note"])

        started = f.client.post("/api/start", json={"quote_id": q["id"], "consent": True})
        started.raise_for_status()
        status = f.wait()
        self.assertEqual(status["state"], "complete", status)
        self.assertTrue(status["prompts_ready"])

        run_id = status["id"]
        run_dir = f.home / "runs" / run_id
        self.assertTrue((run_dir / "prompts-ready.json").is_file())
        self.assertFalse((run_dir / "output.json").exists())
        self.assertEqual(list((run_dir / "renders").glob("*")), [])

        loaded = f.client.get(f"/api/runs/{run_id}/prompts")
        loaded.raise_for_status()
        prompts_payload = loaded.json()
        self.assertTrue(prompts_payload["ready_to_render"])
        seg_id = next(iter(prompts_payload["prompts"]))

        # A hand edit needs confirmation and runs through the Mondo checks and Laya review as one operation.
        original = prompts_payload["prompts"][seg_id]
        self.assertEqual(f.client.put(f"/api/runs/{run_id}/prompts/{seg_id}", json={"prompt": original}).status_code, 400)
        untitled = "Slow pan across sleeping nursery owls; calm soft moonlight."
        f.client.put(f"/api/runs/{run_id}/prompts/{seg_id}", json={"prompt": untitled, "confirm": True}).raise_for_status()
        failed = f.wait()
        self.assertEqual(failed["state"], "failed", failed)
        self.assertEqual(read_json(run_dir / "prompts.json")[seg_id], original)   # a failed edit never replaces the prompt
        self.assertTrue(failed["prompts_ready"])                                    # and the draft stays one click away
        self.assertEqual(failed["prompts_ready_run"], run_id)
        edited_text = original.rstrip() + " Calm soft moonlight settles over the nursery."
        f.client.put(f"/api/runs/{run_id}/prompts/{seg_id}", json={"prompt": edited_text, "confirm": True}).raise_for_status()
        checked = f.wait()
        self.assertEqual(checked["state"], "complete", checked)
        self.assertEqual(checked["prompts_ready_run"], run_id)
        self.assertEqual(read_json(run_dir / "prompts.json")[seg_id], edited_text)

        # Quote stage-2 render using reviewed prompts (no writer calls)
        render_quote = f.client.post(f"/api/runs/{run_id}/render/quote")
        render_quote.raise_for_status()
        rq = render_quote.json()
        self.assertEqual(rq["writer_estimate_usd"], 0)
        self.assertEqual(f.client.post("/api/start", json={"quote_id": rq["id"], "consent": False}).status_code, 400)

        render_start = f.client.post("/api/start", json={"quote_id": rq["id"], "consent": True})
        render_start.raise_for_status()
        finished = f.wait()
        self.assertEqual(finished["state"], "complete", finished)
        self.assertFalse(finished["prompts_ready"])
        self.assertTrue((run_dir / "output.json").is_file())
        self.assertFalse(f.client.get(f"/api/runs/{run_id}/prompts").json()["ready_to_render"])
        self.assertEqual(f.client.post(f"/api/runs/{run_id}/render/quote").status_code, 400)

    def test_single_passage_test_render_reuses_clip_on_full_render(self):
        f = self.f
        # Build a 10s WAV song and split it into 2 passages via score_edits.boundary_frames
        song_path = f.home / "two_part.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=10", str(song_path)], check=True)
        score_path = f.home / "two_part_score.json"
        subprocess.run([sys.executable, "-m", "mmv.worker", "analyze", str(song_path), str(score_path), "4"], check=True)
        song_bytes = song_path.read_bytes()
        digest = hashlib.sha256(song_bytes + b"4").hexdigest()
        (f.home / "analysis" / f"{digest}.json").write_bytes(score_path.read_bytes())

        uploaded = f.client.post("/api/upload/song", files={"file": ("two_part.wav", song_bytes, "audio/wav")}).json()["file"]
        ref = f.client.post("/api/upload/reference", files={"file": ("r0.png", fixtures.picture(), "image/png")}).json()["file"]
        request = {
            "kind": "video",
            "title": "Two Part Lullaby",
            "direction": "Calm moonlight walk in the garden",
            "song": uploaded,
            "references": [ref],
            "bars_per_phrase": 1,
            "prompts_only": True,
        }
        quote = f.client.post("/api/quote", json=request)
        quote.raise_for_status()
        q = quote.json()
        self.assertGreaterEqual(len(q["segments"]), 2)
        self.assertEqual(q["estimate_usd"], q["writer_estimate_usd"])

        started = f.client.post("/api/start", json={"quote_id": q["id"], "consent": True})
        started.raise_for_status()
        status = f.wait()
        self.assertEqual(status["state"], "complete", status)
        run_id = status["id"]
        run_dir = f.home / "runs" / run_id
        self.assertTrue(status["prompts_ready"])

        # Quote single-passage test render for seg000 only
        test_q_res = f.client.post(f"/api/runs/{run_id}/render/quote", json={"segments": ["seg000"]})
        test_q_res.raise_for_status()
        tq = test_q_res.json()
        self.assertEqual(tq["test_segments"], ["seg000"])
        self.assertEqual(tq["clips"], 1)
        self.assertEqual(tq["reused_clips"], 0)
        self.assertEqual(tq["writer_estimate_usd"], 0)

        # Render only seg000
        test_start = f.client.post("/api/start", json={"quote_id": tq["id"], "consent": True})
        test_start.raise_for_status()
        after_test = f.wait()
        self.assertEqual(after_test["state"], "complete", after_test)
        self.assertTrue(after_test["prompts_ready"])
        self.assertFalse((run_dir / "output.json").exists())

        # Rendered test clip is listed and streamed inline
        prompts_view = f.client.get(f"/api/runs/{run_id}/prompts").json()
        self.assertEqual(prompts_view["rendered_segments"], ["seg000"])
        clip_res = f.client.get(f"/api/runs/{run_id}/renders/seg000")
        self.assertEqual(clip_res.status_code, 200)
        self.assertIn("video/mp4", clip_res.headers.get("content-type", ""))
        self.assertIn("inline", clip_res.headers.get("content-disposition", ""))
        self.assertEqual(f.client.get(f"/api/runs/{run_id}/renders/seg001").status_code, 404)

        # Resume on the draft never skips review: it re-quotes the same test through the draft quote.
        resumed = f.client.post("/api/resume/quote", json={"run_id": run_id})
        resumed.raise_for_status()
        self.assertEqual(resumed.json().get("test_segments"), ["seg000"], resumed.json())
        self.assertNotIn("add-to-queue", resumed.text)

        # Full render quote reuses seg000 and only counts remaining passages
        fixtures.MockService.requests = []
        full_q_res = f.client.post(f"/api/runs/{run_id}/render/quote", json={})
        full_q_res.raise_for_status()
        fq = full_q_res.json()
        self.assertEqual(fq["reused_clips"], 1)
        self.assertEqual(fq["clips"], len(q["segments"]) - 1)
        self.assertIsNone(fq["test_segments"])

        # Complete full render; Comfy/renderer should only be submitted for the remaining clip(s)
        full_start = f.client.post("/api/start", json={"quote_id": fq["id"], "consent": True})
        full_start.raise_for_status()
        finished = f.wait()
        self.assertEqual(finished["state"], "complete", finished)
        self.assertFalse(finished["prompts_ready"])
        self.assertTrue((run_dir / "output.json").is_file())
        render_submits = [body for path, body in fixtures.MockService.requests if path == "/prompt"]
        self.assertEqual(len(render_submits), len(q["segments"]) - 1)

    def test_edit_prompt_invalidates_test_clip_and_returns_guard_warnings(self):
        f = self.f
        song_path = f.home / "edit_invalidation.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=10", str(song_path)], check=True)
        score_path = f.home / "edit_invalidation_score.json"
        subprocess.run([sys.executable, "-m", "mmv.worker", "analyze", str(song_path), str(score_path), "4"], check=True)
        song_bytes = song_path.read_bytes()
        digest = hashlib.sha256(song_bytes + b"4").hexdigest()
        (f.home / "analysis" / f"{digest}.json").write_bytes(score_path.read_bytes())

        uploaded = f.client.post("/api/upload/song", files={"file": ("edit_invalidation.wav", song_bytes, "audio/wav")}).json()["file"]
        ref = f.client.post("/api/upload/reference", files={"file": ("r0.png", fixtures.picture(), "image/png")}).json()["file"]
        quote = f.client.post("/api/quote", json={
            "kind": "video",
            "title": "Edit Invalidation Lullaby",
            "direction": "Calm bedtime lullaby",
            "song": uploaded,
            "references": [ref],
            "bars_per_phrase": 1,
            "prompts_only": True,
            "strict_director_mode": True,
        })
        quote.raise_for_status()
        started = f.client.post("/api/start", json={"quote_id": quote.json()["id"], "consent": True})
        started.raise_for_status()
        status = f.wait()
        run_id = status["id"]

        # Test-render seg000
        tq = f.client.post(f"/api/runs/{run_id}/render/quote", json={"segments": ["seg000"]}).json()
        f.client.post("/api/start", json={"quote_id": tq["id"], "consent": True}).raise_for_status()
        self.assertEqual(f.wait()["state"], "complete")
        self.assertEqual(f.client.get(f"/api/runs/{run_id}/renders/seg000").status_code, 200)

        # A quote taken now is voided if the prompts change before consent.
        stale = f.client.post(f"/api/runs/{run_id}/render/quote", json={}).json()
        self.assertEqual(stale["reused_clips"], 1)

        # An edit Strict Director mode rejects fails its check: the prompt and its test clip stay as they were.
        original = read_json(f.home / "runs" / run_id / "prompts.json")["seg000"]
        f.client.put(f"/api/runs/{run_id}/prompts/seg000",
                     json={"prompt": original + " Shot 1: camera shake and confetti in the calm room.", "confirm": True}).raise_for_status()
        rejected = f.wait()
        self.assertEqual(rejected["state"], "failed", rejected)
        self.assertEqual(read_json(f.home / "runs" / run_id / "prompts.json")["seg000"], original)
        problems = json.dumps(read_json(f.home / "runs" / run_id / "seg000.validation-edit.json", []))
        self.assertIn("camera shake", problems)
        self.assertIn("confetti", problems)
        self.assertEqual(f.client.get(f"/api/runs/{run_id}/renders/seg000").status_code, 200)

        # A passing edit replaces the prompt and voids the cached test clip and any outstanding quote.
        f.client.put(f"/api/runs/{run_id}/prompts/seg000",
                     json={"prompt": original.rstrip() + " Soft moonlight rests on the quilt.", "confirm": True}).raise_for_status()
        self.assertEqual(f.wait()["state"], "complete")
        self.assertEqual(f.client.get(f"/api/runs/{run_id}/renders/seg000").status_code, 404)
        self.assertEqual(f.client.post("/api/start", json={"quote_id": stale["id"], "consent": True}).status_code, 400)
        self.assertEqual(f.client.post(f"/api/runs/{run_id}/render/quote", json={}).json()["reused_clips"], 0)

        # A quote is also bound to the prompts it priced: a change after the quote refuses the start.
        bound = f.client.post(f"/api/runs/{run_id}/render/quote", json={}).json()
        prompts_path = f.home / "runs" / run_id / "prompts.json"
        changed = {**read_json(prompts_path), "seg000": read_json(prompts_path)["seg000"] + " Changed after the quote."}
        write_json(prompts_path, changed)
        refused = f.client.post("/api/start", json={"quote_id": bound["id"], "consent": True})
        self.assertEqual(refused.status_code, 400)
        self.assertIn("changed since this preview", refused.text)

    def test_prompts_ready_rewrite_endpoint_and_ident_form_controls(self):
        f = self.f
        # Verify Ident form exposes prompts_only, strict_director_mode, and semantic_director_critic
        html = f.client.get("/").text
        ident_section = html.split('id="ident-form"', 1)[1].split("</form>", 1)[0]
        self.assertIn('name="prompts_only"', ident_section)
        # The director checks apply to video passages only, so the ident form does not offer them.
        self.assertNotIn('name="strict_director_mode"', ident_section)
        self.assertNotIn('name="semantic_director_critic"', ident_section)

        # Create a prompts-ready ident run (faster than multi-passage song) and verify selective rewrite before render
        quote = f.client.post("/api/quote", json={
            "kind": "ident",
            "title": "GlowStudio",
            "direction": "Soft glowing letters",
            "prompts_only": True,
        })
        quote.raise_for_status()
        f.client.post("/api/start", json={"quote_id": quote.json()["id"], "consent": True}).raise_for_status()
        status = f.wait()
        self.assertTrue(status["prompts_ready"])
        run_id = status["id"]
        prompts_before = f.client.get(f"/api/runs/{run_id}/prompts").json()
        self.assertIn("writer_charge", prompts_before)

        # Confirm guard required
        no_confirm = f.client.post(f"/api/runs/{run_id}/prompts/seg000/rewrite", json={"confirm": False})
        self.assertEqual(no_confirm.status_code, 400)

        # Seed a mock rendered clip for seg000 so we verify rewrite invalidates it too
        run_dir = f.home / "runs" / run_id
        clip_path = run_dir / "renders" / "seg000.mp4"
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"mock-mp4")
        write_json(run_dir / "renders.json", {"seg000": str(clip_path)})

        rewritten = f.client.post(
            f"/api/runs/{run_id}/prompts/seg000/rewrite",
            json={"confirm": True, "direction": "Warm candlelight shimmer"},
        )
        rewritten.raise_for_status()
        self.assertEqual(f.wait()["state"], "complete")
        prompts_after = f.client.get(f"/api/runs/{run_id}/prompts").json()
        self.assertTrue(prompts_after["ready_to_render"])
        self.assertEqual(prompts_after["rendered_segments"], [])

        # A test render of the only passage of an ident stays a test: it never assembles or finishes the draft.
        tq = f.client.post(f"/api/runs/{run_id}/render/quote", json={"segments": ["seg000"]}).json()
        self.assertEqual(tq["test_segments"], ["seg000"])
        f.client.post("/api/start", json={"quote_id": tq["id"], "consent": True}).raise_for_status()
        tested = f.wait()
        self.assertEqual(tested["state"], "complete", tested)
        self.assertFalse((run_dir / "output.json").exists())
        self.assertTrue(tested["prompts_ready"])

        # AgentClient transport check for rewrite_run_prompt
        client = AgentClient("http://127.0.0.1:8091")
        client.opener.open = Mock(return_value=io.BytesIO(b'{"id":"job-1"}'))
        res = client.rewrite_run_prompt("run_abc", "seg000", confirm=True, accept_writer_cost=True, direction="Gentle")
        self.assertEqual(res, {"id": "job-1"})
        req = client.opener.open.call_args.args[0]
        self.assertEqual(req.method, "POST")
        self.assertTrue(req.selector.endswith("/api/runs/run_abc/prompts/seg000/rewrite"))
        self.assertEqual(json.loads(req.data)["confirm"], True)
        self.assertEqual(json.loads(req.data)["accept_writer_cost"], True)

    def test_worker_semantic_director_critic_off_vs_on_and_retry(self):
        f = self.f
        critic_replies = [
            '{"pass": false, "issues": ["Unrequested winged giraffe mutation"]}',
            '{"pass": true, "issues": []}',
        ]
        orig_do_post = fixtures.MockService.do_POST

        def patched_do_post(handler):
            if handler.path == "/chat/completions":
                length = int(handler.headers.get("Content-Length", 0))
                raw = handler.rfile.read(length)
                body = json.loads(raw)
                fixtures.MockService.requests.append((handler.path, body))
                user = body["messages"][-1]["content"]
                if isinstance(user, str) and '"generated_prompt"' in user:
                    reply_text = critic_replies.pop(0) if critic_replies else '{"pass": true, "issues": []}'
                    handler.reply({"choices": [{"message": {"content": reply_text}}]})
                    return
                # Replay bytes into handler.rfile for original handler
                handler.rfile = io.BytesIO(raw)
                handler.headers["Content-Length"] = str(len(raw))
            orig_do_post(handler)

        song_path = f.home / "critic_song.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=4", str(song_path)], check=True)
        score_path = f.home / "critic_score.json"
        subprocess.run([sys.executable, "-m", "mmv.worker", "analyze", str(song_path), str(score_path), "4"], check=True)
        song_bytes = song_path.read_bytes()
        digest = hashlib.sha256(song_bytes + b"4").hexdigest()
        (f.home / "analysis" / f"{digest}.json").write_bytes(score_path.read_bytes())

        uploaded = f.client.post("/api/upload/song", files={"file": ("critic.wav", song_bytes, "audio/wav")}).json()["file"]
        ref = f.client.post("/api/upload/reference", files={"file": ("c0.png", fixtures.picture(), "image/png")}).json()["file"]

        with patch.object(fixtures.MockService, "do_POST", patched_do_post):
            # 1. With semantic_director_critic=False (default): no critic call is made
            fixtures.MockService.requests = []
            q_off = f.client.post("/api/quote", json={
                "kind": "video",
                "title": "Critic Off",
                "direction": "Calm moonlight",
                "song": uploaded,
                "references": [ref],
                "prompts_only": True,
                "reuse_prompts": False,
            })
            q_off.raise_for_status()
            f.client.post("/api/start", json={"quote_id": q_off.json()["id"], "consent": True}).raise_for_status()
            st_off = f.wait()
            self.assertEqual(st_off["state"], "complete", st_off)
            critic_calls_off = [b for p, b in fixtures.MockService.requests if p == "/chat/completions" and '"generated_prompt"' in str(b["messages"][-1]["content"])]
            self.assertEqual(len(critic_calls_off), 0)

            # 2. With semantic_director_critic=True: critic flags attempt 1 and passes attempt 2
            fixtures.MockService.requests = []
            q_on = f.client.post("/api/quote", json={
                "kind": "video",
                "title": "Critic On",
                "direction": "Calm moonlight",
                "song": uploaded,
                "references": [ref],
                "prompts_only": True,
                "reuse_prompts": False,
                "semantic_director_critic": True,
            })
            q_on.raise_for_status()
            f.client.post("/api/start", json={"quote_id": q_on.json()["id"], "consent": True}).raise_for_status()
            st_on = f.wait()
            self.assertEqual(st_on["state"], "complete", st_on)
            run_dir = f.home / "runs" / st_on["id"]
            self.assertTrue((run_dir / "seg000.director-critic-1.json").is_file())
            self.assertTrue((run_dir / "seg000.director-critic-2.json").is_file())
            first_critic = read_json(run_dir / "seg000.director-critic-1.json")
            self.assertEqual(first_critic["issues"], ["Semantic director critic: Unrequested winged giraffe mutation"])
            critic_calls_on = [b for p, b in fixtures.MockService.requests if p == "/chat/completions" and '"generated_prompt"' in str(b["messages"][-1]["content"])]
            self.assertEqual(len(critic_calls_on), 2)

    def test_strict_director_calm_planning_pipeline_avoids_chaotic_montage(self):
        from mmv.director_guard import prompt_guard_problems
        from mmv.world_vectors import BUILTIN_THEMATIC_WORLDS

        f = self.f
        song_path = f.home / "spiky_lullaby.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=10", str(song_path)], check=True)
        score_path = f.home / "spiky_score.json"
        subprocess.run([sys.executable, "-m", "mmv.worker", "analyze", str(song_path), str(score_path), "4"], check=True)
        score_data = read_json(score_path)
        for sec in score_data["sections"]:
            sec["label"] = "high"
            sec["energy"] = 0.9
        score_data["beat_energy"] = [0.9 for _ in score_data["beat_energy"]]
        song_bytes = song_path.read_bytes()
        digest = hashlib.sha256(song_bytes + b"4").hexdigest()
        write_json(f.home / "analysis" / f"{digest}.json", score_data)

        uploaded = f.client.post("/api/upload/song", files={"file": ("spiky.wav", song_bytes, "audio/wav")}).json()["file"]
        ref = f.client.post("/api/upload/reference", files={"file": ("s0.png", fixtures.picture(), "image/png")}).json()["file"]

        # Without strict_director_mode, "high" energy sections plan as type2_chaotic_multi_scene
        q_default = f.client.post("/api/quote", json={
            "kind": "video",
            "title": "Lullaby Default",
            "direction": "Calm gentle children's bedtime lullaby",
            "song": uploaded,
            "references": [ref],
            "prompts_only": True,
        }).json()
        self.assertTrue(any(seg["montage_type"] == "type2_chaotic_multi_scene" for seg in q_default["segments"]))

        request = {
            "kind": "video",
            "title": "Lullaby Strict",
            "direction": "A hushed, drowsy scene",
            "song": uploaded,
            "references": [ref],
            "prompts_only": True,
            "strict_director_mode": True,
        }
        world = next(iter(BUILTIN_THEMATIC_WORLDS))
        f.client.post('/api/worlds', json={'id': 'main-world', 'name': 'Fixture World'}).raise_for_status()
        f.client.post('/api/worlds', json={'id': 'contrast-world', 'name': 'Contrast World',
            'pools': {'lighting': {'include': ['Harsh soot flare', 'Golden fixture light']}}}).raise_for_status()
        request.update(world_id='main-world', world_contrast={'opposite': 'contrast-world'}, world_contrast_strength=100)
        for mode in ('off', 'guided', 'strict'):
            for seed in range(12):
                with self.subTest(mode=mode, seed=seed):
                    response = f.client.post('/api/quote', json={**request, 'seed': seed,
                        'vocab_selection': 'contextual' if mode != 'off' else 'legacy',
                        'thematic_worlds': {'mode': mode, 'activeWorlds': [world], 'slider': 100},
                        'narrative_acts': [{'act': 1, 'tables': {'lighting': {'mode': 'replace', 'add': ['ceiling fan strobe']}}}],
                    })
                    response.raise_for_status()
                    segments = response.json()['segments']
                    self.assertTrue(segments)
                    for seg in segments:
                        self.assertNotEqual(seg['montage_type'], 'type2_chaotic_multi_scene')
                        terms = [seg['footage_anchor'], seg['practical_effects']]
                        for shot in seg['shots']:
                            terms.extend((shot['camera'], *shot['vocab'].values()))
                        self.assertEqual([term for term in terms if prompt_guard_problems(term, request)], [])

        # A calm plan cannot reach the departure threshold. An energetic fixture exercises an actual substitution.
        used_departure = False
        for seed in range(4):
            response = f.client.post('/api/quote', json={**request, 'direction': 'A lively performance', 'seed': seed})
            response.raise_for_status()
            for seg in response.json()['segments']:
                for shot in seg['shots']:
                    light = shot['vocab']['lighting']
                    self.assertNotIn('soot', light)
                    used_departure |= light == 'Golden fixture light'
        self.assertTrue(used_departure)

    def test_strict_saved_draft_replays_plan_and_preset_permissions(self):
        from mmv import passage_plans, pipeline
        from mmv.director_guard import prompt_guard_problems
        from mmv.engine.plan import Segment, Shot
        from mmv.takes import (PROMPT_TAKES_FILE, begin_prompt_rewrite, passage_vocabulary, record_prompt_take,
                               replan_segment_vocabulary, save_passage_vocabulary, select_prompt_take)
        from webapp.mondo_web import ProductionRequest, request_dict
        from dataclasses import asdict

        f = self.f
        song = f.client.post('/api/upload/song', files={'file': ('song.wav', f.song, 'audio/wav')}).json()['file']
        ref = f.client.post('/api/upload/reference', files={'file': ('ref.png', fixtures.picture(), 'image/png')}).json()['file']
        board = {'enabled': True, 'images': [ref], 'panels': [{'image': ref, 'direction': 'Turn toward the window.'}]}
        preset = f.home / 'vocabularies' / 'soft-effects.json'
        write_json(preset, {'tables': {'practical_effects': {'mode': 'replace', 'add': ['Practical confetti effects']}}})
        request = request_dict(ProductionRequest(song=song, references=[ref], storyboard=board, render_seed=12,
            direction='Hushed moonlight', vocabulary_profile='soft-effects', strict_director_mode=True, prompts_only=True))
        prepared = pipeline.prepare(f.store, request)
        self.assertEqual(prepared['strict_preset_terms'], ['Practical confetti effects'])
        strict_request = {**request, 'strict_preset_terms': prepared['strict_preset_terms']}
        self.assertEqual(prompt_guard_problems('Practical confetti effects', strict_request), [])

        # A legacy strict draft can keep a camera move that the new guard would filter from a fresh plan.
        prepared['plan']['segments'][0]['shots'][0]['camera'] = 'The camera shakes strongly'
        prepared['segments'] = prepared['plan']['segments']
        prepared[passage_plans.KEY] = passage_plans.binding(prepared)
        preset.unlink()
        replay = pipeline.prepare(f.store, request, saved_prepared=prepared)
        self.assertEqual(replay['plan'], prepared['plan'])
        self.assertEqual(replay['strict_preset_terms'], prepared['strict_preset_terms'])
        self.assertTrue(passage_plans.verify(replay))

        old = prepared['segments'][0]
        segment = Segment(**{**old, 'shots': [Shot(**shot) for shot in old['shots']]})
        new_request = {**request, 'vocabulary_profile': 'full'}
        for seed in range(12):
            replan_segment_vocabulary(f.store, new_request, [segment], 0, seed=seed)
            terms = [segment.footage_anchor, segment.practical_effects,
                     *(term for shot in segment.shots for term in (shot.camera, *shot.vocab.values()))]
            self.assertEqual([term for term in terms if prompt_guard_problems(term, new_request)], [])
        run = f.home / 'runs' / 'fixture-run'
        write_json(run / 'prepared.json', {**prepared, 'references': list(map(str, prepared['references']))})
        write_json(run / 'request.json', request)
        write_json(run / 'output.json', {'kind': 'video'})
        write_json(run / 'prompts.json', {'seg000': 'Original prompt'})
        write_json(run / PROMPT_TAKES_FILE, {'segments': {'seg000': {'active_take': 'prompt1', 'takes': [
            {'id': 'prompt1', 'prompt': 'Original prompt', 'validated': True, 'vocabulary': passage_vocabulary(old)},
        ]}}})
        begin_prompt_rewrite(run, 'seg000')
        save_passage_vocabulary(run, 'seg000', passage_vocabulary(asdict(segment), include_camera=True))
        saved = read_json(run / 'prepared.json')
        self.assertEqual(saved['segments'][0]['shots'][0]['camera'], segment.shots[0].camera)
        self.assertEqual(saved['plan']['segments'][0]['shots'][0]['camera'], segment.shots[0].camera)
        write_json(run / 'prompts.json', {'seg000': 'New prompt'})
        record_prompt_take(run, 'seg000', 'New prompt', 'rewritten')
        select_prompt_take(f.store, 'fixture-run', 'seg000', 'prompt1')
        self.assertEqual(read_json(run / 'plan.json')['segments'][0]['shots'][0]['camera'], 'The camera shakes strongly')
        select_prompt_take(f.store, 'fixture-run', 'seg000', 'prompt2')
        self.assertEqual(read_json(run / 'plan.json')['segments'][0]['shots'][0]['camera'], segment.shots[0].camera)


if __name__ == "__main__":
    unittest.main()
