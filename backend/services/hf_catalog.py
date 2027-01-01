"""Live Hugging Face GGUF model discovery and quantization parser for Kernel AI."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

HF_API_BASE = "https://huggingface.co/api/models"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
USER_AGENT = "KernelAI/2.0 (GGUF-Catalog)"

# Standard GGUF quantization names ordered from most compact to highest quality.
QUANT_DESCRIPTIONS: dict[str, tuple[str, int, bool]] = {
    "IQ2_XXS": ("Экстремально лёгкая · сильная потеря качества", 10, False),
    "IQ2_XS": ("Очень лёгкая · заметная потеря качества", 15, False),
    "Q2_K": ("Очень компактная · заметная потеря качества", 20, False),
    "Q2_K_L": ("Компактная · ниже среднего качества", 22, False),
    "IQ3_XXS": ("Лёгкая · для очень слабого ПК", 25, False),
    "IQ3_XS": ("Лёгкая · компромисс для малого объёма памяти", 28, False),
    "Q3_K_S": ("Лёгкая · для слабого ПК", 30, False),
    "Q3_K_M": ("Компактная · хороший вариант для слабого ПК", 35, False),
    "Q3_K_L": ("Компактная · чуть выше качество", 38, False),
    "IQ4_XS": ("Экономная · почти как Q4, но меньше весит", 42, False),
    "IQ4_NL": ("Экономная · хорошее качество при малом весе", 44, False),
    "Q4_0": ("Базовая 4-битная · быстрая", 45, False),
    "Q4_K_S": ("Быстрая · экономит память", 48, False),
    "Q4_K_M": ("Оптимальный баланс качества, скорости и памяти", 50, True),
    "Q5_K_S": ("Выше среднего качества · чуть тяжелее", 60, False),
    "Q5_K_M": ("Высокое качество · рекомендуется при запасе памяти", 65, False),
    "Q6_K": ("Очень высокое качество · нужно больше памяти", 75, False),
    "Q8_0": ("Почти без потерь · требует много памяти", 85, False),
    "F16": ("Исходное качество · очень большой размер", 95, False),
    "BF16": ("Исходное качество · очень большой размер", 96, False),
}

QUANT_PATTERN = re.compile(
    r"(?:^|[._-])((?:IQ\d(?:_[A-Z]+)?)|(?:Q\d(?:_[A-Z0-9]+)*)|(?:B?F16))(?:\.gguf)?$",
    re.IGNORECASE,
)

REPO_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")

UNCENSORED_KEYWORDS = (
    "abliterated",
    "uncensored",
    "obliterated",
    "heretic",
    "dealigned",
    "unfiltered",
    "nsfw",
)
CODE_KEYWORDS = ("code", "coder", "codellama", "starcoder", "devstral", "codestral", "qwen2.5-coder")
VISION_KEYWORDS = ("vision", "multimodal", "image-text-to-text", "vlm", "llava", "gemma-3", "qwen2-vl", "qwen2.5-vl", "qwen3-vl", "pixtral", "moondream")
THINKING_KEYWORDS = ("thinking", "reasoning", "deepseek-r1", "qwq", "-r1", "r1-")

CATEGORY_QUERIES: dict[str, tuple[str, str]] = {
    "popular": ("", "downloads"),
    "uncensored": ("abliterated", "downloads"),
    "code": ("coder", "downloads"),
    "vision": ("vl", "downloads"),
    "thinking": ("thinking", "downloads"),
    "newest": ("", "lastModified"),
}


def format_size_gb(size_bytes: int | None) -> str:
    if not size_bytes or size_bytes <= 0:
        return "—"
    gb = size_bytes / (1024 ** 3)
    if gb < 1:
        mb = size_bytes / (1024 ** 2)
        return f"{mb:.0f} МБ"
    return f"{gb:.1f} ГБ".replace(".", ",")


def estimate_memory_text(size_bytes: int | None) -> str:
    if not size_bytes or size_bytes <= 0:
        return "Зависит от выбранной квантизации"
    gb = size_bytes / (1024 ** 3)
    needed = max(2, int(round(gb * 1.25 + 1)))
    return f"Нужно ~{needed}+ ГБ видеопамяти или ОЗУ"


def extract_quant_from_filename(filename: str) -> str | None:
    name = str(filename or "").strip()
    lower = name.lower()
    if not lower.endswith(".gguf"):
        return None
    if "mmproj" in lower or "imatrix" in lower:
        return None
    # Handle sharded files like model-Q4_K_M-00001-of-00002.gguf -> skip non-first shards
    shard_match = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", name, re.IGNORECASE)
    if shard_match:
        if shard_match.group(1) != "00001":
            return None
        name = name[: shard_match.start()] + ".gguf"
    stem = name[:-5]
    match = QUANT_PATTERN.search(stem)
    if not match:
        return None
    return match.group(1).upper()


def parse_quants_from_siblings(repo_id: str, siblings: list[dict] | None) -> list[dict]:
    if not isinstance(siblings, list):
        return []
    grouped: dict[str, int] = {}
    for entry in siblings:
        if not isinstance(entry, dict):
            continue
        rfilename = str(entry.get("rfilename") or "")
        quant = extract_quant_from_filename(rfilename)
        if not quant:
            continue
        size = entry.get("size")
        if not isinstance(size, (int, float)) or size <= 0:
            lfs = entry.get("lfs")
            if isinstance(lfs, dict) and isinstance(lfs.get("size"), (int, float)):
                size = lfs["size"]
            else:
                size = 0
        # Keep the largest size if duplicate quant tag appears (e.g. main file)
        prev = grouped.get(quant, 0)
        if size >= prev:
            grouped[quant] = int(size)

    # For sharded files we may only see shard 1 size if siblings didn't total all shards.
    quants: list[dict] = []
    for quant, size in grouped.items():
        desc, rank, recommended = QUANT_DESCRIPTIONS.get(
            quant, ("Стандартная квантизация GGUF", 55, False)
        )
        pull_id = f"hf.co/{repo_id}:{quant}"
        quants.append(
            {
                "quant": quant,
                "pull_id": pull_id,
                "size_bytes": size,
                "size": format_size_gb(size) if size > 0 else "—",
                "memory": estimate_memory_text(size) if size > 0 else "",
                "description": desc,
                "recommended": recommended,
                "tier": "recommended" if recommended else None,
                "_rank": rank,
            }
        )

    quants.sort(key=lambda q: (q["_rank"], q["quant"]))
    if quants and not any(q["recommended"] for q in quants):
        # Fallback: mark middle option as recommended if Q4_K_M is missing.
        mid = min(len(quants) - 1, max(0, len(quants) // 2))
        quants[mid]["recommended"] = True
        quants[mid]["tier"] = "recommended"

    # Also highlight one compact (smaller/weaker, fits weak PC) and one high-quality option.
    rec_idx = next((i for i, q in enumerate(quants) if q["recommended"]), -1)
    if rec_idx > 0:
        compact_candidates = [i for i in range(rec_idx) if quants[i]["_rank"] >= 28]
        compact_idx = compact_candidates[-1] if compact_candidates else rec_idx - 1
        quants[compact_idx]["tier"] = "compact"
    if rec_idx >= 0 and rec_idx < len(quants) - 1:
        quality_candidates = [i for i in range(rec_idx + 1, len(quants)) if quants[i]["_rank"] <= 85]
        quality_idx = quality_candidates[-1] if quality_candidates else len(quants) - 1
        quants[quality_idx]["tier"] = "quality"

    for q in quants:
        q.pop("_rank", None)
    return quants


def _detect_flags(repo_id: str, tags: list[str], siblings: list[dict]) -> dict[str, bool]:
    text = " ".join([repo_id, *(str(t) for t in tags)]).lower()
    filenames = " ".join(str(s.get("rfilename") or "") for s in siblings if isinstance(s, dict)).lower()
    has_mmproj = "mmproj" in filenames
    return {
        "uncensored": any(k in text for k in UNCENSORED_KEYWORDS),
        "code": any(k in text for k in CODE_KEYWORDS),
        "vision": has_mmproj or any(k in text for k in VISION_KEYWORDS),
        "thinking": any(k in text for k in THINKING_KEYWORDS),
    }


def _friendly_name(repo_id: str) -> str:
    _, _, name = repo_id.partition("/")
    cleaned = re.sub(r"[-_]GGUF$", "", name or repo_id, flags=re.IGNORECASE)
    return cleaned.replace("_", " ").strip() or repo_id


def _hf_get_json(url: str, timeout: float = 15.0):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Ответ Hugging Face превышает допустимый размер.")
    return json.loads(raw.decode("utf-8"))


def normalize_hf_model(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    repo_id = str(raw.get("id") or raw.get("modelId") or "").strip()
    if not REPO_ID_PATTERN.match(repo_id):
        return None
    tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
    siblings = raw.get("siblings") if isinstance(raw.get("siblings"), list) else []
    flags = _detect_flags(repo_id, tags, siblings)
    author, _, _ = repo_id.partition("/")
    quants = parse_quants_from_siblings(repo_id, siblings)
    return {
        "repo_id": repo_id,
        "name": _friendly_name(repo_id),
        "author": author,
        "downloads": int(raw.get("downloads") or 0),
        "likes": int(raw.get("likes") or 0),
        "last_modified": str(raw.get("lastModified") or ""),
        "uncensored": flags["uncensored"],
        "code": flags["code"],
        "vision": flags["vision"],
        "thinking": flags["thinking"],
        "quants": quants,
    }


def search_hf_models(
    query: str = "",
    category: str = "popular",
    include_uncensored: bool = True,
    limit: int = 24,
) -> list[dict]:
    q = str(query or "").strip()[:120]
    cat = str(category or "popular").strip().lower()
    cat_query, sort_field = CATEGORY_QUERIES.get(cat, ("", "downloads"))
    if cat == "uncensored" and not include_uncensored:
        return []

    search_terms = " ".join(part for part in (q, cat_query) if part).strip()
    safe_limit = max(6, min(40, int(limit or 24)))
    fetch_limit = min(60, safe_limit * 2) if not include_uncensored else safe_limit

    params: list[tuple[str, str]] = [
        ("filter", "gguf"),
        ("sort", sort_field),
        ("direction", "-1"),
        ("limit", str(fetch_limit)),
    ]
    if search_terms:
        params.append(("search", search_terms))

    url = f"{HF_API_BASE}?{urllib.parse.urlencode(params)}"
    payload = _hf_get_json(url)
    if not isinstance(payload, list):
        return []

    results: list[dict] = []
    for raw in payload:
        model = normalize_hf_model(raw)
        if not model:
            continue
        if not include_uncensored and model["uncensored"]:
            continue
        results.append(model)
        if len(results) >= safe_limit:
            break
    return results


def sibling_size(sibling: dict) -> int:
    lfs = sibling.get("lfs") if isinstance(sibling.get("lfs"), dict) else {}
    size = lfs.get("size") or sibling.get("size") or 0
    return int(size) if isinstance(size, (int, float)) and size > 0 else 0


def sibling_sha256(sibling: dict) -> str:
    lfs = sibling.get("lfs") if isinstance(sibling.get("lfs"), dict) else {}
    sha = str(lfs.get("oid") or lfs.get("sha256") or "").strip().lower()
    return sha if re.fullmatch(r"[0-9a-f]{64}", sha) else ""


def parse_hf_pull_id(model_id: str):
    """Parse an Ollama Hugging Face pull id into (repo_id, quant|None)."""
    value = str(model_id or "").strip()
    if not value.lower().startswith("hf.co/"):
        return None
    rest = value[len("hf.co/"):]
    repo, sep, quant = rest.rpartition(":")
    if not sep or not re.fullmatch(r"[A-Za-z0-9._-]+", quant or ""):
        repo, quant = rest, None
    if not REPO_ID_PATTERN.match(repo):
        return None
    return repo, (quant.upper() if quant and quant.lower() != "latest" else None)


def hf_pull_files(repo_id: str, quant: str | None) -> dict:
    """Files to download for a direct (non-Ollama) hf.co pull: GGUF + projector."""
    repo = str(repo_id or "").strip()
    if not REPO_ID_PATTERN.match(repo):
        raise ValueError("Недопустимый идентификатор модели.")
    payload = _hf_get_json(f"{HF_API_BASE}/{urllib.parse.quote(repo, safe='/')}?blobs=true")
    if not isinstance(payload, dict):
        raise ValueError("Не удалось получить список файлов модели.")
    siblings = [s for s in payload.get("siblings") or [] if isinstance(s, dict)]
    mains = []
    projectors = []
    for sibling in siblings:
        name = str(sibling.get("rfilename") or "")
        lower = name.lower()
        if not lower.endswith(".gguf") or "imatrix" in lower:
            continue
        if "mmproj" in lower:
            projectors.append(sibling)
            continue
        mains.append(sibling)

    def projector_rank(sibling):
        # "-bf16" contains "f16", so the BF16 suffix must be checked first.
        lower = str(sibling.get("rfilename") or "").lower()
        if "-bf16" in lower:
            return 1
        if "-f16" in lower:
            return 0
        return 2

    projector = min(projectors, key=projector_rank) if projectors else None

    def shard_index(sibling):
        match = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", str(sibling.get("rfilename") or ""), re.I)
        return int(match.group(1)) if match else 1

    def base_name(sibling):
        return re.sub(r"-\d{5}-of-\d{5}\.gguf$", ".gguf", str(sibling.get("rfilename") or ""), flags=re.I)

    if quant:
        chosen = [s for s in mains if extract_quant_from_filename(base_name(s)) == quant]
    else:
        chosen = [s for s in mains if extract_quant_from_filename(base_name(s)) == "Q4_K_M"]
        if not chosen:
            chosen = mains[:1]
    if not chosen:
        raise ValueError(f"Файл GGUF для квантизации {quant} не найден в репозитории {repo}.")
    first = base_name(chosen[0])
    shards = sorted((s for s in mains if base_name(s) == first), key=shard_index)
    return {"main": shards or chosen[:1], "projector": projector}


def get_hf_model_quants(repo_id: str) -> dict:
    repo = str(repo_id or "").strip()
    if not REPO_ID_PATTERN.match(repo):
        raise ValueError("Недопустимый идентификатор модели.")
    url = f"{HF_API_BASE}/{urllib.parse.quote(repo, safe='/')}?blobs=true"
    payload = _hf_get_json(url)
    if not isinstance(payload, dict):
        raise ValueError("Не удалось получить список файлов модели.")
    siblings = payload.get("siblings") if isinstance(payload.get("siblings"), list) else []
    quants = parse_quants_from_siblings(repo, siblings)
    return {
        "repo_id": repo,
        "name": _friendly_name(repo),
        "quants": quants,
    }
