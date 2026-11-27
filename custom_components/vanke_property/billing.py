"""账单明细聚合：把「历史账单」与「五要素」合并成逐月、逐项的完整数据。

数据来源（均已用真实账号验证）：

* ``GET api/zhuzher/bills/query``：按月的历史账单，含已缴月份，
  每个月下挂 ``bill_pay_item_list``（每条=一个费用项，有 bill_acct_item_id / bill_charge / unpaid_charge）。
* ``POST api/zhuzher/yz/five_records``：单个费用项的「五要素」，
  返回 bill_item_type（1=按面积/数量、2=按用量）、billing_duration（面积/数量或用量）、
  unit_price（分）、mpower（仪表倍率）、adjustment_charge（折扣及调整，分，负数为减免）。

注意单位：账单金额（bill_charge 等）是「分」，五要素里的 unit_price / adjustment_charge
也是「分」的字符串，统一折算成元后对外暴露。
"""
from __future__ import annotations

from typing import Any, Callable

from .api import fen, legacy_money

# 每类费用的「数量」含义与单位
QUANTITY_LABEL: dict[str, tuple[str, str]] = {
    "property": ("计费面积", "㎡"),
    "carport": ("车位面积", "㎡"),
    "water": ("用水量", "吨"),
    "sewage": ("排污量", "m³"),
    "electricity": ("用电量", "kWh"),
    "gas": ("用气量", "m³"),
    "other": ("数量", ""),
}


def pick(obj: Any, *keys: str, default: Any = None) -> Any:
    """兼容服务端 camelCase / snake_case 两种字段命名。"""
    if not isinstance(obj, dict):
        return default
    for key in keys:
        if key in obj and obj[key] not in (None, ""):
            return obj[key]
    return default


def _num(value: Any) -> float:
    """把 "91.01" / 91.01 / "" 统一成 float。"""
    if value is None or value == "":
        return 0.0
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def five_money(value: Any) -> float:
    """五要素金额字段（分，字符串）→ 元。"""
    if value in (None, "", "-"):
        return 0.0
    return round(_num(str(value).replace(",", "")) / 100, 2)


def five_key(serv_code: Any, cycle: Any, item_id: Any) -> str:
    return f"{serv_code}|{cycle}|{item_id}"


def quantity_label(category: str) -> tuple[str, str]:
    return QUANTITY_LABEL.get(category, QUANTITY_LABEL["other"])


def _merge_five(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把一个费用项的若干条五要素记录合成「数量/单价/折扣」。"""
    if not rows:
        return {
            "quantity": None,
            "quantity_label": "",
            "unit_price": None,
            "multiplier": None,
            "discount": None,
            "tiered": False,
            "billing_type": None,
        }

    billing_type = str(rows[0].get("bill_item_type") or "")
    qty = 0.0
    prices: list[float] = []
    multipliers: list[float] = []
    discount = 0.0
    for row in rows:
        qty += _num(row.get("billing_duration"))
        price_raw = row.get("unit_price")
        if price_raw not in (None, ""):
            prices.append(five_money(price_raw))
        mpower = _num(row.get("mpower")) if row.get("mpower") not in (None, "") else 1.0
        multipliers.append(mpower or 1.0)
        discount += five_money(row.get("adjustment_charge"))

    unique_prices = {round(p, 4) for p in prices}
    unit_price = prices[0] if len(unique_prices) == 1 else None
    multiplier = multipliers[0] if len({round(m, 4) for m in multipliers}) == 1 else None

    return {
        "quantity": round(qty, 4) if qty else None,
        "quantity_label": "面积" if billing_type == "1" else ("用量" if billing_type == "2" else ""),
        "unit_price": round(unit_price, 4) if unit_price is not None else None,
        "multiplier": multiplier,
        "discount": round(discount, 2),
        "tiered": len(unique_prices) > 1,
        "billing_type": billing_type or None,
        "rows": [
            {
                "quantity": _num(r.get("billing_duration")),
                "unit_price": five_money(r.get("unit_price")) if r.get("unit_price") not in (None, "") else None,
                "multiplier": _num(r.get("mpower")) if r.get("mpower") not in (None, "") else None,
                "discount": five_money(r.get("adjustment_charge")),
                "charge_type": r.get("charge_type"),
                "serv_type": r.get("serv_type"),
            }
            for r in rows
        ],
    }


def build_item(
    pay_item: dict[str, Any],
    five_rows: list[dict[str, Any]] | None,
    categorize: Callable[[str | None], str],
    cycle: str,
) -> dict[str, Any]:
    """把历史账单里的一条 bill_pay_item 变成带五要素的明细项。"""
    name = pay_item.get("acct_item_type_name") or ""
    category = categorize(name)
    amount = legacy_money(pay_item.get("bill_charge") or pay_item.get("should_pay_amount"))
    unpaid = legacy_money(pay_item.get("unpaid_charge"))
    five = _merge_five(five_rows or [])
    qty_label, qty_unit = quantity_label(category)
    return {
        "cycle": cycle,
        "name": name,
        "category": category,
        "amount": round(amount, 2),
        "unpaid": round(unpaid, 2),
        "paid": round(max(amount - unpaid, 0.0), 2),
        "status": pay_item.get("status_desc") or ("已完成" if unpaid <= 0 else "待缴费"),
        "quantity": five["quantity"],
        "quantity_label": five["quantity_label"] or qty_label,
        "quantity_unit": qty_unit,
        "unit_price": five["unit_price"],
        "multiplier": five["multiplier"],
        "discount": 0.0 if five["discount"] is None else five["discount"],
        "tiered": five["tiered"],
        "billing_type": five["billing_type"],
        "five_rows": five.get("rows") or [],
        "serv_code": pay_item.get("serv_code"),
        "bill_acct_item_id": pay_item.get("bill_acct_item_id"),
        "acct_type_name": pay_item.get("acct_type_name"),
        "has_detail": bool(five_rows),
    }


def build_months(
    payload: dict[str, Any],
    five_map: dict[str, list[dict[str, Any]]],
    categorize: Callable[[str | None], str],
) -> list[dict[str, Any]]:
    """历史账单报文 → 逐月列表（新→旧）。"""
    months: list[dict[str, Any]] = []
    for cycle_block in payload.get("bill_list") or []:
        cycle = str(cycle_block.get("billing_cycle_id") or "")
        if not cycle:
            continue
        items = []
        for pay_item in cycle_block.get("bill_pay_item_list") or []:
            key = five_key(pay_item.get("serv_code"), cycle, pay_item.get("bill_acct_item_id"))
            items.append(build_item(pay_item, five_map.get(key), categorize, cycle))

        total = round(sum(i["amount"] for i in items), 2)
        unpaid = round(sum(i["unpaid"] for i in items), 2)
        months.append(
            {
                "cycle": cycle,
                "total": total,
                "unpaid": unpaid,
                "paid": round(max(total - unpaid, 0.0), 2),
                "items": items,
                "detail_complete": all(i["has_detail"] or not i["name"] for i in items),
            }
        )

    months.sort(key=lambda m: m["cycle"], reverse=True)
    return months


def build_categories(months: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把逐月明细按费用类别汇总：本期（最新账期）单价/面积/折扣 + 历史逐月。"""
    cats: dict[str, dict[str, Any]] = {}
    for month in months:
        for item in month["items"]:
            cat = item["category"]
            slot = cats.setdefault(
                cat,
                {
                    "label": item["name"] or cat,
                    "names": [],
                    "unpaid": 0.0,
                    "amount": 0.0,
                    "quantity": None,
                    "quantity_label": item["quantity_label"],
                    "unit": item["quantity_unit"],
                    "unit_price": None,
                    "discount": 0.0,
                    "tiered": False,
                    "cycle": month["cycle"],
                    "items": [],
                    "months": [],
                    "total_all": 0.0,
                },
            )
            if item["name"] and item["name"] not in slot["names"]:
                slot["names"].append(item["name"])
            slot["unpaid"] += item["unpaid"]
            slot["total_all"] += item["amount"]

            if month["cycle"] != slot["cycle"]:
                continue  # 只把最新账期算进「本期」字段
            slot["amount"] += item["amount"]
            slot["discount"] += item["discount"]
            if item["quantity"] is not None:
                slot["quantity"] = round((slot["quantity"] or 0.0) + item["quantity"], 4)
            if item["unit_price"] is not None and not item["tiered"]:
                if slot["unit_price"] is None:
                    slot["unit_price"] = item["unit_price"]
                elif abs(slot["unit_price"] - item["unit_price"]) > 1e-6:
                    slot["tiered"] = True
            elif item["tiered"]:
                slot["tiered"] = True
            slot["items"].append(item)

    # 逐月金额（含历史），用于「每个月都记录」的属性
    for cat, slot in cats.items():
        for month in months:
            hit = [i for i in month["items"] if i["category"] == cat]
            if not hit:
                continue
            slot["months"].append(
                {
                    "cycle": month["cycle"],
                    "amount": round(sum(i["amount"] for i in hit), 2),
                    "unpaid": round(sum(i["unpaid"] for i in hit), 2),
                    "quantity": round(sum(i["quantity"] or 0 for i in hit), 4) or None,
                    "unit_price": next((i["unit_price"] for i in hit if i["unit_price"] is not None), None),
                    "discount": round(sum(i["discount"] for i in hit), 2),
                    "items": [i["name"] for i in hit],
                    "status": "待缴费" if any(i["unpaid"] > 0 for i in hit) else "已完成",
                }
            )
        slot["months"].sort(key=lambda m: m["cycle"], reverse=True)
        slot["amount"] = round(slot["amount"], 2)
        slot["unpaid"] = round(slot["unpaid"], 2)
        slot["total_all"] = round(slot["total_all"], 2)
        slot["discount"] = round(slot["discount"], 2)
    return cats
