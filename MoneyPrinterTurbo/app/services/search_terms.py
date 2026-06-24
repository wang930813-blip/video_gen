import json
import re
from typing import Iterable

from loguru import logger

from app.services import llm

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_TERM_SPLIT_RE = re.compile(r"[,，;；\n\r]+")


def split_terms(value) -> list[str]:
    if not value:
        return []

    if isinstance(value, str):
        raw_terms = _TERM_SPLIT_RE.split(value)
    elif isinstance(value, Iterable):
        raw_terms = []
        for item in value:
            raw_terms.extend(split_terms(item))
    else:
        raise ValueError("terms must be a string or a list of strings.")

    terms = []
    for term in raw_terms:
        clean_term = str(term).strip()
        if clean_term and clean_term not in terms:
            terms.append(clean_term)
    return terms


def has_cjk(terms: list[str]) -> bool:
    return any(_CJK_RE.search(term) for term in terms)


def _parse_terms_response(response: str) -> list[str]:
    content = (response or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z0-9]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content).strip()

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\[.*]", content, re.DOTALL)
        if not match:
            return []
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []

    if not isinstance(parsed, list):
        return []
    return [str(term).strip() for term in parsed if str(term).strip()]


def optimize_manual_terms(
    *,
    video_subject: str,
    video_script: str,
    video_terms,
    video_negative_terms=None,
    amount: int = 8,
) -> list[str]:
    source_terms = split_terms(video_terms)
    negative_terms = split_terms(video_negative_terms)
    if not source_terms:
        return []

    # English-only terms without exclusion constraints are already usable by
    # stock-video APIs. Avoid spending another LLM request on the common path.
    if not has_cjk(source_terms + negative_terms) and not negative_terms:
        return source_terms

    prompt = f"""
# Role: Stock Video Search Query Optimizer

## Goal
Convert user-provided precise search terms into {amount} English stock-video search queries.

## Rules
1. Return only a JSON array of strings.
2. Use English search terms only.
3. Each query should be concrete and visual, preferably 2-5 words.
4. Preserve exact brands, product names, crop names, locations, and object names when they are important.
5. Do not include scenes related to the negative terms.
6. Prefer literal visual matches over broad category words.

## Video Subject
{video_subject}

## Video Script
{video_script}

## User Precise Terms
{json.dumps(source_terms, ensure_ascii=False)}

## Negative Terms
{json.dumps(negative_terms, ensure_ascii=False)}
""".strip()

    try:
        response = llm._generate_response(prompt)
        if not response or "Error: " in response:
            logger.warning(
                "failed to optimize manual video terms, fallback to source terms: "
                f"{response}"
            )
            return source_terms
        optimized_terms = _parse_terms_response(response)
    except Exception as exc:
        logger.warning(
            f"failed to optimize manual video terms, fallback to source terms: {str(exc)}"
        )
        return source_terms

    if not optimized_terms:
        logger.warning("manual video term optimizer returned no terms, fallback to source terms")
        return source_terms
    return optimized_terms[:amount]
