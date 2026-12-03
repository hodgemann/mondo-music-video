# Production Feedback & Remediation To-Do List

Source: a collaborator's real-world production test (a 31-passage calm video; Windows local install, OpenAI-compatible writer, CPU Laya, WaveSpeed MiniMax H3). Contributed by [hellonearthis](https://github.com/hellonearthis); see [COLLABORATOR_REVIEW.md](COLLABORATOR_REVIEW.md) for how each item was integrated in release 1.12.5.

---

## P0 — Creative Control & Preventing Unwanted Paid Renders

### 1. Two-Stage "Prompts-Only / Review Before Render" Workflow
- **Problem:** `mmv/worker.py` currently runs prompt writing, validation, and paid/GPU rendering inside one continuous operation. Creators cannot inspect or approve all generated prompts before WaveSpeed (or another paid renderer) starts charging.
- **To-Do:**
  - [x] Add `prompts_only: bool` (or `stop_after_prompts: bool`) on production requests across `webapp/mondo_web.py`, `mmv/pipeline.py`, `mmv/services.py`, `mmv/worker.py`, `mmv/agent.py`, and `mmv/mcp_server.py`.
  - [x] Stop cleanly after `prompts.json` is written and validated, saving `prompts-ready.json` for review/resume.
  - [x] Add a **Review & Approve Prompts** UI view (`#review-prompts-btn`, `#prompts-review-dialog`) plus REST/CLI/MCP equivalents (`read_run_prompts`, `update_run_prompt`, `rewrite_run_prompt`, `preview_render_prompts`) so directors can inspect, edit (with pre-flight guardrail `warnings`), selectively regenerate individual passages, or quote rendering for approved prompts before consenting to paid rendering.

### 2. Single-Passage Test Rendering & Selective Clip Regeneration
- **Problem:** Passage takes/rerolls in `mmv/takes.py` are currently restricted to `local_h3`. Creators using hosted renderers cannot test-render a single passage before committing to a full production.
- **To-Do:**
  - [x] Allow quoting and rendering a single passage (or selected subset) on any backend via `POST /api/runs/{run_id}/render/quote` (`segments: [...]`), the Review & Approve Prompts UI (**Test render passage** button + inline clip playback via `GET /api/runs/{run_id}/renders/{segment_id}`), and `preview_render_prompts`.
  - [x] Cache rendered test clips in `renders.json` so approving the full production quotes `$0` for already-rendered clips and reuses them without re-rendering (and automatically invalidate a passage's cached test clip when its prompt is edited or regenerated).

### 3. Clarify & Enforce "Use only my custom entries" (`mode: "replace"`)
- **Scope.** `"replace"` applies to one of nine editable `VOCAB_TABLES` at a time (`settings`, `subject_types`, `mechanisms`, `lighting`, `tonal_registers`, `costume`, `footage_anchors`, `practical_effects`, `shot_scales`). Camera moves follow musical energy and rigging is separate. The writer can add prose, and enabled Thematic Worlds, narrative acts and departures can replace sampled shot terms.
- **To-Do:**
  - [x] Clarify in `webapp/index.html` and documentation that `"replace"` constrains the sampled vocabulary tables, and add an opt-in **Strict Director Mode** toggle (`strict_director_mode`).
  - [x] In 1.12.6, name the per-tab behavior, offer a bulk action for filled categories, and screen strict-mode planning and rewrites with the writer's term checks. See [issue #1](https://github.com/hodgemann/mondo-music-video/issues/1).
  - [x] In **Strict Director Mode** (opt-in, leaving `mmv/protected_scheme.py` pins untouched), pass explicit boundary constraints (`director_constraints`) in writer job metadata so custom vocabulary, storyboard panels, and user direction act as hard boundaries.
  - [x] Add a deterministic post-write lexical check (`mmv/director_guard.py`) flagging unrequested high-energy/chaotic terms (e.g., `camera shake`, `whip pan`, `confetti`, `soot`, `cobweb`, `flash powder`, `medical archive footage`) when slow/calm or strict director mode is active.

---

## P1 — Validation, Storyboard Adherence & Moderation Safety

### 4. Expand Validation Beyond Laya's 4-Question Technical Clipboard
- **Problem:** In `mmv/engine/validators/laya_semantic.py`, Laya only scores `visual_density`, `structural_completeness`, `style_adherence`, and `restriction_adherence` (`nudity`/`gore`/`violence`/`sexual_content`). It does not check storyboard fidelity, wardrobe continuity, animal/habitat accuracy, camera-speed directives, or child-character moderation safety.
- **To-Do:**
  - [x] Add an opt-in pre-render validation step after writer generation in `mmv/director_guard.py` and `mmv/worker.py`:
    - **Storyboard & Directive Check:** Attach storyboard continuity constraints and enforce negative directives (e.g. `remain/stay awake` vs `sleeping`) plus calm/slow camera pacing guards under `strict_director_mode`, with optional opt-in LLM semantic continuity auditing (`semantic_director_critic`).
    - **Child-Safe / Moderation Pre-Flight Guard:** Flag moderation-sensitive or overly anatomical descriptions before submitting to remote renderers when `nudity=none` / `sexual_content=none` or child/lullaby context applies.

### 5. Improve WaveSpeed Moderation Failure Diagnostics
- **Problem:** When WaveSpeed rejects a clip for sensitive content, users lack immediate visibility into which prompt sentence or token triggered the rejection.
- **To-Do:**
  - [x] In `mmv/worker.py` (wrapping renderer failures without editing pinned `mmv/engine/backends/wavespeed.py`), log and surface the passage ID, backend name, provider error/request ID, and the exact `prompts.json` path and key in the error message and `operation.log`.

---

## P2 — Writer Reliability, Windows Diagnostics & New Backends

### 6. Configurable HTTP 429 / Transient Error Backoff for Writers
- **Problem:** In `mmv/engine/writer.py`, `urllib.request.urlopen` fails immediately on `HTTPError` (HTTP 429) without reading `Retry-After` or backing off.
- **To-Do:**
  - [x] Add an explicit, user-configurable **Writer Rate-Limit Retry** setting in Settings (default off / `writer_retry_429: false` to respect the no-silent-paid-retry rule; opt-in backoff of `60s / 120s / 240s` honoring `Retry-After` headers).
  - [x] Implement the retry transport in `mmv/writer_usage.py` and `mmv/worker.py` outside `mmv/engine/writer.py` (which is pinned by `mmv/protected_scheme.py`) so protected scheme pins remain unchanged.

### 7. Windows Active-Source & Environment Diagnostics
- **Problem:** Users editing repository files on Windows could not easily tell when `.venv` was executing a non-editable wheel in `site-packages`.
- **To-Do:**
  - [x] Print `sys.executable`, `mmv.__file__` package path, and editable vs. `site-packages` install status at startup in `mmv/setup.py` and expose them in `doctor(store)` and `/api/status` (`runtime`).
  - [x] Update installation platform documentation ([PLATFORMS.md](PLATFORMS.md)) to highlight `pip install -e .` for users planning to inspect or patch source files.

### 8. Add Hosted Wan Video Backend Option
- **Problem:** Creators requested hosted **Wan** models alongside MiniMax H3 and Seedance.
- **To-Do:**
  - [x] Implement `WaveSpeedWanBackend` (`wan_2_6`) in `mmv/wan_backend.py` with capability validation, `to_wan_prompt` translation, discrete 5/10/15s lattice, 720p/1080p pricing, and T2V/R2V path routing, registered in `mmv/render.py`, `webapp/mondo_web.py`, `mmv/api_profiles.py`, and `mmv/setup.py` without touching pinned `mmv/protected_scheme.py` files.

---

## Suggested Execution Order

1. **Startup source-path diagnostics** (quick win, zero risk to protected pins)
2. **WaveSpeed moderation error + request ID surfacing** (`mmv/engine/backends/wavespeed.py`)
3. **Opt-in Writer HTTP 429 `Retry-After` backoff** (unpinned transport wrapper + Settings toggle)
4. **Prompts-only stop & "Review / Edit / Approve Prompts" stage** (highest financial & creative safety impact)
5. **Strict Director Mode + pre-render continuity/moderation guardrails**
6. **Single-passage test rendering for hosted backends + Wan backend**

---

## How the items landed in release 1.12.5

The collaborator's implementation was integrated with these changes (details in [COLLABORATOR_REVIEW.md](COLLABORATOR_REVIEW.md)):

- **Hand edits are checked.** Editing a prompts-only draft runs the edit through the same Mondo checks and Laya review as a written prompt, as one confirmed operation; a failing edit never replaces the prompt. Strict Director findings block the edit instead of returning warnings.
- **Every new check is opt-in.** The moderation and child-safe wording checks run only under Strict Director mode, so default videos keep Mondo's own checks. The director options apply to music videos; the ident form offers Prompts only.
- **Paid calls are quoted and never retried.** The semantic director critic's extra writer call is in the quote (and in the cost accepted for an edit or rewrite). The writer retry resends an HTTP 429 refusal for any writer, and a 502/503/504 gateway error only for a local writer.
- **Render quotes for a draft are bound** to the prompts, passages and reused test clips they priced; a change before consent asks for a new preview. A named test render never assembles, even for a one-passage ident.
- **Wan 2.6 follows WaveSpeed's published contract:** `reference_files` (up to three, named `character1`, ...), 5 or 10 s passages, 16:9 or 9:16 sizes, and reference clips priced at duration plus 5 s. Each accepted job is saved as a receipt so a rerun fetches it instead of paying again.
