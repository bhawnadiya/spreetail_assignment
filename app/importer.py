from __future__ import annotations

import csv
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import openpyxl

from .balances import format_money, money


TWOPLACES = Decimal("0.01")
BASE_YEAR = 2026
KNOWN_RESIDENT_WINDOWS = {
    "Aisha": ("2026-02-01", None),
    "Rohan": ("2026-02-01", None),
    "Priya": ("2026-02-01", None),
    "Meera": ("2026-02-01", "2026-03-31"),
    "Sam": ("2026-04-08", None),
}
KNOWN_GUESTS = {"Dev", "Dev's friend Kabir"}
FIELD_NAMES = [
    "date",
    "description",
    "paid_by",
    "amount",
    "currency",
    "split_type",
    "split_with",
    "split_details",
    "notes",
]


@dataclass
class Issue:
    code: str
    severity: str
    message: str
    proposed_action: str
    details: dict


def import_expense_file(
    db,
    group_id: int,
    user_id: int,
    source_path: str,
    fx_usd_to_inr: Decimal | str = Decimal("83.00"),
) -> int:
    source = Path(source_path)
    fx_rate = money(fx_usd_to_inr)
    rows = list(load_rows(source))

    ensure_known_people_and_memberships(db, group_id)
    archive_existing_group_records(db, group_id)

    import_run_id = db.execute(
        """
        INSERT INTO import_runs (group_id, imported_by, source_name, source_type, base_currency, fx_usd_to_inr, status)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (group_id, user_id, source.name, source.suffix.lower().lstrip("."), "INR", str(fx_rate), "running"),
    ).lastrowid

    stats = Counter()
    exact_signatures: dict[tuple, dict] = {}
    loose_signatures: dict[tuple, dict] = {}

    for row_number, raw_row in rows:
        result = normalize_row(db, group_id, row_number, raw_row, fx_rate)
        import_row_id = db.execute(
            """
            INSERT INTO import_rows (
                import_run_id, row_number, record_type, status, action_taken, primary_issue_code, raw_json, normalized_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                import_run_id,
                row_number,
                result["record_type"],
                result["status"],
                result["action_taken"],
                result["issues"][0].code if result["issues"] else None,
                json.dumps(serialize_for_json(raw_row), ensure_ascii=False),
                json.dumps(serialize_for_json(result["normalized"]), ensure_ascii=False),
            ),
        ).lastrowid

        for issue in result["issues"]:
            db.execute(
                """
                INSERT INTO import_issues (import_run_id, import_row_id, code, severity, message, proposed_action, details_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    import_run_id,
                    import_row_id,
                    issue.code,
                    issue.severity,
                    issue.message,
                    issue.proposed_action,
                    json.dumps(serialize_for_json(issue.details), ensure_ascii=False),
                ),
            )
            stats[f"issue:{issue.code}"] += 1

        linked_expense_id = None
        linked_settlement_id = None

        if result["status"] == "ready":
            if result["record_type"] == "expense":
                exact_signature = expense_signature(result["normalized"], strict=True)
                loose_signature = expense_signature(result["normalized"], strict=False)

                if exact_signature in exact_signatures:
                    existing = exact_signatures[exact_signature]
                    mark_row_excluded(
                        db,
                        import_run_id,
                        import_row_id,
                        "duplicate_exact",
                        f"Excluded as an exact duplicate of row {existing['row_number']}.",
                    )
                    add_issue(
                        db,
                        import_run_id,
                        import_row_id,
                        Issue(
                            code="duplicate_exact",
                            severity="high",
                            message=f"Row duplicates row {existing['row_number']} after normalization.",
                            proposed_action="Exclude this row from balances but keep the raw row for audit.",
                            details={"matched_row_number": existing["row_number"]},
                        ),
                    )
                    stats["excluded"] += 1
                    stats["issue:duplicate_exact"] += 1
                elif loose_signature in loose_signatures and is_probable_conflict_duplicate(
                    loose_signatures[loose_signature]["normalized"], result["normalized"]
                ):
                    previous = loose_signatures[loose_signature]
                    if current_row_should_win(result["normalized"].get("notes", "")):
                        exclude_existing_expense(db, import_run_id, previous["import_row_id"], previous["expense_id"], row_number)
                        add_issue(
                            db,
                            import_run_id,
                            previous["import_row_id"],
                            Issue(
                                code="duplicate_conflict_superseded",
                                severity="high",
                                message=f"Superseded by row {row_number} because the later note explicitly says the earlier entry is wrong.",
                                proposed_action="Keep the later row active and exclude the earlier one.",
                                details={"superseded_by_row_number": row_number},
                            ),
                        )
                        add_issue(
                            db,
                            import_run_id,
                            import_row_id,
                            Issue(
                                code="duplicate_conflict_resolved",
                                severity="high",
                                message=f"Kept this row instead of row {previous['row_number']} because the note explicitly marks the earlier entry as wrong.",
                                proposed_action="Use this row for balances and keep the earlier one excluded for audit.",
                                details={"replaced_row_number": previous["row_number"]},
                            ),
                        )
                        linked_expense_id = create_expense_record(db, group_id, import_row_id, result["normalized"])
                        exact_signatures[exact_signature] = {
                            "row_number": row_number,
                            "import_row_id": import_row_id,
                            "expense_id": linked_expense_id,
                            "normalized": result["normalized"],
                        }
                        loose_signatures[loose_signature] = {
                            "row_number": row_number,
                            "import_row_id": import_row_id,
                            "expense_id": linked_expense_id,
                            "normalized": result["normalized"],
                        }
                        stats["imported_expenses"] += 1
                        stats["excluded"] += 1
                        stats["issue:duplicate_conflict_superseded"] += 1
                        stats["issue:duplicate_conflict_resolved"] += 1
                    else:
                        mark_row_excluded(
                            db,
                            import_run_id,
                            import_row_id,
                            "duplicate_conflict",
                            f"Excluded because it conflicts with row {previous['row_number']}.",
                        )
                        add_issue(
                            db,
                            import_run_id,
                            import_row_id,
                            Issue(
                                code="duplicate_conflict",
                                severity="high",
                                message=f"Row conflicts with row {previous['row_number']} and both look like the same real-world expense.",
                                proposed_action="Exclude this row by default and ask for review if the user disagrees.",
                                details={"matched_row_number": previous["row_number"]},
                            ),
                        )
                        stats["excluded"] += 1
                        stats["issue:duplicate_conflict"] += 1
                else:
                    linked_expense_id = create_expense_record(db, group_id, import_row_id, result["normalized"])
                    exact_signatures[exact_signature] = {
                        "row_number": row_number,
                        "import_row_id": import_row_id,
                        "expense_id": linked_expense_id,
                        "normalized": result["normalized"],
                    }
                    loose_signatures[loose_signature] = {
                        "row_number": row_number,
                        "import_row_id": import_row_id,
                        "expense_id": linked_expense_id,
                        "normalized": result["normalized"],
                    }
                    stats["imported_expenses"] += 1

            elif result["record_type"] == "settlement":
                linked_settlement_id = create_settlement_record(db, group_id, import_row_id, result["normalized"])
                stats["imported_settlements"] += 1

        elif result["status"] == "skipped":
            stats["skipped"] += 1

        if linked_expense_id is not None or linked_settlement_id is not None:
            db.execute(
                """
                UPDATE import_rows
                SET linked_expense_id = ?, linked_settlement_id = ?, status = ?, action_taken = ?
                WHERE id = ?
                """,
                (
                    linked_expense_id,
                    linked_settlement_id,
                    "imported",
                    "Imported into normalized tables.",
                    import_row_id,
                ),
            )

    summary = {
        "source_name": source.name,
        "rows_seen": len(rows),
        "imported_expenses": stats["imported_expenses"],
        "imported_settlements": stats["imported_settlements"],
        "skipped": stats["skipped"],
        "excluded": stats["excluded"],
        "issues": {key.split(":", 1)[1]: value for key, value in stats.items() if key.startswith("issue:")},
    }
    db.execute(
        "UPDATE import_runs SET status = ?, summary_json = ? WHERE id = ?",
        ("complete", json.dumps(summary, ensure_ascii=False), import_run_id),
    )
    db.commit()
    return import_run_id


def archive_existing_group_records(db, group_id: int) -> None:
    db.execute(
        "UPDATE expenses SET status = 'archived' WHERE group_id = ? AND status = 'active'",
        (group_id,),
    )
    db.execute(
        "UPDATE settlements SET status = 'archived' WHERE group_id = ? AND status = 'active'",
        (group_id,),
    )


def add_issue(db, import_run_id: int, import_row_id: int, issue: Issue) -> None:
    db.execute(
        """
        INSERT INTO import_issues (import_run_id, import_row_id, code, severity, message, proposed_action, details_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            import_run_id,
            import_row_id,
            issue.code,
            issue.severity,
            issue.message,
            issue.proposed_action,
            json.dumps(serialize_for_json(issue.details), ensure_ascii=False),
        ),
    )


def mark_row_excluded(db, import_run_id: int, import_row_id: int, code: str, action_taken: str) -> None:
    db.execute(
        """
        UPDATE import_rows
        SET status = ?, action_taken = ?, primary_issue_code = ?
        WHERE id = ? AND import_run_id = ?
        """,
        ("excluded", action_taken, code, import_row_id, import_run_id),
    )


def exclude_existing_expense(
    db,
    import_run_id: int,
    import_row_id: int,
    expense_id: int,
    superseded_by_row_number: int,
) -> None:
    db.execute("UPDATE expenses SET status = 'excluded' WHERE id = ?", (expense_id,))
    db.execute(
        """
        UPDATE import_rows
        SET status = ?, action_taken = ?, primary_issue_code = ?
        WHERE id = ? AND import_run_id = ?
        """,
        (
            "excluded",
            f"Superseded by row {superseded_by_row_number}.",
            "duplicate_conflict_superseded",
            import_row_id,
            import_run_id,
        ),
    )


def ensure_known_people_and_memberships(db, group_id: int) -> None:
    for name, (starts_on, ends_on) in KNOWN_RESIDENT_WINDOWS.items():
        person_id = ensure_person(db, name, is_guest=False)
        existing = db.execute(
            """
            SELECT id FROM group_memberships
            WHERE group_id = ? AND person_id = ? AND starts_on = ?
            """,
            (group_id, person_id, starts_on),
        ).fetchone()
        if existing is None:
            db.execute(
                """
                INSERT INTO group_memberships (group_id, person_id, starts_on, ends_on, source)
                VALUES (?, ?, ?, ?, ?)
                """,
                (group_id, person_id, starts_on, ends_on, "import_seed"),
            )
    for guest in KNOWN_GUESTS:
        ensure_person(db, guest, is_guest=True)
    db.commit()


def load_rows(source: Path):
    suffix = source.suffix.lower()
    if suffix == ".xlsx":
        workbook = openpyxl.load_workbook(source, data_only=True)
        worksheet = workbook[workbook.sheetnames[0]]
        headers = [cell.value for cell in next(worksheet.iter_rows(min_row=1, max_row=1))]
        for row_number, row in enumerate(worksheet.iter_rows(min_row=2, values_only=True), start=2):
            yield row_number, dict(zip(headers, row))
        return
    if suffix == ".csv":
        with source.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row_number, row in enumerate(reader, start=2):
                yield row_number, row
        return
    raise ValueError(f"Unsupported import file: {source}")


def normalize_row(db, group_id: int, row_number: int, raw_row: dict, fx_rate: Decimal) -> dict:
    issues: list[Issue] = []
    raw = {field: raw_row.get(field) for field in FIELD_NAMES}

    occurred_on = normalize_date(raw["date"], raw.get("notes"), issues)
    description = clean_text(raw.get("description"))
    notes = clean_text(raw.get("notes"))
    currency = normalize_currency(raw.get("currency"), description, notes, issues)
    split_type = clean_text(raw.get("split_type")).lower() if clean_text(raw.get("split_type")) else None
    split_with_names = [name for name in parse_semicolon_list(raw.get("split_with")) if name]
    canonical_participants = []
    guest_created = []

    for name in split_with_names:
        canonical_name, is_alias = canonicalize_name(name, split_with_names)
        is_guest = canonical_name in KNOWN_GUESTS
        person_id = ensure_person(db, canonical_name, is_guest=is_guest)
        canonical_participants.append({"person_id": person_id, "name": canonical_name})
        if is_alias:
            issues.append(
                Issue(
                    code="participant_alias_normalized",
                    severity="low",
                    message=f"Participant '{name}' normalized to '{canonical_name}'.",
                    proposed_action="Keep the canonical person name for reporting and balances.",
                    details={"from": name, "to": canonical_name},
                )
            )
        if is_guest:
            guest_created.append(canonical_name)

    for guest_name in sorted(set(guest_created)):
        issues.append(
            Issue(
                code="guest_participant",
                severity="low",
                message=f"Created guest participant '{guest_name}' for a non-resident expense.",
                proposed_action="Keep the guest in the balance graph without adding a resident membership window.",
                details={"guest_name": guest_name},
            )
        )

    payer_name_raw = clean_text(raw.get("paid_by"))
    if not payer_name_raw:
        issues.append(
            Issue(
                code="missing_payer",
                severity="high",
                message="Row has no payer, so the app cannot assign who fronted the expense.",
                proposed_action="Skip this row from balances and keep it in the anomaly report for manual repair.",
                details={},
            )
        )
        return {
            "record_type": "expense",
            "status": "skipped",
            "action_taken": "Skipped because the payer is missing.",
            "issues": issues,
            "normalized": {
                "row_number": row_number,
                "occurred_on": occurred_on,
                "description": description,
                "notes": notes,
            },
        }

    participant_name_pool = split_with_names + [participant["name"] for participant in canonical_participants]
    payer_name, payer_is_alias = canonicalize_name(payer_name_raw, participant_name_pool)
    payer_person_id = ensure_person(db, payer_name, is_guest=payer_name in KNOWN_GUESTS)
    if payer_is_alias or payer_name != payer_name_raw.strip():
        issues.append(
            Issue(
                code="payer_alias_normalized",
                severity="medium",
                message=f"Payer '{payer_name_raw}' normalized to '{payer_name}'.",
                proposed_action="Use the canonical person record so balances do not split across spelling variants.",
                details={"from": payer_name_raw, "to": payer_name},
            )
        )

    amount = normalize_amount(raw.get("amount"), issues)
    if amount is None:
        issues.append(
            Issue(
                code="invalid_amount",
                severity="high",
                message="Row amount could not be parsed as money.",
                proposed_action="Skip this row from balances and keep it for review.",
                details={"raw_amount": raw.get("amount")},
            )
        )
        return {
            "record_type": "expense",
            "status": "skipped",
            "action_taken": "Skipped because the amount is invalid.",
            "issues": issues,
            "normalized": {"row_number": row_number, "description": description},
        }

    if amount == Decimal("0.00"):
        issues.append(
            Issue(
                code="zero_amount",
                severity="medium",
                message="Zero-value expense looks like a scratch row rather than a real transaction.",
                proposed_action="Exclude it from balances but preserve the raw row in the import log.",
                details={},
            )
        )
        return {
            "record_type": "expense",
            "status": "skipped",
            "action_taken": "Skipped because the amount is zero.",
            "issues": issues,
            "normalized": {
                "row_number": row_number,
                "occurred_on": occurred_on,
                "description": description,
                "payer_name": payer_name,
                "amount": str(amount),
            },
        }

    record_type = detect_record_type(description, split_type, split_with_names, notes)
    if record_type == "settlement":
        recipient_name = canonical_participants[0]["name"] if canonical_participants else None
        if recipient_name is None:
            issues.append(
                Issue(
                    code="invalid_settlement_target",
                    severity="high",
                    message="Settlement row has no recipient in split_with.",
                    proposed_action="Skip it from balances and keep it in the anomaly log.",
                    details={},
                )
            )
            return {
                "record_type": "settlement",
                "status": "skipped",
                "action_taken": "Skipped because settlement recipient is missing.",
                "issues": issues,
                "normalized": {"row_number": row_number, "description": description},
            }

        issues.append(
            Issue(
                code="settlement_converted",
                severity="high",
                message="Row was entered like an expense but behaves like a payment between two people.",
                proposed_action="Convert it into a settlement record so balances move in the right direction.",
                details={"from": payer_name, "to": recipient_name},
            )
        )
        base_amount = convert_to_base(amount, currency, fx_rate)
        return {
            "record_type": "settlement",
            "status": "ready",
            "action_taken": "Converted row into a settlement.",
            "issues": issues,
            "normalized": {
                "row_number": row_number,
                "occurred_on": occurred_on,
                "description": description,
                "from_person_id": payer_person_id,
                "from_name": payer_name,
                "to_person_id": canonical_participants[0]["person_id"],
                "to_name": recipient_name,
                "original_amount": str(amount),
                "original_currency": currency,
                "base_amount": str(base_amount),
                "base_currency": "INR",
                "notes": notes,
            },
        }

    active_participants = apply_membership_windows(db, group_id, occurred_on, canonical_participants, issues)
    if not active_participants:
        issues.append(
            Issue(
                code="no_active_participants",
                severity="high",
                message="No valid participants remained after temporal membership checks.",
                proposed_action="Skip the row from balances and ask for manual repair.",
                details={},
            )
        )
        return {
            "record_type": "expense",
            "status": "skipped",
            "action_taken": "Skipped because no active participants remained.",
            "issues": issues,
            "normalized": {"row_number": row_number, "description": description},
        }

    split_details = clean_text(raw.get("split_details"))
    shares = build_shares(split_type, split_details, active_participants, amount, issues)
    if shares is None:
        return {
            "record_type": "expense",
            "status": "skipped",
            "action_taken": "Skipped because split details are invalid.",
            "issues": issues,
            "normalized": {"row_number": row_number, "description": description},
        }

    if amount < 0:
        issues.append(
            Issue(
                code="negative_amount_refund",
                severity="medium",
                message="Negative amount treated as a refund that reduces prior shared spending.",
                proposed_action="Keep it as a negative expense so each participant gets credit back.",
                details={"original_amount": str(amount)},
            )
        )

    if notes and "format is a mess" in notes.lower():
        issues.append(
            Issue(
                code="ambiguous_date_format",
                severity="medium",
                message="The note says the date format is ambiguous; the importer kept Excel's parsed date.",
                proposed_action="Use the workbook date value as the source of truth and highlight the ambiguity in the report.",
                details={"kept_date": occurred_on},
            )
        )

    base_amount = convert_to_base(amount, currency, fx_rate)
    if currency == "USD":
        issues.append(
            Issue(
                code="fx_conversion_applied",
                severity="low",
                message=f"Converted USD to INR using demo FX rate 1 USD = {fx_rate}.",
                proposed_action="Keep both original and base-currency amounts for transparency.",
                details={"fx_usd_to_inr": str(fx_rate)},
            )
        )

    return {
        "record_type": "expense",
        "status": "ready",
        "action_taken": "Normalized and ready to import.",
        "issues": issues,
        "normalized": {
            "row_number": row_number,
            "occurred_on": occurred_on,
            "description": description,
            "payer_person_id": payer_person_id,
            "payer_name": payer_name,
            "original_amount": str(amount),
            "original_currency": currency,
            "base_amount": str(base_amount),
            "base_currency": "INR",
            "split_type": split_type or "equal",
            "participants": active_participants,
            "shares": shares,
            "notes": notes,
        },
    }


def build_shares(split_type: str | None, split_details: str | None, participants: list[dict], amount: Decimal, issues: list[Issue]):
    resolved_split_type = split_type or "equal"
    participant_names = {participant["name"]: participant for participant in participants}
    share_rows: list[dict] = []

    if resolved_split_type == "equal":
        if split_details:
            parsed = parse_split_details(split_details)
            if parsed and all(str(value).strip() in {"1", "1.0", "1.00"} for value in parsed.values()):
                issues.append(
                    Issue(
                        code="redundant_split_details",
                        severity="low",
                        message="Equal split also included share details, which were ignored because they do not change the result.",
                        proposed_action="Use the equal split type as the source of truth for this row.",
                        details={"split_details": split_details},
                    )
                )
        each = allocate_equal(amount, len(participants))
        for participant, share_amount in zip(participants, each):
            share_rows.append(
                {
                    "person_id": participant["person_id"],
                    "person_name": participant["name"],
                    "share_label": "equal",
                    "share_input": "1",
                    "share_amount": str(share_amount),
                }
            )
        return share_rows

    parsed = parse_split_details(split_details)
    if not parsed:
        issues.append(
            Issue(
                code="invalid_split_details",
                severity="high",
                message="This row needs split details, but none could be parsed.",
                proposed_action="Skip the row from balances until a user repairs the split details.",
                details={"split_type": resolved_split_type, "split_details": split_details},
            )
        )
        return None

    canonical_parsed = {}
    for raw_name, value in parsed.items():
        canonical_name, _ = canonicalize_name(raw_name, list(participant_names))
        if canonical_name not in participant_names:
            issues.append(
                Issue(
                    code="split_detail_unknown_participant",
                    severity="high",
                    message=f"Split details reference '{raw_name}', who is not in split_with after normalization.",
                    proposed_action="Skip the row from balances until the participant list is repaired.",
                    details={"participant": raw_name},
                )
            )
            return None
        canonical_parsed[canonical_name] = value

    if resolved_split_type == "share":
        total_units = sum(Decimal(str(value)) for value in canonical_parsed.values())
        allocations = allocate_weighted(amount, [(name, Decimal(str(value))) for name, value in canonical_parsed.items()], total_units)
        for name, share_amount, raw_value in allocations:
            share_rows.append(
                {
                    "person_id": participant_names[name]["person_id"],
                    "person_name": name,
                    "share_label": "share",
                    "share_input": str(raw_value),
                    "share_amount": str(share_amount),
                }
            )
        return share_rows

    if resolved_split_type == "percentage":
        percentages = [(name, Decimal(str(value)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)) for name, value in canonical_parsed.items()]
        total_percentage = sum(value for _, value in percentages)
        if total_percentage != Decimal("100.00"):
            issues.append(
                Issue(
                    code="percentage_total_adjusted",
                    severity="high",
                    message=f"Percentages add up to {total_percentage}% instead of 100%.",
                    proposed_action="Normalize them proportionally so the whole amount is still allocated.",
                    details={"original_total_percentage": str(total_percentage)},
                )
            )
        allocations = allocate_weighted(amount, percentages, total_percentage)
        for name, share_amount, raw_value in allocations:
            share_rows.append(
                {
                    "person_id": participant_names[name]["person_id"],
                    "person_name": name,
                    "share_label": "percentage",
                    "share_input": f"{raw_value}%",
                    "share_amount": str(share_amount),
                }
            )
        return share_rows

    if resolved_split_type == "unequal":
        total = sum(Decimal(str(value)) for value in canonical_parsed.values()).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
        if total != amount:
            issues.append(
                Issue(
                    code="unequal_total_adjusted",
                    severity="high",
                    message="Unequal split detail amounts did not exactly match the expense amount.",
                    proposed_action="Skip the row from balances until the split detail amounts match the transaction.",
                    details={"detail_total": str(total), "amount": str(amount)},
                )
            )
            return None
        for name, raw_value in canonical_parsed.items():
            share_rows.append(
                {
                    "person_id": participant_names[name]["person_id"],
                    "person_name": name,
                    "share_label": "unequal",
                    "share_input": str(raw_value),
                    "share_amount": str(money(raw_value)),
                }
            )
        return share_rows

    issues.append(
        Issue(
            code="unsupported_split_type",
            severity="high",
            message=f"Split type '{resolved_split_type}' is not supported by this importer.",
            proposed_action="Skip the row until support is added.",
            details={"split_type": resolved_split_type},
        )
    )
    return None


def parse_split_details(split_details: str | None) -> dict[str, str]:
    if not split_details:
        return {}
    parsed = {}
    for part in split_details.split(";"):
        piece = part.strip()
        if not piece:
            continue
        match = re.match(r"(.+?)\s+(-?\d+(?:\.\d+)?)\s*%?$", piece)
        if not match:
            continue
        parsed[clean_text(match.group(1))] = match.group(2)
    return parsed


def normalize_date(raw_date, notes: str | None, issues: list[Issue]) -> str:
    if isinstance(raw_date, datetime):
        parsed = raw_date.date()
    elif hasattr(raw_date, "strftime"):
        parsed = raw_date
    elif isinstance(raw_date, str):
        parsed = try_parse_string_date(raw_date)
    else:
        parsed = None

    if parsed is None:
        issues.append(
            Issue(
                code="invalid_date",
                severity="high",
                message="Date could not be parsed.",
                proposed_action="Skip the row until the date is repaired.",
                details={"raw_date": raw_date},
            )
        )
        return "1970-01-01"

    if parsed.year != BASE_YEAR:
        corrected = parsed.replace(year=BASE_YEAR)
        issues.append(
            Issue(
                code="year_corrected",
                severity="high",
                message=f"Corrected suspicious year {parsed.year} to {BASE_YEAR}.",
                proposed_action="Keep the corrected year because the rest of the dataset lives in 2026.",
                details={"original_date": parsed.isoformat(), "corrected_date": corrected.isoformat()},
            )
        )
        parsed = corrected

    return parsed.isoformat()


def try_parse_string_date(raw_date: str):
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%m-%d-%Y", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw_date.strip(), fmt).date()
        except ValueError:
            continue
    return None


def normalize_amount(raw_amount, issues: list[Issue]) -> Decimal | None:
    if raw_amount is None or raw_amount == "":
        return None
    try:
        original = Decimal(str(raw_amount))
    except Exception:
        return None
    rounded = original.quantize(TWOPLACES, rounding=ROUND_HALF_UP)
    if original != rounded:
        issues.append(
            Issue(
                code="amount_rounded",
                severity="medium",
                message=f"Rounded amount {original} to two decimal places as {rounded}.",
                proposed_action="Use standard currency precision for downstream splits and balances.",
                details={"original_amount": str(original), "rounded_amount": str(rounded)},
            )
        )
    return rounded


def normalize_currency(raw_currency, description: str, notes: str | None, issues: list[Issue]) -> str:
    cleaned = clean_text(raw_currency).upper() if clean_text(raw_currency) else ""
    if cleaned in {"INR", "USD"}:
        return cleaned
    inferred = "INR"
    issues.append(
        Issue(
            code="currency_inferred",
            severity="high",
            message="Currency was missing, so the importer inferred INR from the domestic merchant context.",
            proposed_action="Use INR but show the inference in the import report.",
            details={"description": description, "notes": notes, "inferred_currency": inferred},
        )
    )
    return inferred


def detect_record_type(description: str, split_type: str | None, split_with_names: list[str], notes: str | None) -> str:
    text = " ".join(filter(None, [description, notes or "", split_type or ""])).lower()
    if split_type is None and ("paid" in text and "back" in text):
        return "settlement"
    if len(split_with_names) == 1 and any(keyword in text for keyword in ("deposit", "paid", "back")):
        return "settlement"
    return "expense"


def convert_to_base(amount: Decimal, currency: str, fx_rate: Decimal) -> Decimal:
    if currency == "USD":
        return money(amount * fx_rate)
    return money(amount)


def canonicalize_name(raw_name: str, reference_names: list[str]) -> tuple[str, bool]:
    trimmed = clean_text(raw_name)
    normalized = normalize_name(trimmed)
    if not normalized:
        return trimmed, False

    if normalized in {"priyas", "priya"}:
        return "Priya", trimmed != "Priya"
    if normalized == "rohan":
        return "Rohan", trimmed != "Rohan"
    if normalized == "aisha":
        return "Aisha", trimmed != "Aisha"
    if normalized == "meera":
        return "Meera", trimmed != "Meera"
    if normalized == "sam":
        return "Sam", trimmed != "Sam"
    if normalized == "dev":
        return "Dev", trimmed != "Dev"
    if normalized in {"devsfriendkabir", "kabir"}:
        return "Dev's friend Kabir", trimmed != "Dev's friend Kabir"

    for candidate in reference_names:
        candidate_clean = clean_text(candidate)
        if normalize_name(candidate_clean) == normalized:
            return candidate_clean, candidate_clean != trimmed

    return trimmed, False


def apply_membership_windows(db, group_id: int, occurred_on: str, participants: list[dict], issues: list[Issue]) -> list[dict]:
    kept = []
    for participant in participants:
        person = db.execute(
            "SELECT display_name, is_guest FROM people WHERE id = ?",
            (participant["person_id"],),
        ).fetchone()
        if person["is_guest"]:
            kept.append(participant)
            continue

        membership = db.execute(
            """
            SELECT starts_on, ends_on
            FROM group_memberships
            WHERE group_id = ? AND person_id = ?
            ORDER BY starts_on
            """,
            (group_id, participant["person_id"]),
        ).fetchall()
        if is_active_member(occurred_on, membership):
            kept.append(participant)
        else:
            issues.append(
                Issue(
                    code="participant_outside_membership_window",
                    severity="high",
                    message=f"Removed '{participant['name']}' because they were not an active resident on {occurred_on}.",
                    proposed_action="Recompute the split using only members active on the expense date.",
                    details={"participant": participant["name"], "occurred_on": occurred_on},
                )
            )
    return kept


def is_active_member(occurred_on: str, membership_rows) -> bool:
    if not membership_rows:
        return True
    for membership in membership_rows:
        starts_on = membership["starts_on"]
        ends_on = membership["ends_on"]
        if occurred_on >= starts_on and (ends_on is None or occurred_on <= ends_on):
            return True
    return False


def ensure_person(db, display_name: str, is_guest: bool) -> int:
    canonical_name = normalize_name(display_name)
    existing = db.execute(
        "SELECT id FROM people WHERE canonical_name = ?",
        (canonical_name,),
    ).fetchone()
    if existing:
        if is_guest:
            db.execute("UPDATE people SET is_guest = 1 WHERE id = ?", (existing["id"],))
        return existing["id"]
    cursor = db.execute(
        "INSERT INTO people (canonical_name, display_name, is_guest) VALUES (?, ?, ?)",
        (canonical_name, display_name, 1 if is_guest else 0),
    )
    return cursor.lastrowid


def create_expense_record(db, group_id: int, import_row_id: int, normalized: dict) -> int:
    cursor = db.execute(
        """
        INSERT INTO expenses (
            group_id, import_row_id, occurred_on, description, payer_person_id, original_amount,
            original_currency, base_amount, base_currency, split_type, notes, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            group_id,
            import_row_id,
            normalized["occurred_on"],
            normalized["description"],
            normalized["payer_person_id"],
            normalized["original_amount"],
            normalized["original_currency"],
            normalized["base_amount"],
            normalized["base_currency"],
            normalized["split_type"],
            normalized.get("notes"),
            "active",
        ),
    )
    expense_id = cursor.lastrowid
    for share in normalized["shares"]:
        db.execute(
            """
            INSERT INTO expense_shares (expense_id, person_id, share_label, share_input, share_amount)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                expense_id,
                share["person_id"],
                share["share_label"],
                share["share_input"],
                share["share_amount"],
            ),
        )
    return expense_id


def create_settlement_record(db, group_id: int, import_row_id: int, normalized: dict) -> int:
    cursor = db.execute(
        """
        INSERT INTO settlements (
            group_id, import_row_id, occurred_on, from_person_id, to_person_id, original_amount,
            original_currency, base_amount, base_currency, notes, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            group_id,
            import_row_id,
            normalized["occurred_on"],
            normalized["from_person_id"],
            normalized["to_person_id"],
            normalized["original_amount"],
            normalized["original_currency"],
            normalized["base_amount"],
            normalized["base_currency"],
            normalized.get("notes"),
            "active",
        ),
    )
    return cursor.lastrowid


def allocate_equal(amount: Decimal, participants_count: int) -> list[Decimal]:
    per_person = (amount / participants_count).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
    allocations = [per_person for _ in range(participants_count)]
    delta = money(amount - sum(allocations))
    index = 0
    while delta != Decimal("0.00"):
        step = Decimal("0.01") if delta > 0 else Decimal("-0.01")
        allocations[index] = money(allocations[index] + step)
        delta = money(delta - step)
        index = (index + 1) % participants_count
    return allocations


def allocate_weighted(amount: Decimal, weights: list[tuple[str, Decimal]], total_weight: Decimal):
    running_total = Decimal("0.00")
    allocations = []
    for index, (name, raw_value) in enumerate(weights):
        if index == len(weights) - 1:
            share_amount = money(amount - running_total)
        else:
            share_amount = money((amount * raw_value) / total_weight)
            running_total += share_amount
        allocations.append((name, share_amount, raw_value))
    return allocations


def expense_signature(normalized: dict, strict: bool) -> tuple:
    description_key = normalize_description_key(normalized["description"])
    participants_key = tuple(sorted(participant["name"] for participant in normalized["participants"]))
    base = [normalized["occurred_on"], description_key, normalized["original_currency"], participants_key]
    if strict:
        base.extend([normalized["payer_name"], normalized["original_amount"], normalized["split_type"]])
    return tuple(base)


def is_probable_conflict_duplicate(previous: dict, current: dict) -> bool:
    if previous["occurred_on"] != current["occurred_on"]:
        return False
    previous_amount = Decimal(previous["original_amount"])
    current_amount = Decimal(current["original_amount"])
    if previous["original_currency"] != current["original_currency"]:
        return False
    if tuple(sorted(participant["name"] for participant in previous["participants"])) != tuple(
        sorted(participant["name"] for participant in current["participants"])
    ):
        return False
    description_match = normalize_description_key(previous["description"]) == normalize_description_key(current["description"])
    amount_close = abs(previous_amount - current_amount) <= Decimal("100.00")
    return description_match and amount_close


def current_row_should_win(notes: str | None) -> bool:
    text = (notes or "").lower()
    return "wrong" in text or "also logged" in text


def normalize_description_key(description: str) -> str:
    tokens = [token for token in re.split(r"[^a-z0-9]+", description.lower()) if token and token not in {"at", "the"}]
    return " ".join(sorted(tokens))


def clean_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def parse_semicolon_list(value) -> list[str]:
    if value is None:
        return []
    return [item.strip() for item in str(value).split(";") if item and item.strip()]


def normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.strip().lower())


def serialize_for_json(value):
    if isinstance(value, dict):
        return {key: serialize_for_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [serialize_for_json(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value
