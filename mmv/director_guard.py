"""Pure functional pre-render continuity, calm-pacing, and moderation guardrails.

Enforces opt-in Strict Director Mode boundaries and child-safe/moderation
pre-flight checks on generated passage prompts without modifying any pinned
writer template or schema validator in `mmv/protected_scheme.py`.
"""
from __future__ import annotations

from dataclasses import replace
import json
import logging
import re
from typing import Any

_CALM_DIRECTION_RE = re.compile(
    r"\b(?:calm|calming|slow|gentle|lullaby|bedtime|soothing|peaceful|serene|quiet|tranquil|"
    r"soft|softly|hushed|hush|sleepy|drowsy|slumber|nap|unhurried|meditative|lull|lulling|"
    r"cradle|restful|relaxing|still|placid)\b",
    re.IGNORECASE,
)
_CHILD_SAFE_CONTEXT_RE = re.compile(
    r"\b(?:child|children|lullaby|bedtime|kid|kids|young|nursery|toddler|infant)\b",
    re.IGNORECASE,
)

_STRICT_MODERATION_RE = re.compile(
    r"\b(naked|nude|unclothed|undressed|lingerie|underwear|exposed\s+(?:chest|torso|breasts?))\b",
    re.IGNORECASE,
)
_CHILD_ANATOMY_MODERATION_RE = re.compile(
    r"\b(bare\s+skin|detailed\s+anatomy|anatomical\s+detail|pubescent|sensual|seductive)\b",
    re.IGNORECASE,
)
_NEGATION_PREFIX_RE = re.compile(r"\b(?:no|not|never|without)\s+$", re.IGNORECASE)

_CHAOTIC_PACING_TERMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("camera shake", re.compile(r"\bcamera\s*:?\s+shakes?\b", re.IGNORECASE)),
    ("shaky cam", re.compile(r"\bshaky[- ]cam\b", re.IGNORECASE)),
    ("handheld shake", re.compile(r"\bhandheld\s+shakes?\b", re.IGNORECASE)),
    ("whip pan", re.compile(r"\bwhip[- ]pans?\b|\bcamera\s*:?\s+whips?\b", re.IGNORECASE)),
    ("fast camera motion", re.compile(
        r"\bcamera\s*:?\s+(?:tracks?|pans?|push(?:es)?|pulls?|rolls?|trucks?|whips?|arcs?|tilts?|pedestals?)\b"
        r"[^.!?\n;]{0,56}?\bat\s+fast\s+speed\b", re.IGNORECASE)),
    ("frantic montage", re.compile(r"\bfrantic\s+montages?\b", re.IGNORECASE)),
    ("chaotic montage", re.compile(r"\bchaotic\s+montages?\b", re.IGNORECASE)),
    ("strobing", re.compile(r"\bstrobing\b", re.IGNORECASE)),
    ("strobe", re.compile(r"\bstrobes?\b", re.IGNORECASE)),
    ("rapid-fire cuts", re.compile(r"\brapid[- ]fire\s+cuts?\b", re.IGNORECASE)),
    ("frenetic", re.compile(r"\bfrenetic\b", re.IGNORECASE)),
)

_EXTRANEOUS_EFFECT_TERMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("confetti", re.compile(r"\bconfetti\b", re.IGNORECASE)),
    ("soot", re.compile(r"\bsoot\b", re.IGNORECASE)),
    ("cobweb", re.compile(r"\bcobwebs?\b", re.IGNORECASE)),
    ("flash powder", re.compile(r"\bflash[- ]powder\b", re.IGNORECASE)),
    ("medical archive footage", re.compile(r"\bmedical\s+archive(?:\s+footage)?\b", re.IGNORECASE)),
    ("archival medical", re.compile(r"\barchival\s+medical\b", re.IGNORECASE)),
    ("autopsy", re.compile(r"\bautops(?:y|ies)\b", re.IGNORECASE)),
    ("surgical footage", re.compile(r"\bsurgical\s+footage\b", re.IGNORECASE)),
    ("wet-flesh effects", re.compile(r"\bwet[- ]flesh\b", re.IGNORECASE)),
    ("convent laundry", re.compile(r"\bconvent\s+laundry\b", re.IGNORECASE)),
    ("forensic case footage", re.compile(r"\bforensic\s+case\s+footage\b", re.IGNORECASE)),
    ("medical instructional footage", re.compile(r"\bmedical\s+instructional\s+footage\b", re.IGNORECASE)),
)

_AWAKE_DIRECTIVE_RE = re.compile(
    r"\b(?:remain|stay|stays|staying)\s+awake\b|\b(?:do\s+not|never|not)\s+sleep(?:ing)?\b",
    re.IGNORECASE,
)
_SLEEPING_STATE_RE = re.compile(r"\b(?:fast\s+asleep|sleeping|slumbering|asleep)\b", re.IGNORECASE)


def _creative_context_text(request: dict[str, Any], storyboard_ctx: dict[str, Any] | None = None) -> str:
    """Collect the user's explicit creative text (direction, theme, storyboard panels) in lowercase."""
    parts: list[str] = [
        str(request.get("direction") or ""),
        str(request.get("conceptual_theme") or ""),
    ]
    board = storyboard_ctx if isinstance(storyboard_ctx, dict) else (
        request.get("storyboard") if isinstance(request.get("storyboard"), dict) and request["storyboard"].get("enabled") else None
    )
    if isinstance(board, dict):
        guidance = board.get("guidance")
        if guidance:
            parts.append(str(guidance))
        for key in ("panels", "shots"):
            for item in board.get(key) or ():
                if isinstance(item, dict) and item.get("direction"):
                    parts.append(str(item["direction"]))
    return "\n".join(parts).lower()


def vocabulary_additions(tables: dict) -> dict[str, set[str]]:
    """Terms added to each pool, excluding entries that the same override removes."""
    return {
        table: {term.strip() for term in spec.get('add', ()) if isinstance(term, str) and term.strip()}
        - {term.strip() for term in spec.get('exclude', ()) if isinstance(term, str)}
        for table, spec in tables.items()
    }


def allowed_context_text(request: dict[str, Any], storyboard_ctx: dict[str, Any] | None = None) -> str:
    """Include explicit vocabulary additions as permission for effects and camera wording."""
    additions = vocabulary_additions(request.get('custom_vocabulary') or {})
    terms = set().union(*additions.values(), request.get('strict_preset_terms', ()))
    return '\n'.join((_creative_context_text(request, storyboard_ctx), *sorted(terms))).lower()


def is_calm_direction(request: dict[str, Any], storyboard_ctx: dict[str, Any] | None = None) -> bool:
    """True when creative direction/storyboard asks for calm, slow, gentle, or lullaby pacing."""
    # A panel can set pacing for the production, while the aligned passage controls term allowances.
    return bool(_CALM_DIRECTION_RE.search(_creative_context_text(request, storyboard_ctx))
                or (storyboard_ctx is not None and _CALM_DIRECTION_RE.search(_creative_context_text(request))))


def calm_score_for_planning(score: Any, request: dict[str, Any], *, max_energy: float = 0.35) -> Any:
    """Return a planning copy of ScoreMap capped to calm montage grammars when strict_director_mode + calm pacing apply."""
    if not request.get("strict_director_mode") or not is_calm_direction(request):
        return score
    preserve_peak = request.get("ref_policy") == "fragmentation"
    label_map = {
        "high": "mid" if preserve_peak else "low",
        "peak": "peak" if preserve_peak else "mid",
    }
    capped_sections = [
        replace(
            sec,
            label=label_map.get(getattr(sec, "label", "low"), getattr(sec, "label", "low")),
            energy=min(float(getattr(sec, "energy", 0.0)), max_energy),
        )
        for sec in getattr(score, "sections", ())
    ]
    capped_beat_energy = [min(float(val), max_energy) for val in getattr(score, "beat_energy", ())]
    return replace(score, beat_energy=capped_beat_energy, sections=capped_sections)


def _has_unnegated_match(text: str, pattern: re.Pattern[str]) -> str | None:
    """Return the first matched phrase not immediately preceded by 'no/not/never/without ', or None."""
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 16) : match.start()]
        if not _NEGATION_PREFIX_RE.search(prefix):
            return match.group(0)
    return None


def director_job_constraints(request: dict[str, Any], storyboard_ctx: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Build opt-in writer job boundary directives when strict_director_mode is enabled."""
    if not request.get("strict_director_mode"):
        return None
    return {
        "strict_mode": True,
        "calm_pacing_requested": is_calm_direction(request, storyboard_ctx),
        "has_storyboard": bool(storyboard_ctx),
        "rules": [
            "Treat director_direction, storyboard panels, and custom vocabulary as hard boundaries; do not invent unrequested props, particle effects (confetti, soot, cobwebs, flash-powder), medical/archival footage, or surreal anatomical mutations.",
            "Preserve each cast member's identity and wardrobe consistently across all shots without swapping clothing or accessories.",
            "Keep all character descriptions age-appropriate and fully clothed without unnecessary anatomical detail.",
            "Follow requested camera pacing strictly (no camera shake, whip pans, or frantic montages when calm/slow pacing is directed) and honor explicit negative directives (e.g. subjects staying awake).",
            "The example job and answer in your instructions are illustrative only; never reuse their values (medical archive footage, wet-flesh effects, extraction, convent laundry, damp fabric).",
            "Use a listed element only when this passage's job or the creative brief explicitly calls for it and it satisfies the moderation and continuity rules.",
        ],
    }


def prompt_guard_problems(prompt: str, request: dict[str, Any], *, storyboard_ctx: dict[str, Any] | None = None) -> list[str]:
    """Return pre-render validation findings for moderation safety and opt-in Strict Director adherence."""
    # Every check here is part of opt-in Strict Director mode: without it, Mondo's own checks decide alone (the default).
    if not prompt or not request.get("strict_director_mode"):
        return []
    return _prompt_checks(request, storyboard_ctx)(prompt)


def _prompt_checks(request, storyboard_ctx, *, global_pools=False):
    context_text = allowed_context_text(request, storyboard_ctx)
    pacing = [(label, pattern) for label, pattern in _CHAOTIC_PACING_TERMS
              if not _has_unnegated_match(context_text, pattern)] if is_calm_direction(request, storyboard_ctx) else []
    effects = [(label, pattern) for label, pattern in _EXTRANEOUS_EFFECT_TERMS
               if not _has_unnegated_match(context_text, pattern)]
    awake = _AWAKE_DIRECTIVE_RE.search(_creative_context_text(request, None if global_pools else storyboard_ctx))

    def problems(prompt):
        findings = []
        if matched := _has_unnegated_match(prompt, _STRICT_MODERATION_RE):
            findings.append(f"Moderation pre-flight guard: replace '{matched}' with clothed, age-appropriate physical action to avoid renderer content rejection.")
        if matched := _has_unnegated_match(prompt, _CHILD_ANATOMY_MODERATION_RE):
            findings.append(f"Child-safe moderation guard: remove unnecessary anatomical/suggestive phrase '{matched}' and keep descriptions simple and clothed.")
        findings.extend(f"Strict director pacing guard: calm/slow direction disallows unrequested '{label}'."
                        for label, pattern in pacing if _has_unnegated_match(prompt, pattern))
        findings.extend(f"Strict director boundary guard: remove unrequested element '{label}' outside your direction, storyboard or custom vocabulary."
                        for label, pattern in effects if _has_unnegated_match(prompt, pattern))
        if awake and (matched := _has_unnegated_match(prompt, _SLEEPING_STATE_RE)):
            findings.append(f"Strict director continuity guard: direction specifies staying awake, but prompt describes '{matched}'.")
        return findings

    return problems


def strict_term_problems(term, request, storyboard_ctx=None):
    return prompt_guard_problems(term, request, storyboard_ctx=storyboard_ctx)


def strict_term_filter(request, storyboard_ctx=None, *, global_pools=False):
    """Build the reusable pool predicate once per creative context, when Strict Director is on."""
    if not request.get('strict_director_mode'):
        return None
    problems = _prompt_checks(request, {} if global_pools else storyboard_ctx, global_pools=global_pools)
    return lambda term: not problems(term)


def strict_vocabulary(vocab, request, storyboard_ctx=None, *, global_pools=False):
    """Screen each planner pool with the writer's checks, preserving any pool with no match."""
    term_allowed = strict_term_filter(request, storyboard_ctx, global_pools=global_pools)
    if term_allowed is None:
        return vocab

    def compatible(name, terms):
        kept = list(filter(term_allowed, terms))
        if terms and not kept:
            logging.getLogger(__name__).warning('Strict Director found no compatible term in %s. Using the original pool.', name)
        return kept or terms

    filtered = {name: compatible(name, terms) if isinstance(terms, list) else terms
                for name, terms in vocab.items()}
    if 'camera_by_energy' in vocab:
        filtered['camera_by_energy'] = {band: compatible(f'camera_by_energy[{band}]', pool)
                                        for band, pool in vocab['camera_by_energy'].items()}
    return filtered


_SEMANTIC_CRITIC_SYSTEM = (
    "You are a film-continuity and creative-direction auditor reviewing one generated video prompt against the "
    "director's brief, cast descriptions, and storyboard panels.\n"
    "Audit ONLY for clear semantic contradictions:\n"
    "1. Cast identity, species, wardrobe, or accessory swaps between characters or against cast descriptions.\n"
    "2. Unrequested surreal anatomical mutations (e.g., winged giraffes, feathered mammals, extra limbs) not in the brief.\n"
    "3. Wrong habitats or unrequested intrusive elements/effects contradicting the direction or storyboard.\n"
    "4. Contradictions of explicit storyboard actions or negative directives (e.g., sleeping when told to stay awake).\n"
    'Respond with strict JSON only: {"pass": true, "issues": []} when faithful, or '
    '{"pass": false, "issues": ["brief specific contradiction", ...]} when clear contradictions exist.'
)


def build_semantic_critic_messages(
    prompt: str,
    request: dict[str, Any],
    *,
    storyboard_ctx: dict[str, Any] | None = None,
    cast_digest: str = "",
) -> tuple[str, str]:
    """Build deterministic (system_prompt, user_payload) messages for the optional semantic director critic."""
    payload: dict[str, Any] = {
        "director_direction": str(request.get("direction") or ""),
        "conceptual_theme": str(request.get("conceptual_theme") or ""),
        "strict_director_mode": bool(request.get("strict_director_mode")),
        "cast_digest": str(cast_digest or ""),
        "storyboard": storyboard_ctx if storyboard_ctx else None,
        "generated_prompt": str(prompt or ""),
    }
    return _SEMANTIC_CRITIC_SYSTEM, json.dumps(payload, indent=2)


def semantic_critic_verdict(raw: str) -> tuple[list[str], bool]:
    """(issues, indeterminate): indeterminate is True when the reply held no readable verdict, so callers can say so
    instead of reading silence as a pass."""
    issues = parse_semantic_critic_response(raw)
    if issues:
        return issues, False
    text = raw if isinstance(raw, str) else ""
    start, end = text.find("{"), text.rfind("}")
    try:
        parsed = json.loads(text[start:end + 1]) if 0 <= start < end else None
    except (ValueError, TypeError):
        parsed = None
    # Only {"pass": true} (with no issues) is a pass; a boolean must be a real boolean, and a fail must name an issue.
    clear_pass = isinstance(parsed, dict) and parsed.get("pass") is True and not parsed.get("issues")
    return [], not clear_pass


def parse_semantic_critic_response(raw: str) -> list[str]:
    """Parse semantic director critic JSON output, failing open on empty or malformed replies."""
    if not isinstance(raw, str) or not raw.strip():
        return []
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
        elif len(lines) >= 2:
            text = "\n".join(lines[1:]).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return []
    try:
        parsed = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, dict) or parsed.get("pass") is True:
        return []
    if parsed.get("pass") is not False:
        return []
    raw_issues = parsed.get("issues")
    if not isinstance(raw_issues, list):
        return []
    cleaned = [str(item).strip() for item in raw_issues if isinstance(item, str) and item.strip()]
    return [f"Semantic director critic: {issue}" for issue in cleaned[:5]]
