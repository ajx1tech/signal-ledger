"""Resilient multi-provider structured extraction with Gemini, Groq, and deterministic offline fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
from dataclasses import dataclass
from typing import Any, Optional, Union

import httpx
from pydantic import TypeAdapter, ValidationError

from signal_ledger.config import (
    GEMINI_FALLBACK_MODEL,
    GEMINI_PRIMARY_MODEL,
    GROQ_FALLBACK_MODEL,
    GROQ_PRIMARY_MODEL,
)
from signal_ledger.dedup import extract_entity_anchors
from signal_ledger.models import (
    CompanySpotlightItem,
    ExtractedSignalItem,
    FundraisingItem,
    IrrelevantItem,
    StartupsHiringItem,
    StoryCluster,
    TalentMoveItem,
)

logger = logging.getLogger(__name__)

EXTRACTED_ADAPTER = TypeAdapter(ExtractedSignalItem)

SYSTEM_PROMPT = """You are SignalLedger's precision startup intelligence extractor.
Classify the provided news cluster into EXACTLY ONE section:
- "Fundraising" (fields: section, company, round, amount, investors, summary, source_urls)
- "Talent / Leadership Moves" (fields: section, person, previous_role, new_role, summary, source_urls)
- "Startups Hiring" (fields: section, company, stage, notable_roles, apply_or_source_url, source_urls)
- "Company Spotlight" (fields: section, company, what_they_do, why_it_matters, source_urls)
- "Irrelevant" (fields: section, reason, source_urls) — for consumer gadget reviews, lifestyle pieces, or non-startup noise.

Strict rules:
1. Return ONLY a single valid JSON object matching the chosen section schema.
2. Never invent URLs: source_urls MUST only contain URLs from the cluster's source_urls.
3. For Fundraising, extract the startup's round amount, NEVER an investor's fund size.
4. For Talent / Leadership Moves, attribute roles only to the target person.
"""

# Pricing estimates per 1M tokens (USD) for telemetry
PROVIDER_PRICING = {
    "gemini": (0.10, 0.40),
    "groq": (0.15, 0.60),
    "offline": (0.0, 0.0),
}


@dataclass
class ExtractionOutcome:
    """Extraction result plus token/provider telemetry."""

    item: Union[
        FundraisingItem,
        TalentMoveItem,
        StartupsHiringItem,
        CompanySpotlightItem,
        IrrelevantItem,
    ]
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _estimate_cost(provider: str, in_tok: int, out_tok: int) -> float:
    in_rate, out_rate = PROVIDER_PRICING.get(provider, (0.0, 0.0))
    return round((in_tok / 1_000_000) * in_rate + (out_tok / 1_000_000) * out_rate, 6)


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_extracted_json(raw_json: str, cluster: StoryCluster) -> ExtractedSignalItem:
    cleaned = _strip_json_fences(raw_json)
    data = json.loads(cleaned)
    if isinstance(data, dict) and not data.get("source_urls"):
        data["source_urls"] = list(cluster.source_urls)
    return EXTRACTED_ADAPTER.validate_python(data)


def _build_user_prompt(cluster: StoryCluster) -> str:
    payload = {
        "cluster_id": cluster.cluster_id,
        "title": cluster.canonical_title,
        "outlets": cluster.outlets,
        "source_urls": cluster.source_urls,
        "published_at": cluster.published_at.isoformat(),
        "body": cluster.combined_text[:4500],
    }
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Deterministic Offline Extractor (Zero API Keys Required)
# ---------------------------------------------------------------------------

IRRELEVANT_PATTERNS = re.compile(
    r"\b(?:mechanical keyboards?|coffee mugs?|desk gadget|affiliate links?|smart mug|trackballs?|consumer hardware editors)\b",
    re.IGNORECASE,
)

HIRING_PATTERNS = re.compile(
    r"\b(?:is hiring|actively hiring|open roles?|careers|jobs)\b",
    re.IGNORECASE,
)

TALENT_PATTERNS = re.compile(
    r"\b(?:joins\s+.+?\s+as|appointed\s+.+?\s+as|named\s+.+?\s+as|former\s+.+?\s+joins|previously served as)\b",
    re.IGNORECASE,
)

FUNDRAISING_PATTERNS = re.compile(
    r"\b(?:raises?|raised|closes?|closed|lands?|secures?|secured|nabs?|nabbed|bags?|bagged|snags?|snagged|series\s+[a-e]|seed\s+round|pre-seed|financing\s+round)\b",
    re.IGNORECASE,
)


def _first_entity_in_title(cluster: StoryCluster) -> str:
    anchors = extract_entity_anchors(cluster.canonical_title)
    if anchors:
        return anchors[0]
    if cluster.entity_anchors:
        return cluster.entity_anchors[0]
    words = [w for w in cluster.canonical_title.split() if w[0:1].isupper()]
    return words[0] if words else "Unknown Startup"


def _split_sentences_simple(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def extract_offline(
    cluster: StoryCluster,
    *,
    provider_name: str = "offline",
) -> ExtractionOutcome:
    """Deterministic rule-based structured extractor for --offline mode and live fallback."""
    full_text = f"{cluster.canonical_title}. {cluster.combined_text}".strip()
    sentences = _split_sentences_simple(full_text)

    # 1. Irrelevant filter
    if IRRELEVANT_PATTERNS.search(full_text) and not FUNDRAISING_PATTERNS.search(cluster.canonical_title):
        item = IrrelevantItem(
            section="Irrelevant",
            reason="Consumer hardware/lifestyle review outside startup intelligence scope.",
            source_urls=list(cluster.source_urls),
            cluster_id=cluster.cluster_id,
        )
        return ExtractionOutcome(item=item, provider=provider_name, model="deterministic-v1")

    # 2. Talent / Leadership Moves
    if TALENT_PATTERNS.search(full_text):
        # Extract person & new_role from title or first appointment sentence
        person = "Unknown Executive"
        new_role = "Executive"
        previous_role = "Former Executive"

        m_title = re.search(
            r"(?:Former\s+(?P<prev_org>.+?)\s+(?:VP|Director|Head|Lead|CTO|CEO|CFO|COO)\s+)?"
            r"(?P<person>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+joins\s+(?P<company>[A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*)?)\s+as\s+(?P<role>.+)$",
            cluster.canonical_title,
        )
        if m_title:
            person = m_title.group("person").strip()
            company = m_title.group("company").strip()
            new_role = f"{m_title.group('role').strip()} at {company}"
        else:
            m_app = re.search(
                r"(?P<company>[A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*)?)\s+has\s+appointed\s+"
                r"(?P<person>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+as\s+(?P<role>[^.,]+)",
                full_text,
            )
            if m_app:
                person = m_app.group("person").strip()
                new_role = f"{m_app.group('role').strip()} at {m_app.group('company').strip()}"
            else:
                m_named = re.search(
                    r"(?P<person>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+(?:named|appointed)\s+"
                    r"(?P<role>[^.,]+?)\s+(?:at|of)\s+(?P<company>[A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*)?)",
                    full_text,
                )
                if m_named:
                    person = m_named.group("person").strip()
                    new_role = f"{m_named.group('role').strip()} at {m_named.group('company').strip()}"

        m_prev = re.search(
            r"previously\s+served\s+as\s+(?P<prev>[^.,]+(?:\s+at\s+[A-Z][A-Za-z0-9]+)?)",
            full_text,
            re.IGNORECASE,
        )
        if m_prev:
            previous_role = m_prev.group("prev").strip()

        summary = " ".join(sentences[1:3]) if len(sentences) > 1 else cluster.canonical_title
        item = TalentMoveItem(
            person=person,
            previous_role=previous_role,
            new_role=new_role,
            summary=summary,
            source_urls=list(cluster.source_urls),
            confidence=0.88,
        )
        return ExtractionOutcome(item=item, provider=provider_name, model="deterministic-v1")

    # 3. Startups Hiring
    if HIRING_PATTERNS.search(full_text):
        company = _first_entity_in_title(cluster)
        m_stage = re.search(r"\b(Pre-Seed|Seed|Series\s+[A-E]|Growth)\b", full_text, re.IGNORECASE)
        stage = m_stage.group(1) if m_stage else "Early Stage"

        roles: list[str] = []
        m_roles = re.search(
            r"(?:is\s+hiring|actively\s+hiring)\s+(?:a\s+|an\s+)?(?P<roles>[^.]+?)(?:\s+in\s+[A-Z]|\s*$|\.)",
            full_text,
            re.IGNORECASE,
        )
        if m_roles:
            raw_roles = m_roles.group("roles")
            parts = re.split(r",\s*and\s*|,\s*|\s+and\s+", raw_roles)
            for p in parts:
                clean_role = re.sub(r"^(?:a|an)\s+", "", p.strip(), flags=re.IGNORECASE).strip()
                if clean_role and len(clean_role) > 2 and clean_role not in roles:
                    roles.append(clean_role)

        m_apply = re.search(r"(?:Apply(?:\s+directly)?\s+at)\s+(https?://\S+)", full_text, re.IGNORECASE)
        apply_url = m_apply.group(1).rstrip(".,;)") if m_apply else cluster.primary_url

        item = StartupsHiringItem(
            company=company,
            stage=stage,
            notable_roles=roles or ["Founding Engineer"],
            apply_or_source_url=apply_url,
            source_urls=list(cluster.source_urls),
            confidence=0.86,
        )
        return ExtractionOutcome(item=item, provider=provider_name, model="deterministic-v1")

    # 4. Fundraising
    if FUNDRAISING_PATTERNS.search(full_text):
        company = _first_entity_in_title(cluster)
        m_round = re.search(r"\b(Pre-Seed|Seed|Series\s+[A-E])\b", full_text, re.IGNORECASE)
        round_name = m_round.group(1) if m_round else "Venture Round"

        # Prefer amount in title or in the same sentence as the company
        amount = "Undisclosed"
        amt_pattern = r"\$\s*\d+(?:\.\d+)?\s*(?:billion|bn|million|mn|thousand|b|m|k)\b"
        for cand_text in [cluster.canonical_title, *sentences]:
            if company.lower() in cand_text.lower():
                m_amt = re.search(amt_pattern, cand_text, re.IGNORECASE)
                if m_amt:
                    amount = m_amt.group(0).strip()
                    break
        if amount == "Undisclosed":
            m_title_amt = re.search(amt_pattern, cluster.canonical_title, re.IGNORECASE)
            if m_title_amt:
                amount = m_title_amt.group(0).strip()

        investors: list[str] = []
        m_inv = re.search(
            r"(?:led\s+by|backed\s+by|from)\s+(?P<inv>[^.]+?)(?:\s+to\s+|\s+with\s+participation\s+from\s+|,?\s+whose|\.)",
            full_text,
            re.IGNORECASE,
        )
        if m_inv:
            inv_segment = m_inv.group("inv")
            # Also check "with participation from X"
            m_part = re.search(
                r"with\s+participation\s+from\s+([^.]+?)(?:\s+and\s+angel|\.)",
                full_text,
                re.IGNORECASE,
            )
            if m_part:
                inv_segment = f"{inv_segment}, {m_part.group(1)}"
            for piece in re.split(r",\s*|\s+and\s+", inv_segment):
                clean_inv = piece.strip()
                if (
                    clean_inv
                    and clean_inv[0:1].isupper()
                    and "angel" not in clean_inv.lower()
                    and clean_inv not in investors
                ):
                    investors.append(clean_inv)

        summary = " ".join(sentences[1:3]) if len(sentences) > 1 else cluster.canonical_title
        item = FundraisingItem(
            company=company,
            round=round_name,
            amount=amount,
            investors=investors,
            summary=summary,
            source_urls=list(cluster.source_urls),
            confidence=0.88,
        )
        return ExtractionOutcome(item=item, provider=provider_name, model="deterministic-v1")

    # 5. Company Spotlight (captures rich general startup/AI/product stories with real URLs)
    company = _first_entity_in_title(cluster)
    body_sentences = _split_sentences_simple(cluster.combined_text)
    what_they_do = body_sentences[0] if body_sentences else cluster.canonical_title
    why_it_matters = body_sentences[1] if len(body_sentences) > 1 else what_they_do

    item = CompanySpotlightItem(
        company=company,
        what_they_do=what_they_do,
        why_it_matters=why_it_matters,
        source_urls=list(cluster.source_urls),
        confidence=0.84,
    )
    return ExtractionOutcome(item=item, provider=provider_name, model="deterministic-v1")


# ---------------------------------------------------------------------------
# Live Multi-Provider LLM Extractor (Gemini Tier 1 -> Groq Tier 2 -> Offline)
# ---------------------------------------------------------------------------


class ResilientExtractor:
    """Multi-provider structured extractor with HTTP 429 exponential backoff + jitter and failover."""

    def __init__(
        self,
        *,
        offline: bool = False,
        gemini_api_key: Optional[str] = None,
        groq_api_key: Optional[str] = None,
        gemini_model: Optional[str] = None,
        groq_model: Optional[str] = None,
        llm_provider: Optional[str] = None,
        max_retries: int = 2,
        base_delay: float = 0.5,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.offline = offline
        self.gemini_api_key = (
            gemini_api_key if gemini_api_key is not None else os.getenv("GEMINI_API_KEY", "")
        ).strip()
        self.groq_api_key = (
            groq_api_key if groq_api_key is not None else os.getenv("GROQ_API_KEY", "")
        ).strip()
        self.gemini_primary = (
            gemini_model or os.getenv("GEMINI_MODEL") or GEMINI_PRIMARY_MODEL
        ).strip()
        self.gemini_fallback = GEMINI_FALLBACK_MODEL
        self.groq_primary = (
            groq_model or os.getenv("GROQ_MODEL") or GROQ_PRIMARY_MODEL
        ).strip()
        self.groq_fallback = GROQ_FALLBACK_MODEL
        self.llm_provider = (llm_provider or os.getenv("LLM_PROVIDER") or "auto").strip().lower()
        self.max_retries = max_retries
        self.base_delay = base_delay
        self._external_client = http_client

    async def _post_with_backoff(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        headers: dict[str, str],
        json_body: dict[str, Any],
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            resp = await client.post(url, headers=headers, json=json_body)
            if resp.status_code in (429, 503):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code} rate-limited/unavailable",
                    request=resp.request,
                    response=resp,
                )
                if attempt < self.max_retries:
                    delay = self.base_delay * (2**attempt) + random.uniform(0.0, self.base_delay * 0.5)
                    await asyncio.sleep(delay)
                    continue
                raise last_exc
            resp.raise_for_status()
            return resp.json()
        assert last_exc is not None
        raise last_exc

    async def _call_gemini(
        self, client: httpx.AsyncClient, model: str, cluster: StoryCluster
    ) -> ExtractionOutcome:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.gemini_api_key}"
        user_prompt = _build_user_prompt(cluster)
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        data = await self._post_with_backoff(
            client,
            url,
            headers={"Content-Type": "application/json"},
            json_body=body,
        )
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        item = _parse_extracted_json(text, cluster)
        usage = data.get("usageMetadata", {})
        in_tok = int(usage.get("promptTokenCount") or _estimate_tokens(SYSTEM_PROMPT + user_prompt))
        out_tok = int(usage.get("candidatesTokenCount") or _estimate_tokens(text))
        return ExtractionOutcome(
            item=item,
            provider="gemini",
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=_estimate_cost("gemini", in_tok, out_tok),
        )

    async def _call_groq(
        self, client: httpx.AsyncClient, model: str, cluster: StoryCluster
    ) -> ExtractionOutcome:
        url = "https://api.groq.com/openai/v1/chat/completions"
        user_prompt = _build_user_prompt(cluster)
        body = {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        data = await self._post_with_backoff(
            client,
            url,
            headers={
                "Authorization": f"Bearer {self.groq_api_key}",
                "Content-Type": "application/json",
            },
            json_body=body,
        )
        text = data["choices"][0]["message"]["content"]
        item = _parse_extracted_json(text, cluster)
        usage = data.get("usage", {})
        in_tok = int(usage.get("prompt_tokens") or _estimate_tokens(SYSTEM_PROMPT + user_prompt))
        out_tok = int(usage.get("completion_tokens") or _estimate_tokens(text))
        return ExtractionOutcome(
            item=item,
            provider="groq",
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=_estimate_cost("groq", in_tok, out_tok),
        )

    async def extract_cluster(self, cluster: StoryCluster) -> ExtractionOutcome:
        """Extract structured signal from a StoryCluster using configured provider chain."""
        if self.offline or self.llm_provider == "offline":
            return extract_offline(cluster, provider_name="offline")

        if not self.gemini_api_key and not self.groq_api_key:
            return extract_offline(cluster, provider_name="deterministic")

        async def _run_with_client(client: httpx.AsyncClient) -> ExtractionOutcome:
            # Tier 1: Gemini
            if self.gemini_api_key and self.llm_provider in ("auto", "gemini"):
                gemini_models = [self.gemini_primary]
                if self.gemini_fallback not in gemini_models:
                    gemini_models.append(self.gemini_fallback)
                for model in gemini_models:
                    try:
                        return await self._call_gemini(client, model, cluster)
                    except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError) as exc:
                        logger.warning("Gemini model %s failed (%s); trying next fallback.", model, exc)

            # Tier 2: Groq
            if self.groq_api_key and self.llm_provider in ("auto", "gemini", "groq"):
                groq_models = [self.groq_primary]
                if self.groq_fallback not in groq_models:
                    groq_models.append(self.groq_fallback)
                for model in groq_models:
                    try:
                        return await self._call_groq(client, model, cluster)
                    except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError) as exc:
                        logger.warning("Groq model %s failed (%s); trying next fallback.", model, exc)

            logger.warning("All live LLM providers exhausted; falling back to deterministic extractor.")
            return extract_offline(cluster, provider_name="deterministic")

        if self._external_client is not None:
            return await _run_with_client(self._external_client)

        async with httpx.AsyncClient(timeout=25.0) as client:
            return await _run_with_client(client)
