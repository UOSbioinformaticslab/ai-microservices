"""
Standalone Gemini model discovery and probing utility.

Discovers models supporting `generateContent`, ranks them for fast text/SQL
workloads (newest version first, `flash-lite` -> `flash` -> `pro`, stable
before preview/exp), and probes them with a minimal request to filter out
models that return 404 NOT_FOUND or other availability errors.

Run directly:
    python helpers/probe.py
"""

import os
import re
from typing import Optional
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

EXCLUDED_KEYWORDS = (
    "embedding",
    "tts",
    "image",
    "audio",
    "robotics",
    "computer-use",
    "deep-research",
    "customtools",
    "veo",
    "imagen",
    "lyria",
    "nano-banana",
    "pro",
)

VERSION_RE = re.compile(r"^gemini-(\d+(?:\.\d+)?)")


def _strip_models_prefix(name: str) -> str:
    return name[7:] if name.startswith("models/") else name


def _is_candidate_model(short_name: str) -> bool:
    lower = short_name.lower()
    if not lower.startswith("gemini-"):
        return False
    if any(kw in lower for kw in EXCLUDED_KEYWORDS):
        return False
    # Skip `*-latest` aliases so we pick explicit, deterministic versions
    if lower.endswith("-latest"):
        return False
    return True


def _parse_version(short_name: str) -> tuple[int, ...]:
    match = VERSION_RE.match(short_name.lower())
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _tier_rank(short_name: str) -> int:
    """Lower is better: flash-lite (0) -> flash (1) -> pro (2) -> other (3)."""
    lower = short_name.lower()
    if "flash-lite" in lower:
        return 0
    if "flash" in lower:
        return 1
    return 3


def _stability_rank(short_name: str) -> int:
    """Lower is better: stable (0) -> preview (1) -> exp (2)."""
    lower = short_name.lower()
    if "exp" in lower:
        return 2
    if "preview" in lower:
        return 1
    return 0


def model_sort_key(short_name: str) -> tuple:
    """
    Sort key for ranked candidates (ascending sort, so negate version).
    Order: flash-lite -> flash -> pro/other, then highest version, stable, shorter name.
    """
    version = _parse_version(short_name)
    padded_version = version + (0,) * (3 - len(version))
    neg_version = tuple(-v for v in padded_version)
    return (
        _tier_rank(short_name),
        neg_version,
        _stability_rank(short_name),
        len(short_name),
        short_name,
    )


def list_ranked_candidates(client: genai.Client) -> list[str]:
    """Return candidate model names sorted by suitability (best first)."""
    candidates = []
    for model in client.models.list():
        actions = model.supported_actions or []
        if "generateContent" not in actions:
            continue
        short_name = _strip_models_prefix(model.name)
        if _is_candidate_model(short_name):
            candidates.append(short_name)

    unique_candidates = list(dict.fromkeys(candidates))
    unique_candidates.sort(key=model_sort_key)
    return unique_candidates


def probe_model(client: genai.Client, model_name: str) -> tuple[bool, Optional[str]]:
    """
    Send a minimal generate_content request to verify the model is actually
    callable for this API key. Returns (ok, error_message).
    """
    try:
        client.models.generate_content(
            model=model_name,
            contents="OK",
            config=types.GenerateContentConfig(max_output_tokens=2),
        )
        return True, None
    except Exception as e:
        return False, str(e)


def discover_working_models(
    api_key: Optional[str] = None,
    max_working: int = 3,
    verbose: bool = False,
) -> list[str]:
    """
    Discover and probe Gemini models, returning up to `max_working` usable models
    in priority order (flash-lite first).
    """
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        raise ValueError("GEMINI_API_KEY environment variable is not set.")

    client = genai.Client(api_key=key)
    candidates = list_ranked_candidates(client)
    if verbose:
        print(f"Ranked candidates ({len(candidates)}): {candidates}")

    working: list[str] = []
    for model_name in candidates:
        ok, err = probe_model(client, model_name)
        if ok:
            if verbose:
                print(f"  [OK]   {model_name}")
            working.append(model_name)
            if len(working) >= max_working:
                break
        else:
            if verbose:
                print(f"  [FAIL] {model_name}: {err}")

    return working


if __name__ == "__main__":
    found = discover_working_models(max_working=5, verbose=True)
    print(f"\nSelected models (in priority order): {found}")
