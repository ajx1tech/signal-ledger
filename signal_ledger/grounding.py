"""Sentence-window co-occurrence grounding and strict URL provenance gate."""

from __future__ import annotations

import re
from typing import Union

from signal_ledger.dedup import canonicalize_url, extract_entity_anchors
from signal_ledger.models import (
    CompanySpotlightItem,
    FundraisingItem,
    IrrelevantItem,
    PublishedSignalItem,
    StartupsHiringItem,
    StoryCluster,
    TalentMoveItem,
)

ROLE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ceo": ("ceo", "chief executive officer"),
    "cto": ("cto", "chief technology officer"),
    "cfo": ("cfo", "chief financial officer"),
    "coo": ("coo", "chief operating officer"),
    "cpo": ("cpo", "chief product officer"),
    "vp": ("vp", "vice president"),
}

FUND_CONTEXT_RE = re.compile(
    r"\b(?:venture\s+fund|flagship\s+(?:[a-z-]+\s+)?fund|separate\s+\$?\d|fund\s+(?:of|worth|dedicated)|aum|lp\s+commitments)\b",
    re.IGNORECASE,
)


def normalize_amount_expr(expr: str) -> str:
    """Normalize currency expressions: '$18 million' <-> '18m', '$1.2 billion' <-> '1.2b', '$500k' <-> '500k'."""
    text = (expr or "").strip().lower()
    if not text:
        return ""

    def _fmt(num_str: str, unit: str) -> str:
        val = float(num_str)
        clean_num = str(int(val)) if val.is_integer() else f"{val:g}"
        return f"{clean_num}{unit}"

    m = re.search(r"\$?\s*(\d+(?:\.\d+)?)\s*(?:billion|bn|b)\b", text)
    if m:
        return _fmt(m.group(1), "b")
    m = re.search(r"\$?\s*(\d+(?:\.\d+)?)\s*(?:million|mn|m)\b", text)
    if m:
        return _fmt(m.group(1), "m")
    m = re.search(r"\$?\s*(\d+(?:\.\d+)?)\s*(?:thousand|k)\b", text)
    if m:
        return _fmt(m.group(1), "k")
    m = re.search(r"\$\s*(\d+(?:,\d{3})+)", text)
    if m:
        digits = int(m.group(1).replace(",", ""))
        if digits >= 1_000_000_000:
            return _fmt(str(digits / 1_000_000_000), "b")
        if digits >= 1_000_000:
            return _fmt(str(digits / 1_000_000), "m")
        if digits >= 1_000:
            return _fmt(str(digits / 1_000), "k")
        return f"${digits}"
    return text


def normalize_text_currencies(text: str) -> str:
    """Normalize all currency expressions inside a text block for window matching."""
    out = text.lower()
    out = re.sub(
        r"\$\s*(\d+(?:\.\d+)?)\s*(?:billion|bn|b)\b",
        lambda m: normalize_amount_expr(m.group(0)),
        out,
    )
    out = re.sub(
        r"\$\s*(\d+(?:\.\d+)?)\s*(?:million|mn|m)\b",
        lambda m: normalize_amount_expr(m.group(0)),
        out,
    )
    out = re.sub(
        r"\$\s*(\d+(?:\.\d+)?)\s*(?:thousand|k)\b",
        lambda m: normalize_amount_expr(m.group(0)),
        out,
    )
    return out


def split_sentences(text: str) -> list[str]:
    """Split text into clean sentences while preserving decimal numbers and abbreviations."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []
    # Split on sentence-ending punctuation followed by whitespace + uppercase/quote/digit
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", cleaned)
    return [p.strip() for p in parts if p.strip()]


def build_sentence_windows(text: str) -> list[str]:
    """Build overlapping +-1 sentence windows over source text."""
    sentences = split_sentences(text)
    if not sentences:
        return []
    windows: list[str] = []
    for idx in range(len(sentences)):
        start = max(0, idx - 1)
        end = min(len(sentences), idx + 2)
        windows.append(" ".join(sentences[start:end]))
    return windows


def _contains_entity(text: str, entity: str) -> bool:
    if not entity:
        return False
    low = text.lower()
    ent_low = entity.strip().lower()
    if ent_low in low:
        return True
    # Check meaningful multi-word prefix if entity has suffix like "Inc." or "Corp."
    tokens = [t for t in re.findall(r"[a-z0-9]+", ent_low) if t not in {"inc", "corp", "llc", "ltd"}]
    if tokens and " ".join(tokens) in low:
        return True
    return False


def _role_variants(role: str) -> list[str]:
    low = role.strip().lower()
    if not low:
        return []
    variants = [low]
    # Strip trailing "at <company>" if present for flexible role title matching
    base = re.sub(r"\s+at\s+.+$", "", low).strip()
    if base and base not in variants:
        variants.append(base)
    for abbr, forms in ROLE_SYNONYMS.items():
        for f in forms:
            if re.search(rf"\b{re.escape(f)}\b", low):
                for alt in forms:
                    variants.append(re.sub(rf"\b{re.escape(f)}\b", alt, low))
                    if base:
                        variants.append(re.sub(rf"\b{re.escape(f)}\b", alt, base))
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for v in variants:
        if v not in seen:
            seen.add(v)
            unique.append(v)
    return unique


def _contains_role(text: str, role: str) -> bool:
    low = text.lower()
    for variant in _role_variants(role):
        if variant in low:
            return True
    return False


def _sentence_has_other_person(sentence: str, target_person: str) -> bool:
    """Detect if a sentence mentions a different person (likely role owner) without target_person."""
    if _contains_entity(sentence, target_person):
        return False
    anchors = extract_entity_anchors(sentence)
    target_low = target_person.lower()
    # Two-word capitalized names that aren't the target person
    for a in anchors:
        if " " in a and a.lower() != target_low:
            return True
    return False


def _enforce_url_provenance(
    item: PublishedSignalItem,
    cluster: StoryCluster,
    notes: list[str],
) -> bool:
    """Enforce strict URL Provenance Gate against cluster.source_urls.

    Returns True if an invalid/ungrounded URL was detected and repaired.
    """
    allowed_canonical: list[str] = []
    seen_allowed: set[str] = set()
    for u in cluster.source_urls:
        cu = canonicalize_url(u)
        if cu and cu not in seen_allowed:
            seen_allowed.add(cu)
            allowed_canonical.append(cu)

    repaired_flag = False
    valid_urls: list[str] = []
    bad_urls: list[str] = []

    for u in item.source_urls:
        cu = canonicalize_url(u)
        if cu in seen_allowed:
            if cu not in valid_urls:
                valid_urls.append(cu)
        else:
            bad_urls.append(u)

    if bad_urls:
        repaired_flag = True
        notes.append(
            f"URL provenance gate flagged and removed ungrounded URL(s): {', '.join(bad_urls)}; "
            "repaired from cluster.source_urls."
        )

    # Ensure all valid cluster provenance URLs are preserved
    if not valid_urls:
        valid_urls = list(allowed_canonical)
    elif repaired_flag:
        for cu in allowed_canonical:
            if cu not in valid_urls:
                valid_urls.append(cu)

    item.source_urls = valid_urls
    return repaired_flag


def ground_item(
    item: Union[PublishedSignalItem, IrrelevantItem],
    cluster: StoryCluster,
) -> Union[PublishedSignalItem, IrrelevantItem]:
    """Verify entity/claim co-occurrence in +-1 sentence windows and enforce URL provenance."""
    if isinstance(item, IrrelevantItem):
        return item

    source_text = f"{cluster.canonical_title}. {cluster.combined_text}".strip()
    sentences = split_sentences(source_text)
    windows = build_sentence_windows(source_text)

    notes: list[str] = list(item.grounding_notes)
    needs_review = bool(item.needs_review)
    confidence = float(item.confidence)

    # 1. Strict URL Provenance Gate
    if _enforce_url_provenance(item, cluster, notes):
        needs_review = True
        confidence = min(confidence, 0.55)

    # Populate cluster metadata
    item.cluster_id = cluster.cluster_id
    item.outlets = list(cluster.outlets)
    item.published_at = cluster.published_at

    # 2. Section-specific sentence-window co-occurrence verification
    if isinstance(item, FundraisingItem):
        norm_amount = normalize_amount_expr(item.amount)
        company_present = _contains_entity(source_text, item.company)
        if not company_present:
            needs_review = True
            confidence = min(confidence, 0.50)
            notes.append(f"Company '{item.company}' not found in cluster source text.")

        if norm_amount and norm_amount not in {"undisclosed", "unknown", ""}:
            co_occur_windows = [
                w
                for w in windows
                if _contains_entity(w, item.company)
                and re.search(rf"\b{re.escape(norm_amount)}\b", normalize_text_currencies(w))
            ]
            # Check if the sentence containing the amount actually describes an investor's fund
            amt_sentences = [
                s
                for s in sentences
                if re.search(rf"\b{re.escape(norm_amount)}\b", normalize_text_currencies(s))
            ]
            investor_fund_trap = bool(
                amt_sentences
                and all(
                    (not _contains_entity(s, item.company)) and bool(FUND_CONTEXT_RE.search(s))
                    for s in amt_sentences
                )
            )
            # Also check if amount appears in a sentence belonging to a different entity without company
            other_entity_trap = bool(
                amt_sentences
                and all(
                    (not _contains_entity(s, item.company))
                    and any(
                        _contains_entity(s, inv)
                        for inv in item.investors
                        if inv
                    )
                    for s in amt_sentences
                )
            )

            if not co_occur_windows or investor_fund_trap or other_entity_trap:
                needs_review = True
                confidence = min(confidence, 0.50)
                notes.append(
                    f"Amount '{item.amount}' ({norm_amount}) could not be verified as '{item.company}'s raise "
                    "within a +-1 sentence window (possible investor fund or cross-entity misattribution)."
                )
            else:
                notes.append(
                    f"Verified '{item.company}' and '{item.amount}' ({norm_amount}) co-occur in +-1 sentence window."
                )

        # Verify investors if provided
        missing_investors = [
            inv for inv in item.investors if inv and not _contains_entity(source_text, inv)
        ]
        if missing_investors:
            confidence = min(confidence, 0.65)
            notes.append(f"Unverified investor mention(s): {', '.join(missing_investors)}.")
            if len(missing_investors) == len(item.investors):
                needs_review = True
                confidence = min(confidence, 0.55)

    elif isinstance(item, TalentMoveItem):
        person_present = _contains_entity(source_text, item.person)
        if not person_present:
            needs_review = True
            confidence = min(confidence, 0.45)
            notes.append(f"Person '{item.person}' not found in cluster source text.")

        role_windows = [
            w
            for w in windows
            if _contains_entity(w, item.person) and _contains_role(w, item.new_role)
        ]
        role_sentences = [s for s in sentences if _contains_role(s, item.new_role)]
        misattributed_role = bool(
            role_sentences
            and all(_sentence_has_other_person(s, item.person) for s in role_sentences)
        )

        if not role_windows or misattributed_role:
            needs_review = True
            confidence = min(confidence, 0.50)
            notes.append(
                f"Role '{item.new_role}' does not cleanly co-occur with '{item.person}' in +-1 sentence window "
                "(possible role misattribution)."
            )
        else:
            notes.append(
                f"Verified '{item.person}' and '{item.new_role}' co-occur in +-1 sentence window."
            )

        if item.previous_role and item.previous_role.lower() not in {"unknown", "undisclosed", "n/a"}:
            prev_windows = [
                w
                for w in windows
                if _contains_entity(w, item.person) and _contains_role(w, item.previous_role)
            ]
            if not prev_windows:
                needs_review = True
                confidence = min(confidence, 0.55)
                notes.append(
                    f"Previous role '{item.previous_role}' not verified in +-1 sentence window for '{item.person}'."
                )

    elif isinstance(item, StartupsHiringItem):
        if not _contains_entity(source_text, item.company):
            needs_review = True
            confidence = min(confidence, 0.50)
            notes.append(f"Company '{item.company}' not found in cluster source text.")

        role_hits = [
            r
            for r in item.notable_roles
            if any(_contains_entity(w, item.company) and r.lower() in w.lower() for w in windows)
        ]
        if item.notable_roles and not role_hits:
            needs_review = True
            confidence = min(confidence, 0.55)
            notes.append(
                f"Notable roles {item.notable_roles} did not co-occur with '{item.company}' in +-1 sentence window."
            )
        elif role_hits:
            notes.append(f"Verified {len(role_hits)} role(s) co-occurring with '{item.company}'.")

        apply_canon = canonicalize_url(item.apply_or_source_url)
        allowed_set = {canonicalize_url(u) for u in cluster.source_urls}
        in_body = item.apply_or_source_url and (item.apply_or_source_url in source_text)
        if apply_canon not in allowed_set and not in_body:
            notes.append(
                f"Repaired ungrounded apply_or_source_url '{item.apply_or_source_url}' to cluster primary_url."
            )
            item.apply_or_source_url = cluster.primary_url
            needs_review = True
            confidence = min(confidence, 0.55)

    elif isinstance(item, CompanySpotlightItem):
        if not _contains_entity(source_text, item.company):
            needs_review = True
            confidence = min(confidence, 0.50)
            notes.append(f"Company '{item.company}' not found in cluster source text.")
        else:
            notes.append(f"Verified spotlight entity '{item.company}' in cluster source text.")

    # Multi-source corroboration confidence boost when cleanly verified
    if not needs_review and len(item.source_urls) > 1:
        confidence = min(0.98, round(confidence + 0.05, 3))

    item.needs_review = needs_review
    item.confidence = round(confidence, 3)
    item.grounding_notes = notes
    return item
