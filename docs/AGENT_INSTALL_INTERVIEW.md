# Guided AI Agent Installation & System Setup Interview ("Grill-Me" Playbook)

Use this playbook alongside [the main agent installation guide](INSTALL_WITH_AGENT.md) whenever a user asks you to install, diagnose, or tune **Mondo Music Video** for their specific machine and workflow.

Instead of guessing hardware limits, dumping a 12-question questionnaire, or triggering multi-gigabyte downloads unannounced, walk a **Decision Tree** along its **Decision Frontier**: ask **one focused question at a time**, pre-fill the facts yourself first, lead with a clear `(Recommended)` option backed by detected hardware evidence, and wait for the user's answer before asking the next dependent question.

---

## Core Interview Rules

1. **Facts Are Your Job; Decisions Are the User's Job.**
   Run read-only inspection first (OS, CPU/RAM, GPU/VRAM, disk space, Python/Git/FFmpeg, existing ComfyUI / `llama-server` / Ollama / LM Studio / vLLM / Whisper installs). Never ask the user to look up hardware specs or ports you can inspect safely yourself (within loopback and conventional install paths — never probe private unrelated folders).
2. **One Question at a Time (No Batch Overwhelm).**
   Present only the single highest-priority unlocked decision on the frontier, give 2–3 concrete options with `(Recommended)` first and a 1-sentence rationale tailored to their machine, then **stop and wait**.
3. **Respect the Decision Frontier.**
   Never ask Question B if its answer depends on unsettled Question A (for example, do not ask which H3 ComfyUI weights to download before deciding Local vs. Hosted rendering; do not walk individual add-ons if the user selects `MINIMUM GOOSE`).
4. **Hard Safety Gates Always Hold.**
   - Obtain **one clear combined download approval** (exact bytes where known, destinations, licenses/terms, separated from reused local assets) before installing large dependencies or downloading weights.
   - Obtain **explicit OAP signer acceptance** before importing signed starter/collection actors (unless the user already accepted that signer or chose `MINIMUM GOOSE` / decline).
   - Never spend paid API credits, run unrequested GPU inference, or silently overwrite existing ComfyUI workflows, models, credentials, or private assets.

---

## Phase 0: Silent Autonomous System Audit (Run Before Question 1)

Before asking your first question, silently gather the facts on the user's machine with read-only checks (following [PLATFORMS.md](PLATFORMS.md)):

- **OS & Shell**: Linux / macOS / WSL2 / native Windows (`pwsh` or PowerShell). Note RunPod or rented GPU cloud environment (`RUNPOD_POD_ID`, container mounts like `/workspace`, or SSH session; if so, also read [RUNPOD.md](RUNPOD.md) and [GPU_CLOUD.md](GPU_CLOUD.md)).
- **Core Toolchain**: Python `>=3.11`, Git, `ffmpeg` and `ffprobe` on `PATH`.
- **Compute & Memory**:
  - Physical system RAM + free swap/memory.
  - GPU name, driver/CUDA runtime (NVIDIA `nvidia-smi`), or Apple Silicon unified memory. *Missing `nvidia-smi` does not prove no GPU exists on macOS/AMD.*
  - Free disk space on the target checkout/data/model volumes (never count RAM as VRAM).
- **Existing Local Services & Weights** (ask consent before testing loopback `/v1/models` endpoints if unsure, or read existing configs/directories first):
  - Existing **ComfyUI** folder + installed H3 weights (`MiniMax-H3`, text encoders, video/audio VAEs, custom nodes).
  - Existing **OpenAI-compatible `/v1` writer or vision service** (`llama-server`, Ollama, LM Studio, vLLM, KoboldCpp) and GGUF weights already on disk.
  - Existing **Whisper** environment (`MMV_LYRICS_PYTHON`, `MMV_WHISPER_DIR`).
  - Existing **Mondo checkout / virtual environment**: check `runtime_source_info()` via `doctor` or `GET /api/status` (`runtime`) to spot whether `site-packages` vs. `editable-or-source` (`pip install -e .`) is active, and inspect existing `MMV_HOME` (`settings.json`, `actors/`, `styles/`, `api-profiles.json`) without modifying anything.

Open Turn 1 by presenting a compact **Detected System Snapshot** (4–6 bullet lines), then ask **Question 1**.

```text
Detected System Snapshot:
- OS / Shell: Windows 11 (native PowerShell) · Python 3.12.9 · FFmpeg/Git ready
- GPU / RAM: RTX 4090 (24 GB VRAM) · 64 GB RAM
- Disk: 420 GB free on workspace volume
- Existing services found: ComfyUI at D:\ComfyUI; no local OpenAI writer on port 8080
```

---

## The Setup Decision Tree

Track settled `[x]` vs. open `[ ]` branches internally so you never re-ask settled facts or jump ahead of blocked prerequisites:

```markdown
- [ ] 1. Environment & Install Layout (FRONTIER)
  - [ ] 1a. Target mode (Local workstation vs. RunPod/GPU Cloud) & persistent data dir (`MMV_HOME`)
  - [ ] 1b. Package mode (`editable-or-source` `pip install -e .` vs. standard venv install)
- [ ] 2. Install Tier (FRONTIER after Layout)
  - `MINIMUM GOOSE` -> skips Section 6 optional add-ons completely
  - `CHOOSE-YOUR-GOOSE` (default) -> unlocks Section 6 one add-on at a time
  - `MAXIMUM GOOSE` -> selects all hardware-supported add-ons automatically (still gated by Section 7 approval)
- [ ] 3. Video Renderer Strategy (Blocked until Tier/Hardware discussed)
  - [ ] 3a. Local H3 (`local_h3` / `comfy_sdk_h3`) vs. Hosted API (`wavespeed` MiniMax H3, `wan_2_6`, `seedance_2`, `seedance_2_5`, or custom adapter)
  - [ ] 3b. If Local: reuse existing ComfyUI + adapt private workflow graph (`H3_WORKFLOW_SETUP.md`) vs. fresh setup
  - [ ] 3c. If Hosted: reuse existing API account / multi-profile setup (`API_PROVIDER_SETUP.md`)
- [ ] 4. Prompt Writer & Reviewer (Laya) Stack (Blocked until Renderer is known so VRAM budget is accurate)
  - [ ] 4a. Writer source: existing `/v1` server vs. new local GGUF (`Qwen3-4B`/`8B`) vs. hosted OpenAI-compatible API
  - [ ] 4b. Rate-limit retry (`writer_retry_429`): an API writer retries only HTTP 429 refusals; gateway errors are retried only for a local writer
  - [ ] 4c. Laya placement (`cuda`, `mps`, `cpu`, `cuda_or_cpu`, `mps_or_cpu`)
- [ ] 5. Starter Assets & OAP Signer Acceptance (Unlocks unless `MINIMUM GOOSE`)
  - 4 bundled signed actors (`animal_pig`, `robobabe1`, `henchman_1`, `human_female_casual_01`) + 6 styles
- [ ] 6. Optional Add-Ons — Walk One at a Time (`CHOOSE-YOUR-GOOSE` only)
  - [ ] 6a. Stem separation / Instrument analysis (Demucs)
  - [ ] 6b. Automatic lyrics detection for lip-sync (Whisper)
  - [ ] 6c. Vision model (Style Harvest API vision vs. local mmproj quality check)
  - [ ] 6d. Agent / MCP integration (`pip install -e '.[mcp]'` for Claude Code / Codex / Antigravity / Hermes)
- [ ] 7. Single Download, License & Cost Approval Gate (Always final before installing/downloading)
```

---

## Turn-by-Turn Frontier Question Templates

Pick the first unsettled frontier node, adapt options strictly to what Phase 0 detected, and stop after one question.

### Frontier Node 1: Environment, Editable Source & Install Tier

Ask about the **Install Tier** first (folding any Windows editable-install note or RunPod storage note directly into the rationale if relevant):

```text
[Settled]: Audited hardware and existing paths (see Detected System Snapshot above).

### Frontier Decision 1: Choose Your Install Tier
Which setup scope fits how you want to run Mondo Music Video?

- (Recommended) Option A — CHOOSE-YOUR-GOOSE: Installs the core app, writer, Laya reviewer, and your chosen renderer, then lets us pick optional add-ons (starter cast/styles, stems, lyrics detection, vision checks) one by one based on your hardware.
- Option B — MINIMUM GOOSE: Bare bones only — core app, writer, local Laya review, and one renderer. No starter cast/styles, stem separation, lyrics detection, or vision quality check (you can add them later).
- Option C — MAXIMUM GOOSE: Pre-selects every optional component your machine can actually run smoothly, skipping or warning about anything that exceeds your GPU/RAM before asking download approval.

(On Windows, if you plan to inspect or tweak code, I also recommend editable install mode via `pip install -e .` so your active checkout matches what runs.)
```

Wait for the reply before continuing. If the user picks `MINIMUM GOOSE`, mark Sections 5 and 6 skipped and jump straight to Renderer & Writer!

---

### Frontier Node 2: Video Renderer Strategy (Hardware-Calibrated)

Adapt the `(Recommended)` badge honestly to the detected hardware:
- **NVIDIA GPU with ample VRAM + disk (or existing ComfyUI H3 stack):** Recommend reusing/connecting local ComfyUI H3 (`local_h3` / `comfy_sdk_h3`), while mentioning hosted API options (`wavespeed`, `wan_2_6`, `seedance_2_5`) if they want fast paid cloud renders without managing tens of GB of H3 weights.
- **macOS, CPU-only, small GPU (<12–16 GB VRAM), or tight disk:** Do **not** promise local H3 will fit; recommend **Hosted Rendering** (`wavespeed` MiniMax H3, `wan_2_6`, or `seedance_2` / `seedance_2_5`) with explicit pay-per-clip transparency, keeping everything else local.

```text
[Settled]: Tier = CHOOSE-YOUR-GOOSE. Target checkout = editable source (`C:\...\mondo-music-video`).

### Frontier Decision 2: Video Rendering Engine
How should video clips be rendered?

- (Recommended for your hardware) Option A — Hosted Cloud Renderer (`wavespeed` / `wan_2_6` / `seedance_2_5`): Keeps your local GPU free and avoids tens of GB of local H3 video model downloads. Clips are billed per passage by your chosen provider — you always see a cost quote first and nothing renders without your consent (or we can enable Prompts-Only mode + Single-Passage Test Render first).
- Option B — Local ComfyUI H3 (`local_h3` / `comfy_sdk_h3`): Zero per-clip render fees, using your own GPU and ComfyUI installation (requires ComfyUI + large H3 weights + compatible PyTorch/nodes; we adapt a private workflow copy without modifying your existing ComfyUI setup).
- Option C — Configure a custom API provider adapter: Use another hosted video service you already have an account with (following `docs/API_PROVIDER_SETUP.md`).
```

If Option A or C is chosen and the user asks which hosted backend/account to use, follow up with one concise question asking which provider(s) they already have accounts for (or want a named API profile for), reminding them never to paste secret keys into shared chat if they prefer entering them in the local Settings UI.
If Option B is chosen and an existing ComfyUI folder was not yet located, ask **one** question for its folder path before deciding whether any ComfyUI downloads are needed.

---

### Frontier Node 3: Prompt Writer & Laya Reviewer

Check whether an existing OpenAI-compatible `/v1` service (`llama-server`, Ollama, LM Studio, vLLM) or GGUF model was detected:
- **Existing local `/v1` writer detected:** Recommend reusing it and setting `laya_device` appropriately (`cpu` when VRAM is tight or shared with ComfyUI; `cuda`/`mps` when spare VRAM/unified memory is available). Note that you will test one real JSON generation — not just `/v1/models` — before calling it ready.
- **No local writer found & >=8 GB VRAM/unified memory free:** Recommend `Qwen3-4B-Q4_K_M.gguf` (2.50 GB weights, `8192` context, `--reasoning off --jinja`) or `Qwen3-8B-Q4_K_M.gguf` (5.03 GB weights) via `llama.cpp`, or an existing hosted OpenAI-compatible API account.
- **CPU-only / tightly constrained machine:** Recommend an existing hosted OpenAI-compatible writer profile (plus enabling `writer_retry_429` if using rate-limited free/tier-1 endpoints) or a small 4B GGUF with explicit slower CPU speed expectations.

```text
[Settled]: Renderer = Hosted WaveSpeed / Wan 2.6. Laya (0.85 GB) fits on CPU or CUDA.

### Frontier Decision 3: Prompt Writer & Reviewer Placement
Mondo needs one LLM writer (for passage visual prompts) plus local Laya review (~0.85 GB). How would you like to run the writer?

- (Recommended) Option A — Local `llama.cpp` with Qwen3-4B Q4_K_M (2.50 GB) + Laya on GPU/CUDA: Fully offline, zero token fees, fits comfortably alongside your hardware with `--reasoning off --jinja` at 8192 context.
- Option B — Reuse an existing local tool (Ollama / LM Studio / existing llama-server): Tell me which tool/port you already run and we will inspect `/v1/models` and reuse its weights without downloading another LLM.
- Option C — Hosted OpenAI-compatible Writer API (with optional 429 rate-limit backoff): Best if you want higher-capacity cloud writing (also supports multiple named API profiles for writer/vision/video).
```

---

### Frontier Node 4: Bundled Starter Assets & OAP Signer Acceptance (`CHOOSE-YOUR-GOOSE` / `MAXIMUM GOOSE`)

Never import signed actors silently without presenting the starter cast & signer facts:

```text
[Settled]: Tier = CHOOSE-YOUR-GOOSE; Renderer = ...; Writer = ...

### Frontier Decision 4: Starter Cast & Style Presets (0 MB External Download)
Mondo includes 4 signed OAP starter actors (`animal_pig`, `robobabe1`, `henchman_1`, `human_female_casual_01`) and 6 public style presets (`sun_bleach`, `nature_doc`, `industrial_decay`, `noir_bw`, `gel_wash_psych`, `crt_1990s`) right in the repository.

Importing signed `.oap` actors requires your explicit trust acceptance of the starter-cast Ed25519 signer (all 4 actors enforce strict safety riders). Should we include and accept the starter cast and styles?

- (Recommended) Option A — Yes, install all 4 starter actors (accepting the starter-cast signer) and all 6 style presets.
- Option B — Install the 6 style presets only (`pending_signer` for actors until you inspect them in the UI).
- Option C — Skip all starter assets (use `-SkipStarterAssets` / `--skip-starter-assets`).
```

---

### Frontier Node 5: Optional Add-Ons — One by One (`CHOOSE-YOUR-GOOSE` Only)

Walk only the remaining relevant optional add-ons **one per turn**, keeping the exact honest trade-offs from `INSTALL_WITH_AGENT.md`:

1. **Instrument Analysis / Stem Separation (Demucs, MIT):**
   - Ask whether they want cuts/energy driven by isolated `drums`, `bass`, `vocals`, or `other` stems (~20 MB `demucs` package + `htdemucs` 81 MB recommended for everyone; `htdemucs_ft` 324 MB only if >=3 GB free VRAM and stray bleed matters; `htdemucs_6s` 53 MB only for guitar/piano).
2. **Automatic Lyrics Detection (Whisper, MIT — for Lip-Sync Mode):**
   - Ask whether they want auto-timed lyrics extraction instead of manual typing/pasting, citing existing `MMV_LYRICS_PYTHON` / `MMV_WHISPER_DIR` reuse first or exact size (`tiny` 75 MB -> `large-v3` 3.1 GB requiring ~10.2 GB VRAM or CPU fallback at ~164s/song-minute).
3. **Vision Capabilities (Style Harvest & Frame Quality Check):**
   - Clarify the two separate uses: **Style Harvest** (API or local vision-capable `/v1` model turning reference images into reusable styles) vs. **Vision Quality Check** (optional slower post-render frame checker via local `--mmproj`).
4. **Agent / MCP Server Setup (`pip install -e '.[mcp]'`):**
   - Ask whether they operate Mondo through Claude Code, Codex, Antigravity, or Hermes via the **82-tool MCP server** (`mondo-music-video-mcp`), so you can install `.[mcp]` and generate the exact stdio JSON config path for their client.

---

## Phase 1 Gate: The Single Combined Download & Config Proposal

Once the Decision Frontier is empty, **stop and present one crisp master approval table** before executing any large downloads or `install` steps:

```markdown
### Setup & Download Approval Summary

**Reused from your machine (0 bytes downloaded):**
- Existing ComfyUI / GGUF / Whisper paths (or "None")

**Packages & Models to Download / Install:**
| Component | Source / Package | Exact Size / Estimate | Destination | License / Terms |
| --- | --- | --- | --- | --- |
| Mondo app & core deps | Local checkout (`pip install -e .`) + PyTorch/wheels | ... | `.venv/` | Apache-2.0 |
| Laya prompt reviewer | HuggingFace (`laya-download.json`) | ~0.85 GB | `<data>/models/...` | ... |
| ...chosen writer / stems / whisper... | ... | ... | ... | ... |

**Total Download:** ~X.XX GB | **Target Volume Free Space:** YYY GB (sufficient headroom)
**Starter Assets & OAP Signer:** Approved / Skipped
**Automatic Updates:** Off (`--no-auto-update`)
**Paid Calls During Install:** $0 (API keys entered in Settings UI; nothing generates without quote + consent)

Reply "Approved" to run the installation and configuration now.
```

---

## Phase 2: Execution & Hardware-Safe Configuration

Only after the user approves the proposal:

1. **Install non-interactively** with editable mode when developing/troubleshooting (`pip install -e .`):
   - Linux / macOS / WSL: `bash install.sh --non-interactive` (add `--accept-starter-signer` or `--skip-starter-assets` per user choice), and `.venv/bin/python -m pip install -e .` (plus `' .[mcp]'` if requested).
   - Native Windows (`pwsh`): `.\install.ps1 -NonInteractive` (add `-AcceptStarterSigner` or `-SkipStarterAssets`), and `.\.venv\Scripts\python.exe -m pip install -e .` (set `$env:PYTHONUTF8 = "1"`).
2. **Download & verify weights with checksums:** run `download-laya` and verified SHA-256 downloads for approved weights into temporary files first.
3. **Apply calibrated Studio Settings (`settings.json` / UI / API while idle):**
   - Set `writer_url`, `writer_model`, `writer_mode`, `laya_model_dir`, `laya_device`, renderer paths/backend, and optional `writer_retry_429` (if using hosted rate-limited API writers).
   - Keep `auto_updates: false` unless explicitly requested.
   - If using local H3, adapt a **private** workflow copy and verify a built submission graph per [H3_WORKFLOW_SETUP.md](H3_WORKFLOW_SETUP.md).
   - Leave API keys to be entered by the user in Settings (or via separate private environment variables without printing secrets in logs/chat).
4. **Verify active source & diagnostics:**
   - Run `doctor` and check `runtime` (`python_executable`, `package_path`, `install_mode`).
   - Start cleanly (`bash start.sh --background` or `python -m mmv.setup serve --port 8091 --no-auto-update`) and verify `/api/version`, `/api/integrity` (`intact: true`), `/api/status`, `/api/catalog`, and starter cast/styles.
5. **Recommend First-Production Safety Workflow:**
   - On hosted/paid renderers (such as WaveSpeed H3 or Wan 2.6), suggest enabling **Prompts only (review & approve before rendering)** + **Strict director mode** for the user's first run, and test-rendering a single passage (`seg000`) before approving the full song render.

---

## Phase 3: Honest Readiness Report

Conclude with a transparent three-state report:
- **Installed:** Core app, Python env (`editable-or-source` vs. `site-packages`), live URL (`http://127.0.0.1:8091`), starter cast/styles (`installed` / `preserved` / `pending_signer` / `skipped`), optional add-ons.
- **Configured:** Active writer model/URL, Laya device, active renderer, data directory (`MMV_HOME`), and how to start/stop cleanly.
- **Generation Verified vs. Pending:** Explicitly distinguish what was only listed (`/v1/models`) vs. JSON-tested vs. **not yet generation-verified** (asking for explicit user authorization before any paid API call or GPU test render).
