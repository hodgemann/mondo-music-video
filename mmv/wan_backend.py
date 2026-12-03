"""Hosted Alibaba Wan 2.6 video backend via WaveSpeed API.

Sits outside pinned `mmv/engine/backends/` files so `mmv/protected_scheme.py`
pins remain untouched. Reuses WaveSpeed HTTP/upload helpers and house
plan/capability contracts (`mmv/engine/backends/base.py`).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from .engine.backends import keys
from .engine.backends.base import Backend, BackendError, TAG_SYNTAX_SEEDANCE
from .engine.backends.seedance import to_seedance
from .engine.backends.wavespeed import (
    PROVIDER as KEY_PROVIDER,
    TERMINAL_BAD,
    TERMINAL_OK,
    _http,
    _parse_json,
    base_url,
    result_url,
    upload_file,
)
from .storage import read_json, write_json

# WaveSpeed's published Wan 2.6 contract (docs read 2026-12-03): text-to-video takes 5, 10 or 15 s; reference-to-video
# takes 5 or 10 s with up to three `reference_files`, named character1, character2, ... in the prompt. Both offer the four
# sizes below (no square). The lattice is 5/10 s so one plan renders whether or not a passage carries references.
WAN_FPS = 24
WAN_DURATIONS = (5, 10)
WAN_RESOLUTIONS = ("720p", "1080p")
WAN_RESOLUTION_SHORT_SIDE = {"720p": 720, "1080p": 1080}
WAN_ASPECT_RATIOS = ("16:9", "9:16")
WAN_RATES = {"720p": 0.10, "1080p": 0.15}
# Reference-to-video bills the chosen duration plus five seconds (a 5 s clip is billed as 10 s).
WAN_REFERENCE_EXTRA_SECONDS = 5
WAN_SIZES = {
    "720p": {"16:9": "1280*720", "9:16": "720*1280"},
    "1080p": {"16:9": "1920*1080", "9:16": "1080*1920"},
}
DEFAULT_T2V_PATH = "alibaba/wan-2.6/text-to-video"
DEFAULT_R2V_PATH = "alibaba/wan-2.6/reference-to-video"
MAX_REFERENCE_IMAGES = 3
MAX_PROMPT_CHARS = 8000


def to_wan_prompt(prompt: str, seconds: float | None = None) -> str:
    """Translate a house music-video/ident prompt into Seedance-style prose/timeline, naming each attached picture the way
    Wan's reference-to-video expects: <Picture N> becomes characterN, in upload order."""
    return re.sub(r"<Picture (\d+)>", r"character\1", to_seedance(prompt, seconds))


def wan_t2v_path() -> str:
    return (os.environ.get("WAVESPEED_WAN_PATH") or DEFAULT_T2V_PATH).strip().lstrip("/")


def wan_r2v_path() -> str:
    return (os.environ.get("WAVESPEED_WAN_REF_PATH") or DEFAULT_R2V_PATH).strip().lstrip("/")


class WaveSpeedWanBackend(Backend):
    """Alibaba Wan 2.6 hosted on WaveSpeed (`alibaba/wan-2.6/text-to-video` or `reference-to-video`)."""

    name = "wan_2_6"
    _url_cache: dict[str, str] | None = None

    def capabilities(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "display_name": "Wan 2.6 / WaveSpeed",
            "frame_lattice": {
                "mode": "seconds",
                "fps": WAN_FPS,
                "allowed_seconds": list(WAN_DURATIONS),
            },
            "max_reference_images": MAX_REFERENCE_IMAGES,
            "max_reference_videos": 0,
            "max_reference_audios": 0,
            "min_reference_images": 0,
            "audio_conditioning": {"supported": False, "how": None},
            "prompt_tag_syntax": TAG_SYNTAX_SEEDANCE,
            "max_prompt_chars": MAX_PROMPT_CHARS,
            "resolution_mode": "fixed_list",
            "resolutions": list(WAN_RESOLUTIONS),
            "resolution_sizes": dict(WAN_RESOLUTION_SHORT_SIDE),
            "aspect_ratios": list(WAN_ASPECT_RATIOS),
            "supports_seed": True,
            "steps": None,
            "cost_per_generation": round(WAN_RATES["720p"] * WAN_DURATIONS[0], 2),
            "price_per_second": dict(WAN_RATES),
            "key_provider": KEY_PROVIDER,
        }

    def cost_for(self, seconds: float, resolution: str | None = None, images: int = 0) -> float:
        res = str(resolution) if resolution else str(self.default_resolution() or "720p")
        rate = WAN_RATES.get(res, WAN_RATES["720p"])
        billed = max(int(-(-float(seconds) // 1)), WAN_DURATIONS[0])
        if images:
            billed += WAN_REFERENCE_EXTRA_SECONDS
        return round(rate * billed, 4)

    def plan_resolution(self, aspect_w: int, aspect_h: int, *, megapixels: float | None = None,
                        resolution: str | None = None) -> tuple[int, int]:
        """Plan at the supported shape the clip will actually have (landscape or portrait), so the plan, the submitted
        size and the assembled video agree; a square or other request takes the nearest one."""
        w, h = (int(x) for x in self.nearest_aspect(int(aspect_w), int(aspect_h)).split(":"))
        return super().plan_resolution(w, h, megapixels=megapixels, resolution=resolution)

    def nearest_aspect(self, width: int, height: int) -> str:
        ratio = float(width) / float(height)

        def _r(aspect: str) -> float:
            w, h = (int(x) for x in aspect.split(":"))
            return w / h

        return min(WAN_ASPECT_RATIOS, key=lambda a: abs(_r(a) - ratio))

    def size_for(self, resolution: str, aspect: str) -> str:
        res_map = WAN_SIZES.get(resolution, WAN_SIZES["720p"])
        return res_map.get(aspect, res_map["16:9"])

    def _upload_if_needed(self, entry: str, *, api_key: str) -> str:
        if entry.startswith(("http://", "https://")):
            return entry
        if self._url_cache is not None and entry in self._url_cache:
            return self._url_cache[entry]
        try:
            uploaded = upload_file(entry, api_key=api_key)
        except Exception as exc:
            raise BackendError(f"Wan reference upload failed: {keys.redact(str(exc))}") from exc
        if self._url_cache is not None:
            self._url_cache[entry] = uploaded
        return uploaded

    def build_request(
        self,
        *,
        prompt: str,
        duration_input: float,
        resolution: str = "720p",
        aspect_ratio: str = "16:9",
        image_urls: list[str] | tuple[str, ...] = (),
        seed: int | None = None,
    ) -> dict[str, Any]:
        seconds = int(duration_input)
        if seconds not in WAN_DURATIONS:
            raise BackendError(f"Wan 2.6 supports durations {WAN_DURATIONS}; got {duration_input!r}")
        if resolution not in WAN_RESOLUTIONS:
            raise BackendError(f"Wan 2.6 supports resolutions {WAN_RESOLUTIONS}; got {resolution!r}")
        if len(image_urls) > MAX_REFERENCE_IMAGES:
            raise BackendError(f"Wan 2.6 accepts at most {MAX_REFERENCE_IMAGES} reference images")
        payload: dict[str, Any] = {
            "prompt": prompt,
            "duration": seconds,
            "size": self.size_for(resolution, aspect_ratio),
            "enable_prompt_expansion": False,
        }
        if image_urls:
            payload["reference_files"] = list(image_urls)
        if seed is not None:
            payload["seed"] = int(seed)
        return payload

    def generate(
        self,
        *,
        prompt: str,
        duration_input: float,
        images: list[str] | tuple[str, ...] = (),
        aspect_ratio: str = "16:9",
        resolution: str = "720p",
        seed: int | None = None,
        out_dir: str | Path,
        name_prefix: str = "wan",
        poll_s: float = 1.0,
        timeout_s: float = 900.0,
        api_key: str | None = None,
        quiet: bool = False,
        receipt_path: str | Path | None = None,
    ) -> dict[str, Any]:
        if api_key is None:
            api_key, _ = keys.get_api_key(KEY_PROVIDER)
        # Checked and fingerprinted before anything is uploaded or paid for. The receipt binds the exact request: its
        # fields, the endpoint, and each reference picture's bytes (upload URLs change between runs, the pictures do not).
        local_refs = [str(p) for p in images]
        self.build_request(prompt=prompt, duration_input=duration_input, resolution=resolution,
                           aspect_ratio=aspect_ratio, image_urls=local_refs, seed=seed)
        model_path = wan_r2v_path() if local_refs else wan_t2v_path()
        draft = self.build_request(prompt=prompt, duration_input=duration_input, resolution=resolution,
                                   aspect_ratio=aspect_ratio, image_urls=(), seed=seed)
        cost = self.cost_for(draft["duration"], resolution, len(local_refs))
        fingerprint = hashlib.sha256(json.dumps(
            {**draft, "endpoint": f"{base_url()}/{model_path}",
             "references": [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in local_refs]},
            sort_keys=True).encode()).hexdigest()
        receipt = Path(receipt_path) if receipt_path else None
        saved = read_json(receipt, {}) if receipt and receipt.is_file() else {}
        if saved and saved.get("fingerprint") != fingerprint:
            count = 1
            while (aside := receipt.with_name(f"{receipt.stem}.superseded-{count}.json")).exists():
                count += 1
            receipt.rename(aside)          # kept for the record; the inputs changed, so that job does not apply
            saved = {}
        request_id = str(saved.get("request_id") or "")
        if saved and not request_id:
            # Written just before a submission whose reply never arrived: the provider may have accepted (and billed) it.
            raise BackendError(f"The Wan submission recorded in {receipt.name} has no known outcome; it may already be "
                               "charged. Check the WaveSpeed dashboard for it before submitting this passage again.")
        if request_id:
            if not quiet:
                print(f"-> WaveSpeed {model_path}: fetching accepted request {request_id} (no new charge)", flush=True)
        else:
            image_urls = [self._upload_if_needed(p, api_key=api_key) for p in local_refs]
            payload = self.build_request(prompt=prompt, duration_input=duration_input, resolution=resolution,
                                         aspect_ratio=aspect_ratio, image_urls=image_urls, seed=seed)
            if not quiet:
                print(f"-> WaveSpeed {model_path}: 1 generation (~${cost:.2f}, {payload['duration']}s @ {resolution}, {aspect_ratio})", flush=True)
            if receipt:
                receipt.parent.mkdir(parents=True, exist_ok=True)
                write_json(receipt, {"request_id": "", "fingerprint": fingerprint, "model_path": model_path,
                                     "cost": cost, "submitting_at": time.time()})
            status, body = _http("POST", f"{base_url()}/{model_path}", api_key=api_key, json_body=payload)
            if status < 200 or status >= 300:
                if receipt:
                    receipt.unlink()       # refused outright: nothing was accepted, so nothing to recover
                raise BackendError(f"WaveSpeed Wan submit refused (HTTP {status}): {keys.redact(body[:300].decode('utf-8', errors='replace'))}")
            data = _parse_json(body, context="Wan submit").get("data") or {}
            request_id = str(data.get("id") or "")
            if not request_id:
                raise BackendError("WaveSpeed Wan submit returned no request ID")
            if receipt:
                write_json(receipt, {"request_id": request_id, "fingerprint": fingerprint, "model_path": model_path,
                                     "cost": cost, "submitted_at": time.time()})

        deadline = time.time() + float(timeout_s)
        video_url = ""
        while True:
            poll_status, poll_body = _http("GET", result_url(request_id), api_key=api_key)
            if poll_status < 200 or poll_status >= 300:
                raise BackendError(f"WaveSpeed Wan poll failed for request {request_id} (HTTP {poll_status})")
            poll_data = _parse_json(poll_body, context="Wan poll").get("data") or {}
            state = str(poll_data.get("status") or "")
            if state == TERMINAL_OK:
                outputs = poll_data.get("outputs") or []
                if not outputs:
                    raise BackendError(f"WaveSpeed Wan request {request_id} completed with no video outputs")
                video_url = str(outputs[0])
                break
            if state == TERMINAL_BAD:
                reason = keys.redact(str(poll_data.get("error") or "generation failed"))
                raise BackendError(f"WaveSpeed Wan request {request_id} failed: {reason}")
            if time.time() >= deadline:
                raise BackendError(f"WaveSpeed Wan request {request_id} timed out")
            time.sleep(float(poll_s))

        dl_status, video_bytes = _http("GET", video_url)
        if dl_status < 200 or dl_status >= 300:
            raise BackendError(f"WaveSpeed Wan video download failed for request {request_id} (HTTP {dl_status})")
        target_dir = Path(out_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        video_path = target_dir / f"{name_prefix}_{request_id}.mp4"
        video_path.write_bytes(video_bytes)
        return {
            "status": TERMINAL_OK,
            "request_id": request_id,
            "video": str(video_path),
            "cost": cost,
        }

    def open_render(self, **run) -> None:
        self._slug = run["slug"]
        self._out_dir = Path(run.get("out_dir") or f"renders_{self.name}")
        self._out_dir.mkdir(parents=True, exist_ok=True)
        self._timeout = float(run.get("timeout_s") or 900.0)
        self._api_key, source = keys.get_api_key(KEY_PROVIDER)
        print(f"WaveSpeed key loaded from {source} (Wan 2.6).")
        refs = [str(Path(p).expanduser()) for _, p in (run.get("cast_sheets") or [])]
        if run.get("subject_image"):
            refs.append(str(Path(run["subject_image"]).expanduser()))
        missing = [p for p in refs if not Path(p).exists()]
        if missing:
            raise BackendError(f"Reference sheet not found: {missing[0]} — nothing uploaded.")
        self._url_cache = {}       # pictures upload when a passage that uses them is submitted, once per render

    def render_segment(self, **job) -> dict[str, Any]:
        seg_id = job["segment_id"]
        seconds = int(job["duration_input"])
        images = [str(Path(p).expanduser()) for _, p in (job.get("images") or [])][:MAX_REFERENCE_IMAGES]
        resolution = str(self.resolution_name_for(job["width"], job["height"]) or "720p")
        aspect = self.nearest_aspect(job["width"], job["height"])
        print(f"   {seg_id}: {seconds}s @ {resolution} ({aspect}) ...", flush=True)
        res = self.generate(
            prompt=to_wan_prompt(job["prompt"], seconds),
            duration_input=job["duration_input"],
            images=images,
            aspect_ratio=aspect,
            resolution=resolution,
            seed=job.get("seed"),
            out_dir=self._out_dir,
            name_prefix=seg_id,
            timeout_s=self._timeout,
            api_key=self._api_key,
            receipt_path=self._out_dir / f"{seg_id}.wan-request.json",
        )
        return {
            "video": res.get("video") or "",
            "audio": "",
            "backend": self.name,
            "request_id": res.get("request_id"),
            "cost": float(res.get("cost") or 0.0),
        }

    def close_render(self) -> None:
        self._url_cache = None
