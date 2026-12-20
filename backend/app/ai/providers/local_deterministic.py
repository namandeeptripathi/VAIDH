"""Local deterministic, zero-network AI provider for VAIDH Milestone 6.

Privacy & safety:
- Runs 100% in-process in Python: zero downloads, zero API keys, zero egress.
- Never fabricates legal clauses, citations, facts, or `0 days` values.
- Distinguishes source-supported facts, missing terms, unknown values, conflicts,
  and proposed wording.
- Preserves Hindi/Devanagari UTF-8 verbatim and parses Indian lakh/crore currency
  formatting accurately.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from app.ai.context_builder import BuiltAIContext, SourceDocumentContext
from app.ai.guardrails import detect_prompt_injection_warnings
from app.schemas.editor import DocumentBlockSchema

_CURRENCY_RE = re.compile(
    r"(?P<raw>(?:INR|Rs\.?|₹)\s*(?P<amount>[0-9][0-9,]*(?:\.[0-9]+)?))",
    re.IGNORECASE,
)

_DATE_RE = re.compile(
    r"\b(?P<date>\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})\b",
    re.IGNORECASE,
)

_DEADLINE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\s+at\s+\d{1,2}:\d{2}\s*(?:Asia/Kolkata(?:\s*\(UTC\+05:30\))?)?)",
    re.IGNORECASE,
)

_NOTICE_DAYS_RE = re.compile(
    r"(?:at\s+least\s+|give\s+)?(?P<days>\d+)\s+(?:calendar\s+|business\s+)?days(?:\s+of\s+written\s+notice|\s+before\s+[^.]*termination|\s+notice)?",
    re.IGNORECASE,
)

_NOTICE_UNDECIDED_RE = re.compile(
    r"(?:no\s+notice\s+period\s+has\s+been\s+agreed|notice\s+period\s+is\s+(?:still\s+)?undecided|no\s+notice[- ]period\s+clause|सूचना\s+की\s+अवधि\s+अभी\s+तय\s+नहीं\s+हुई\s+है)",
    re.IGNORECASE,
)

_CONFIDENTIALITY_DURATION_RE = re.compile(
    r"protect\s+confidential[^.]*?\bfor\s+(?P<duration>(?:one|two|three|four|five|\d+)\s+(?:years|year|months|month))",
    re.IGNORECASE,
)

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_NUMBERED_CLAUSE_RE = re.compile(r"^\s*(?P<num>\d+)\.\s+(?P<title>[^\n:]+?)\s*$")


@dataclass(frozen=True)
class ProviderOutput:
    provider_id: str
    uncertainty_level: str
    result: dict[str, Any]
    warnings: list[str]


def extract_currency_mentions(text: str) -> list[dict[str, Any]]:
    """Parse INR / Rs. / ₹ amounts supporting both Indian (18,75,000) and international (3,000,000) grouping."""
    mentions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _CURRENCY_RE.finditer(text):
        raw = match.group("raw").strip()
        amount_str = match.group("amount").replace(",", "")
        try:
            numeric: int | float = float(amount_str) if "." in amount_str else int(amount_str)
        except ValueError:
            continue
        is_indian_format = bool(re.search(r",\d{2},\d{3}(?:\.|$)", match.group("amount")))
        key = f"{raw}|{numeric}"
        if key in seen:
            continue
        seen.add(key)
        mentions.append(
            {
                "raw": raw,
                "currency": "INR",
                "amount": numeric,
                "format": "indian_lakh_crore" if is_indian_format else "standard",
            }
        )
    return mentions


def _normalize_topic_key(title: str) -> str:
    cleaned = re.sub(r"^\s*\d+\.\s*", "", title.strip().lower())
    cleaned = re.sub(r"[^a-z0-9\u0900-\u097f]+", "_", cleaned).strip("_")
    return cleaned or "clause"


def _extract_clauses_from_blocks(blocks: list[DocumentBlockSchema]) -> list[dict[str, Any]]:
    """Group heading+body blocks into logical clauses preserving original numbering."""
    clauses: list[dict[str, Any]] = []
    i = 0
    while i < len(blocks):
        blk = blocks[i]
        m = _NUMBERED_CLAUSE_RE.match(blk.text)
        if m:
            num = int(m.group("num"))
            title = m.group("title").strip()
            body_parts: list[str] = []
            j = i + 1
            while j < len(blocks) and not _NUMBERED_CLAUSE_RE.match(blocks[j].text):
                if blocks[j].text.strip():
                    # Stop before trailing footer lines if clearly non-clause boilerplate
                    if blocks[j].text.strip().startswith("This updated copy replaces"):
                        break
                    if blocks[j].text.strip().startswith("Prepared for review by"):
                        break
                    body_parts.append(blocks[j].text.strip())
                j += 1
            clauses.append(
                {
                    "clause_key": _normalize_topic_key(title),
                    "clause_number": num,
                    "title": title,
                    "block_id": blk.block_id,
                    "text": " ".join(body_parts).strip() or blk.text.strip(),
                }
            )
            i = j
            continue
        i += 1
    return clauses


def _collect_text_units(context: BuiltAIContext) -> list[dict[str, Any]]:
    """Return normalized text units across editable blocks and authorized source docs."""
    units: list[dict[str, Any]] = []
    for blk in context.blocks:
        if blk.text.strip():
            units.append(
                {
                    "source_type": "editable_block",
                    "source_id": blk.block_id,
                    "source_label": f"{context.document_title} (rev {context.base_revision_number})",
                    "source_revision": context.base_revision_number,
                    "source_status": "editable_draft",
                    "block_id": blk.block_id,
                    "text": blk.text.strip(),
                    "superseded": False,
                }
            )
    for src in context.source_documents:
        if src.text.strip():
            units.append(
                {
                    "source_type": "source_document",
                    "source_id": src.document_id,
                    "source_label": (
                        f"{src.display_name} ({src.source_id} rev {src.source_revision})"
                        if src.source_id and src.source_revision is not None
                        else src.display_name
                    ),
                    "source_revision": src.source_revision,
                    "source_status": src.status,
                    "block_id": None,
                    "text": src.text.strip(),
                    "superseded": src.superseded,
                }
            )
    return units


def _make_evidence(unit: dict[str, Any], quote: str) -> dict[str, Any]:
    return {
        "source_type": unit["source_type"],
        "source_id": unit["source_id"],
        "source_label": unit["source_label"],
        "source_revision": unit["source_revision"],
        "source_status": unit["source_status"],
        "block_id": unit["block_id"],
        "quote": quote[:400],
        "superseded": bool(unit["superseded"]),
    }


def _rewrite_clarity(text: str, user_instruction: str | None) -> tuple[str, bool, str]:
    """Conservative legal clarity rewrite that never alters numbers, dates, or obligations."""
    updated = text.strip()
    if "shall not exceed" in updated:
        candidate = updated.replace(
            "aggregate liability under this agreement shall not exceed",
            "total liability under this agreement is limited to",
        )
        if candidate != updated:
            # Strip trailing non-substantive filler only if user explicitly asked? No — preserve meaning!
            return (
                candidate,
                True,
                "Improved readability ('aggregate liability ... shall not exceed' → 'total liability ... is limited to') without changing the liability amount or legal cap.",
            )
    # Minimal punctuation/whitespace normalization while keeping exact terms & UTF-8
    normalized = re.sub(r"[ \t]+", " ", updated)
    if normalized != updated:
        return (
            normalized,
            True,
            "Normalized spacing while preserving exact legal meaning, figures, and language.",
        )
    if user_instruction and "clear" in user_instruction.lower():
        return (
            updated.replace(" shall ", " must ") if " shall " in updated else updated,
            True,
            "Applied conservative plain-language phrasing check without altering numeric values, dates, or defined obligations.",
        )
    return (
        updated,
        True,
        "Retained original wording because no meaning-preserving simplification was safe without human direction.",
    )


def _extract_effective_dates(unit: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    text = unit["text"]
    for sent in re.split(r"(?<=[.\n])\s+", text):
        if re.search(r"effective\s+date|takes\s+effect|starts\s+on", sent, re.IGNORECASE):
            for m in _DATE_RE.finditer(sent):
                found.append((m.group("date"), sent.strip()))
    return found


def _extract_liability_caps(unit: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    found: list[tuple[dict[str, Any], str]] = []
    text = unit["text"]
    for sent in re.split(r"(?<=[.\n])\s+", text):
        if re.search(r"liabilit|cap", sent, re.IGNORECASE):
            for mention in extract_currency_mentions(sent):
                found.append((mention, sent.strip()))
    return found


def _extract_confidentiality_durations(unit: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for m in _CONFIDENTIALITY_DURATION_RE.finditer(unit["text"]):
        found.append((m.group("duration"), m.group(0).strip()))
    return found


def _extract_notice_signals(unit: dict[str, Any]) -> tuple[list[tuple[int, str]], bool]:
    """Return (explicit_day_values, explicitly_undecided). Never confuses confidentiality years with notice days."""
    days: list[tuple[int, str]] = []
    undecided = False
    for sent in re.split(r"(?<=[.\n।])\s*", unit["text"]):
        if not sent.strip():
            continue
        if _NOTICE_UNDECIDED_RE.search(sent):
            undecided = True
            continue
        if re.search(r"notice|सूचना", sent, re.IGNORECASE):
            for m in _NOTICE_DAYS_RE.finditer(sent):
                d_val = int(m.group("days"))
                if d_val > 0:
                    days.append((d_val, sent.strip()))
    return days, undecided


def _extract_bilingual_lines(units: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for unit in units:
        for line in unit["text"].splitlines():
            stripped = line.strip()
            if stripped and _DEVANAGARI_RE.search(stripped) and stripped not in seen:
                seen.add(stripped)
                lines.append(stripped)
    return lines


class LocalDeterministicAIProvider:
    """Provider-independent local deterministic legal document intelligence engine."""

    provider_id = "local_deterministic"

    def execute(
        self,
        action: str,
        context: BuiltAIContext,
        *,
        override_proposed_text: str | None = None,
    ) -> ProviderOutput:
        warnings = [
            "AI-generated assistance; requires explicit human legal review before any document change."
        ]
        all_text_for_scan = "\n".join(b.text for b in context.blocks) + "\n" + "\n".join(
            s.text for s in context.source_documents
        )
        warnings.extend(detect_prompt_injection_warnings(all_text_for_scan))

        if action == "rewrite_text":
            return self._rewrite_text(context, warnings, override_proposed_text=override_proposed_text)
        if action == "summarize_document":
            return self._summarize_document(context, warnings)
        if action == "identify_issues":
            return self._identify_issues(context, warnings)
        if action == "compare_versions":
            return self._compare_versions(context, warnings)
        raise ValueError(f"Unsupported AI action: {action}")

    def _rewrite_text(
        self,
        context: BuiltAIContext,
        warnings: list[str],
        *,
        override_proposed_text: str | None = None,
    ) -> ProviderOutput:
        targets = context.selected_blocks or context.blocks[:1]
        proposed_changes: list[dict[str, Any]] = []
        source_facts: list[str] = []
        missing_info: list[str] = []
        uncertainty_notes: list[str] = []

        for idx, blk in enumerate(targets):
            if override_proposed_text is not None and idx == 0:
                proposed_text = override_proposed_text
                meaning_preserved = True
                rationale = "Prepared demo rewrite proposal anchored strictly to the selected block and revision."
            else:
                proposed_text, meaning_preserved, rationale = _rewrite_clarity(
                    blk.text, context.user_instruction
                )

            source_facts.append(f"Block {blk.block_id} (rev {context.base_revision_number}): {blk.text}")
            proposed_changes.append(
                {
                    "block_id": blk.block_id,
                    "original_text": blk.text,
                    "proposed_text": proposed_text,
                    "meaning_preserved": meaning_preserved,
                    "rationale": rationale,
                    "epistemic_status": "proposed_edit",
                    "evidence": [
                        {
                            "source_type": "editable_block",
                            "source_id": blk.block_id,
                            "source_label": f"{context.document_title} (rev {context.base_revision_number})",
                            "source_revision": context.base_revision_number,
                            "source_status": "editable_draft",
                            "block_id": blk.block_id,
                            "quote": blk.text[:400],
                            "superseded": False,
                        }
                    ],
                }
            )

        for ins in context.case_instructions:
            source_facts.append(f"Case instruction v{ins.version}: {ins.title}")

        if context.case_instructions:
            uncertainty_notes.append(
                "Proposal incorporates active case instructions; verify instructions remain current before accepting."
            )

        # Check if numeric amounts changed between original and proposed
        for chg in proposed_changes:
            orig_nums = {m["amount"] for m in extract_currency_mentions(chg["original_text"])}
            prop_nums = {m["amount"] for m in extract_currency_mentions(chg["proposed_text"])}
            if orig_nums and orig_nums != prop_nums:
                chg["meaning_preserved"] = False
                uncertainty_notes.append(
                    "Monetary figure differs between original and proposed wording; partner review required."
                )

        if any("subject to negotiation" in b.text.lower() for b in targets):
            missing_info.append("Final partner-approved figure is still pending negotiation.")

        return ProviderOutput(
            provider_id=self.provider_id,
            uncertainty_level="medium" if uncertainty_notes or missing_info else "low",
            result={
                "proposed_changes": proposed_changes,
                "source_facts": source_facts,
                "missing_information": missing_info,
                "uncertainty_notes": uncertainty_notes,
            },
            warnings=warnings,
        )

    def _summarize_document(
        self,
        context: BuiltAIContext,
        warnings: list[str],
    ) -> ProviderOutput:
        units = _collect_text_units(context)
        key_points: list[dict[str, Any]] = []
        source_facts: list[str] = []
        missing_info: list[str] = []
        open_questions: list[str] = []

        full_text = "\n".join(u["text"] for u in units)
        currency_mentions = extract_currency_mentions(full_text)
        bilingual_lines = _extract_bilingual_lines(units)

        # Collect dates, caps, confidentiality duration, and notice period distinctly.
        date_values: dict[str, list[dict[str, Any]]] = {}
        cap_values: dict[str, list[dict[str, Any]]] = {}
        conf_durations: list[tuple[str, dict[str, Any]]] = []
        notice_days: dict[int, list[dict[str, Any]]] = {}
        notice_undecided_units: list[dict[str, Any]] = []

        for unit in units:
            for d_str, quote in _extract_effective_dates(unit):
                date_values.setdefault(d_str, []).append(_make_evidence(unit, quote))
            for mention, quote in _extract_liability_caps(unit):
                cap_values.setdefault(mention["raw"], []).append(_make_evidence(unit, quote))
            for dur, quote in _extract_confidentiality_durations(unit):
                conf_durations.append((dur, _make_evidence(unit, quote)))
            days_found, undecided = _extract_notice_signals(unit)
            for dv, quote in days_found:
                notice_days.setdefault(dv, []).append(_make_evidence(unit, quote))
            if undecided:
                notice_undecided_units.append(unit)

        summary_parts: list[str] = [
            f"Summary of {context.document_title} (revision {context.base_revision_number}, branch '{context.branch_name}')."
        ]

        if date_values:
            date_list = sorted(date_values.keys())
            status = "conflict" if len(date_list) > 1 else "source_fact"
            evs = [ev for vals in date_values.values() for ev in vals][:4]
            stmt = f"Effective date values referenced: {', '.join(date_list)}."
            key_points.append({"statement": stmt, "epistemic_status": status, "evidence": evs})
            source_facts.append(stmt)
            if len(date_list) > 1:
                open_questions.append("Confirm which effective date should govern.")

        if cap_values:
            cap_list = sorted(cap_values.keys())
            status = "conflict" if len(cap_list) > 1 else "source_fact"
            evs = [ev for vals in cap_values.values() for ev in vals][:4]
            stmt = f"Liability cap amounts referenced: {', '.join(cap_list)}."
            key_points.append({"statement": stmt, "epistemic_status": status, "evidence": evs})
            source_facts.append(stmt)
            if len(cap_list) > 1:
                open_questions.append("Confirm the agreed liability cap before approval.")

        if conf_durations:
            dur, ev = conf_durations[0]
            stmt = f"Confidentiality obligation duration: {dur} from the effective date (distinct from termination notice period)."
            key_points.append({"statement": stmt, "epistemic_status": "source_fact", "evidence": [ev]})
            source_facts.append(stmt)

        if notice_days:
            d_list = ", ".join(f"{d} calendar days" for d in sorted(notice_days.keys()))
            evs = [ev for vals in notice_days.values() for ev in vals][:3]
            stmt = f"Notice period referenced in supplied sources: {d_list}."
            key_points.append({"statement": stmt, "epistemic_status": "source_fact", "evidence": evs})
            source_facts.append(stmt)
        elif notice_undecided_units:
            ev = _make_evidence(notice_undecided_units[0], "Notice period not agreed / undecided in supplied source.")
            stmt = "Notice period is unknown / undecided in the supplied sources (must not be treated as 0 days)."
            key_points.append({"statement": stmt, "epistemic_status": "unknown", "evidence": [ev]})
            open_questions.append("Obtain the agreed termination notice period from the client/partner.")
        else:
            missing_info.append("Termination notice period clause is missing from the supplied text (not 0 days).")
            open_questions.append("Confirm whether a termination notice period clause should be added.")

        deadlines = _DEADLINE_RE.findall(full_text)
        if deadlines:
            source_facts.append(f"Review deadline referenced: {deadlines[0]}")

        if bilingual_lines:
            summary_parts.append(f"Contains {len(bilingual_lines)} Hindi/Devanagari line(s) preserved verbatim.")

        summary_parts.append(f"Identified {len(key_points)} grounded key point(s) and {len(open_questions)} open question(s).")

        uncertainty = "high" if (len(date_values) > 1 or len(cap_values) > 1) else ("medium" if missing_info or open_questions else "low")
        return ProviderOutput(
            provider_id=self.provider_id,
            uncertainty_level=uncertainty,
            result={
                "summary": " ".join(summary_parts),
                "key_points": key_points,
                "missing_information": missing_info,
                "open_questions": open_questions,
                "source_facts": source_facts,
                "preserved_bilingual_lines": bilingual_lines,
                "currency_mentions": currency_mentions,
            },
            warnings=warnings,
        )

    def _identify_issues(
        self,
        context: BuiltAIContext,
        warnings: list[str],
    ) -> ProviderOutput:
        units = _collect_text_units(context)
        issues: list[dict[str, Any]] = []
        source_facts: list[str] = []
        missing_info: list[str] = []
        unknown_items: list[str] = []

        full_text = "\n".join(u["text"] for u in units)
        currency_mentions = extract_currency_mentions(full_text)
        bilingual_lines = _extract_bilingual_lines(units)

        # Canonical grouping prevents duplicate findings across multiple sources.
        effective_date_map: dict[str, list[dict[str, Any]]] = {}
        liability_cap_map: dict[int | float, dict[str, Any]] = {}
        notice_day_map: dict[int, list[dict[str, Any]]] = {}
        notice_undecided_evs: list[dict[str, Any]] = []
        conf_duration_evs: list[tuple[str, dict[str, Any]]] = []

        for unit in units:
            for d_str, quote in _extract_effective_dates(unit):
                effective_date_map.setdefault(d_str, []).append(_make_evidence(unit, quote))
            for mention, quote in _extract_liability_caps(unit):
                amt = mention["amount"]
                bucket = liability_cap_map.setdefault(
                    amt, {"raw": mention["raw"], "amount": amt, "format": mention["format"], "evidence": []}
                )
                bucket["evidence"].append(_make_evidence(unit, quote))
            for dur, quote in _extract_confidentiality_durations(unit):
                conf_duration_evs.append((dur, _make_evidence(unit, quote)))
            days_found, undecided = _extract_notice_signals(unit)
            for dv, quote in days_found:
                notice_day_map.setdefault(dv, []).append(_make_evidence(unit, quote))
            if undecided:
                notice_undecided_evs.append(_make_evidence(unit, "Notice period undecided / not agreed."))

        # 1. Effective date conflict (deduplicated across agreement, terms, diligence note)
        if len(effective_date_map) > 1:
            sorted_dates = sorted(effective_date_map.keys())
            all_evs = [ev for d in sorted_dates for ev in effective_date_map[d]]
            issues.append(
                {
                    "finding_key": "effective_date_conflict",
                    "severity": "high",
                    "category": "conflict_with_source",
                    "epistemic_status": "conflict",
                    "title": "Conflicting effective dates across sources",
                    "description": f"Multiple distinct effective dates appear across authorized sources: {', '.join(sorted_dates)}. Confirm the final date before approval.",
                    "values_found": [
                        {"value": d, "sources": [e["source_label"] for e in effective_date_map[d]]}
                        for d in sorted_dates
                    ],
                    "evidence": all_evs[:8],
                    "source_conflicts": sorted_dates,
                }
            )

        # 2. Liability cap conflict (deduplicated across agreement, terms, diligence, amendments, v2)
        if len(liability_cap_map) > 1:
            sorted_amts = sorted(liability_cap_map.keys())
            all_raws = [liability_cap_map[a]["raw"] for a in sorted_amts]
            all_evs = [ev for a in sorted_amts for ev in liability_cap_map[a]["evidence"]]
            issues.append(
                {
                    "finding_key": "liability_cap_conflict",
                    "severity": "high",
                    "category": "conflict_with_source",
                    "epistemic_status": "conflict",
                    "title": "Conflicting liability cap amounts across sources",
                    "description": f"Multiple liability cap amounts appear across authorized sources: {', '.join(all_raws)}. Do not silently select one value.",
                    "values_found": [
                        {
                            "raw": liability_cap_map[a]["raw"],
                            "amount": a,
                            "format": liability_cap_map[a]["format"],
                            "sources": [e["source_label"] for e in liability_cap_map[a]["evidence"]],
                        }
                        for a in sorted_amts
                    ],
                    "evidence": all_evs[:10],
                    "source_conflicts": all_raws,
                }
            )

        # 3. Confidentiality duration fact (kept strictly separate from notice period)
        if conf_duration_evs:
            dur, ev = conf_duration_evs[0]
            source_facts.append(f"Confidentiality duration is {dur} from the effective date (not a notice period).")

        # 4. Missing vs unknown notice period (never reported as 0 days)
        editable_has_notice = any(
            re.search(r"notice\s+period", b.text, re.IGNORECASE) for b in context.blocks
        )
        if not editable_has_notice:
            missing_info.append(
                "The current editable draft has no notice-period clause (missing term; do not display 0 days)."
            )
            issues.append(
                {
                    "finding_key": "missing_notice_period_in_draft",
                    "severity": "high",
                    "category": "missing_term",
                    "epistemic_status": "missing_term",
                    "title": "Notice period clause missing from editable draft",
                    "description": "The active editable draft does not contain a termination notice-period clause. A missing clause must be treated as missing, never as zero days.",
                    "values_found": [],
                    "evidence": [],
                    "source_conflicts": [],
                }
            )

        if notice_undecided_evs:
            unknown_items.append(
                "Supplied sources state that no notice period has been agreed / notice period is undecided."
            )
            issues.append(
                {
                    "finding_key": "notice_period_unknown",
                    "severity": "medium",
                    "category": "unknown_term",
                    "epistemic_status": "unknown",
                    "title": "Notice period explicitly undecided in supporting sources",
                    "description": "Supporting client/commercial sources state the notice period is undecided or not agreed. Confirm before inserting any number of days.",
                    "values_found": [{"status": "unknown"}],
                    "evidence": notice_undecided_evs[:5],
                    "source_conflicts": [],
                }
            )

        # 5. Superseded / staged replacement source provenance warning
        for src in context.source_documents:
            if src.superseded:
                issues.append(
                    {
                        "finding_key": f"superseded_source_{src.source_id or src.document_id}",
                        "severity": "medium",
                        "category": "superseded_source",
                        "epistemic_status": "source_fact",
                        "title": f"Older source revision present: {src.source_id or src.display_name} rev {src.source_revision}",
                        "description": f"{src.display_name} is superseded by a newer source revision in this matter. Existing citations remain pinned to rev {src.source_revision} and must not be silently redirected.",
                        "values_found": [
                            {
                                "source_id": src.source_id,
                                "source_revision": src.source_revision,
                                "status": src.status,
                            }
                        ],
                        "evidence": [
                            {
                                "source_type": "source_document",
                                "source_id": src.document_id,
                                "source_label": f"{src.display_name} ({src.source_id} rev {src.source_revision})",
                                "source_revision": src.source_revision,
                                "source_status": src.status,
                                "block_id": None,
                                "quote": f"{src.source_id} revision {src.source_revision} ({src.status})",
                                "superseded": True,
                            }
                        ],
                        "source_conflicts": [],
                    }
                )
            elif src.status == "staged_replacement":
                source_facts.append(
                    f"Staged replacement source available: {src.display_name} ({src.source_id} rev {src.source_revision})."
                )

        # 6. Bilingual preservation check
        if bilingual_lines:
            issues.append(
                {
                    "finding_key": "bilingual_hindi_english_preservation",
                    "severity": "low",
                    "category": "bilingual_check",
                    "epistemic_status": "source_fact",
                    "title": "Bilingual English/Hindi content detected",
                    "description": f"{len(bilingual_lines)} Devanagari/Hindi line(s) detected. Preserve both language versions verbatim during review and export.",
                    "values_found": [{"hindi_line": line} for line in bilingual_lines[:5]],
                    "evidence": [],
                    "source_conflicts": [],
                }
            )

        uncertainty = "high" if any(i["severity"] == "high" for i in issues) else ("medium" if issues else "low")
        return ProviderOutput(
            provider_id=self.provider_id,
            uncertainty_level=uncertainty,
            result={
                "issues": issues,
                "source_facts": source_facts,
                "missing_information": missing_info,
                "unknown_items": unknown_items,
                "deduplicated_group_count": len(issues),
                "currency_mentions": currency_mentions,
            },
            warnings=warnings,
        )

    def _compare_versions(
        self,
        context: BuiltAIContext,
        warnings: list[str],
    ) -> ProviderOutput:
        base_clauses = _extract_clauses_from_blocks(context.blocks)
        target_clauses = _extract_clauses_from_blocks(context.comparison_blocks)

        base_by_key = {c["clause_key"]: c for c in base_clauses}
        target_by_key = {c["clause_key"]: c for c in target_clauses}

        all_keys = list(dict.fromkeys([c["clause_key"] for c in base_clauses] + [c["clause_key"] for c in target_clauses]))
        differences: list[dict[str, Any]] = []
        reordered: list[str] = []
        missing_info: list[str] = []

        for key in all_keys:
            bc = base_by_key.get(key)
            tc = target_by_key.get(key)
            if bc and not tc:
                differences.append(
                    {
                        "clause_key": key,
                        "base_block_id": bc["block_id"],
                        "target_block_id": None,
                        "base_clause_number": bc["clause_number"],
                        "target_clause_number": None,
                        "change_type": "removed",
                        "summary": f"Clause '{bc['title']}' (was #{bc['clause_number']}) is absent from target version.",
                        "base_text": bc["text"],
                        "target_text": None,
                        "potential_impact": "Verify whether removal was intentional.",
                        "uncertainty": "medium",
                        "evidence": [],
                    }
                )
            elif tc and not bc:
                differences.append(
                    {
                        "clause_key": key,
                        "base_block_id": None,
                        "target_block_id": tc["block_id"],
                        "base_clause_number": None,
                        "target_clause_number": tc["clause_number"],
                        "change_type": "added",
                        "summary": f"Clause '{tc['title']}' (#{tc['clause_number']}) was added in target version.",
                        "base_text": None,
                        "target_text": tc["text"],
                        "potential_impact": "Review new clause obligations and obtain partner confirmation.",
                        "uncertainty": "medium",
                        "evidence": [],
                    }
                )
            else:
                assert bc is not None and tc is not None
                moved = bc["clause_number"] != tc["clause_number"]
                norm_b = re.sub(r"\s+", " ", bc["text"].strip())
                norm_t = re.sub(r"\s+", " ", tc["text"].strip())
                text_changed = norm_b != norm_t
                if moved:
                    reordered.append(f"{bc['title']}: #{bc['clause_number']} → #{tc['clause_number']}")
                if moved and text_changed:
                    change_type = "moved_and_modified"
                    summary = f"Clause '{bc['title']}' moved from #{bc['clause_number']} to #{tc['clause_number']} and its text changed."
                    impact = "Re-anchor comments/citations and review substantive wording changes."
                elif moved:
                    change_type = "moved"
                    summary = f"Clause '{bc['title']}' moved from #{bc['clause_number']} to #{tc['clause_number']} with unchanged text."
                    impact = "Positional references may need updating; clause wording is unchanged."
                elif text_changed:
                    change_type = "modified"
                    summary = f"Clause '{bc['title']}' (#{bc['clause_number']}) text changed."
                    impact = "Review wording and commercial figure differences."
                else:
                    change_type = "unchanged"
                    summary = f"Clause '{bc['title']}' (#{bc['clause_number']}) is unchanged."
                    impact = ""
                differences.append(
                    {
                        "clause_key": key,
                        "base_block_id": bc["block_id"],
                        "target_block_id": tc["block_id"],
                        "base_clause_number": bc["clause_number"],
                        "target_clause_number": tc["clause_number"],
                        "change_type": change_type,
                        "summary": summary,
                        "base_text": bc["text"],
                        "target_text": tc["text"],
                        "potential_impact": impact,
                        "uncertainty": "medium" if text_changed else "low",
                        "evidence": [],
                    }
                )

        if not differences:
            missing_info.append("No numbered clauses detected for structural comparison.")

        return ProviderOutput(
            provider_id=self.provider_id,
            uncertainty_level="medium" if any(d["change_type"] != "unchanged" for d in differences) else "low",
            result={
                "base_label": f"{context.document_title} (rev {context.base_revision_number})",
                "target_label": context.comparison_label or "Target version",
                "base_revision_id": context.base_revision_id,
                "target_revision_id": context.comparison_revision_id,
                "target_source_document_id": context.comparison_source_document_id,
                "differences": differences,
                "reordered_clauses": reordered,
                "missing_information": missing_info,
            },
            warnings=warnings,
        )
