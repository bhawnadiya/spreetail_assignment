from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


TWOPLACES = Decimal("0.01")


def money(value: str | Decimal | int | float) -> Decimal:
    if isinstance(value, Decimal):
        amount = value
    else:
        amount = Decimal(str(value))
    return amount.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def format_money(value: str | Decimal | int | float, currency: str = "INR") -> str:
    amount = money(value)
    symbol = "₹" if currency == "INR" else "$"
    return f"{symbol}{amount:,.2f}"


@dataclass
class SuggestedSettlement:
    from_name: str
    to_name: str
    amount: Decimal


def calculate_group_snapshot(db, group_id: int) -> dict:
    people = {
        row["id"]: {
            "id": row["id"],
            "display_name": row["display_name"],
            "is_guest": bool(row["is_guest"]),
        }
        for row in db.execute(
            """
            SELECT DISTINCT p.id, p.display_name, p.is_guest
            FROM people p
            WHERE p.id IN (
                SELECT payer_person_id FROM expenses WHERE group_id = ?
                UNION
                SELECT person_id FROM expense_shares es
                JOIN expenses e ON e.id = es.expense_id
                WHERE e.group_id = ?
                UNION
                SELECT from_person_id FROM settlements WHERE group_id = ?
                UNION
                SELECT to_person_id FROM settlements WHERE group_id = ?
            )
            ORDER BY p.display_name
            """,
            (group_id, group_id, group_id, group_id),
        ).fetchall()
    }

    net = defaultdict(lambda: Decimal("0.00"))
    trace = defaultdict(list)

    expense_rows = db.execute(
        """
        SELECT e.id, e.occurred_on, e.description, e.base_amount, e.base_currency,
               e.original_amount, e.original_currency, e.split_type, e.notes,
               p.display_name AS payer_name, p.id AS payer_id
        FROM expenses e
        JOIN people p ON p.id = e.payer_person_id
        WHERE e.group_id = ? AND e.status = 'active'
        ORDER BY e.occurred_on, e.id
        """,
        (group_id,),
    ).fetchall()

    for expense in expense_rows:
        amount = money(expense["base_amount"])
        payer_id = expense["payer_id"]
        net[payer_id] += amount
        trace[payer_id].append(
            {
                "kind": "payment",
                "date": expense["occurred_on"],
                "description": expense["description"],
                "amount": amount,
                "currency": expense["base_currency"],
                "detail": f"Paid {format_money(amount, expense['base_currency'])}",
                "expense_id": expense["id"],
            }
        )

        share_rows = db.execute(
            """
            SELECT es.share_amount, es.share_label, es.share_input, p.id AS person_id, p.display_name
            FROM expense_shares es
            JOIN people p ON p.id = es.person_id
            WHERE es.expense_id = ?
            ORDER BY p.display_name
            """,
            (expense["id"],),
        ).fetchall()
        for share in share_rows:
            share_amount = money(share["share_amount"])
            person_id = share["person_id"]
            net[person_id] -= share_amount
            trace[person_id].append(
                {
                    "kind": "share",
                    "date": expense["occurred_on"],
                    "description": expense["description"],
                    "amount": share_amount,
                    "currency": expense["base_currency"],
                    "detail": f"Owes {format_money(share_amount, expense['base_currency'])} via {expense['split_type']}",
                    "expense_id": expense["id"],
                }
            )

    settlement_rows = db.execute(
        """
        SELECT s.id, s.occurred_on, s.base_amount, s.base_currency, s.notes,
               sender.display_name AS from_name, sender.id AS from_id,
               receiver.display_name AS to_name, receiver.id AS to_id
        FROM settlements s
        JOIN people sender ON sender.id = s.from_person_id
        JOIN people receiver ON receiver.id = s.to_person_id
        WHERE s.group_id = ? AND s.status = 'active'
        ORDER BY s.occurred_on, s.id
        """,
        (group_id,),
    ).fetchall()

    for settlement in settlement_rows:
        amount = money(settlement["base_amount"])
        net[settlement["from_id"]] += amount
        net[settlement["to_id"]] -= amount
        trace[settlement["from_id"]].append(
            {
                "kind": "settlement_sent",
                "date": settlement["occurred_on"],
                "description": f"Paid {settlement['to_name']}",
                "amount": amount,
                "currency": settlement["base_currency"],
                "detail": f"Settlement sent: {format_money(amount, settlement['base_currency'])}",
                "settlement_id": settlement["id"],
            }
        )
        trace[settlement["to_id"]].append(
            {
                "kind": "settlement_received",
                "date": settlement["occurred_on"],
                "description": f"Received from {settlement['from_name']}",
                "amount": amount,
                "currency": settlement["base_currency"],
                "detail": f"Settlement received: {format_money(amount, settlement['base_currency'])}",
                "settlement_id": settlement["id"],
            }
        )

    summary_rows = []
    for person_id, person in sorted(people.items(), key=lambda item: item[1]["display_name"]):
        balance = money(net[person_id])
        if balance > 0:
            status = "should receive"
        elif balance < 0:
            status = "owes"
        else:
            status = "settled"
        summary_rows.append(
            {
                "person_id": person_id,
                "name": person["display_name"],
                "is_guest": person["is_guest"],
                "balance": balance,
                "status": status,
                "formatted_balance": format_money(abs(balance)),
                "trace": sorted(trace[person_id], key=lambda item: (item["date"], item["description"])),
            }
        )

    return {
        "balances": summary_rows,
        "suggested_settlements": suggest_settlements(summary_rows),
    }


def suggest_settlements(balance_rows: list[dict]) -> list[SuggestedSettlement]:
    creditors = []
    debtors = []
    for row in balance_rows:
        balance = money(row["balance"])
        if balance > 0:
            creditors.append({"name": row["name"], "remaining": balance})
        elif balance < 0:
            debtors.append({"name": row["name"], "remaining": abs(balance)})

    suggestions: list[SuggestedSettlement] = []
    creditor_index = 0
    debtor_index = 0

    while creditor_index < len(creditors) and debtor_index < len(debtors):
        creditor = creditors[creditor_index]
        debtor = debtors[debtor_index]
        amount = min(creditor["remaining"], debtor["remaining"]).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
        if amount > 0:
            suggestions.append(
                SuggestedSettlement(from_name=debtor["name"], to_name=creditor["name"], amount=amount)
            )
        creditor["remaining"] = money(creditor["remaining"] - amount)
        debtor["remaining"] = money(debtor["remaining"] - amount)
        if creditor["remaining"] == Decimal("0.00"):
            creditor_index += 1
        if debtor["remaining"] == Decimal("0.00"):
            debtor_index += 1

    return suggestions

