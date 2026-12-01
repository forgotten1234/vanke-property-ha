"""数据协调器：轮询房产、车位、账单（逐月 + 五要素明细）与预存账户。

聚合结果供实体直接消费，结构见 ``_fetch_house`` 的返回值。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import billing
from .api import (
    VankeApiError,
    VankeAuthError,
    VankeClient,
    VankeError,
    fen,
    legacy_money,
)
from .const import (
    BILL_CATEGORIES,
    CONF_EXCLUDE_CARPORTS,
    DEFAULT_EXCLUDE_CARPORTS,
    DEFAULT_HISTORY_MONTHS,
    DEFAULT_PARKING_AREA,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

CATEGORY_ORDER = ("carport", "sewage", "water", "electricity", "gas", "property", "other")


def _parse_codes(raw: str | None) -> set[str]:
    """把逗号 / 空格 / 换行分隔的车位编号拆成集合。"""
    if not raw:
        return set()
    return {code.strip() for code in re.split(r"[,\s]+", raw) if code.strip()}


def categorize(item_name: str | None) -> str:
    """把 acct_item_type_name 归并成固定类别（先匹配车位，避免「车位管理费」被算进物业费）。"""
    name = (item_name or "").strip()
    if not name:
        return "other"
    for key in CATEGORY_ORDER:
        label, keywords = BILL_CATEGORIES[key]
        if not keywords:
            continue
        if any(kw in name for kw in keywords):
            return key
    return "other"


def _int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _to_fen(value: Any) -> int:
    """账单金额字段（分）→ int；兼容 "8000" / 8000 / ""。"""
    if value in (None, ""):
        return 0
    try:
        return int(round(float(str(value).replace(",", "").strip())))
    except (TypeError, ValueError):
        return 0


def months_back_start(count: int, now: datetime | None = None) -> str:
    """返回 count 个月前的账期（yyyyMM），含当月。"""
    now = now or datetime.now()
    year, month = now.year, now.month
    month -= max(count - 1, 0)
    while month <= 0:
        month += 12
        year -= 1
    return f"{year}{month:02d}"


def month_windows(count: int, now: datetime | None = None, size: int = 12) -> list[tuple[str, str]]:
    """把 count 个月拆成若干个 size 个月的窗口（服务端单次最多 12 个月）。"""
    start = months_back_start(count, now)
    end = (now or datetime.now()).strftime("%Y%m")
    windows: list[tuple[str, str]] = []
    cursor = start
    while cursor <= end:
        year, month = int(cursor[:4]), int(cursor[4:])
        month += size - 1
        while month > 12:
            month -= 12
            year += 1
        window_end = f"{year}{month:02d}"
        if window_end > end:
            window_end = end
        windows.append((cursor, window_end))
        if window_end >= end:
            break
        month += 1
        if month > 12:
            month -= 12
            year += 1
        cursor = f"{year}{month:02d}"
    return windows


def _empty_cat() -> dict[str, Any]:
    return {"charge": 0.0, "total": 0.0, "bill": 0.0, "paid": 0.0, "items": [], "cycles": set()}


def summarize_charge_list(charges: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总 total_bill 的 charge_list（当前未结）。字段名各接口不一，做兼容。"""
    cats: dict[str, dict[str, Any]] = {}
    total_charge = payable = bill_charge = paid = 0

    for bill in charges:
        total_charge += _int(bill.get("total_charge") or bill.get("bill_charge"))
        payable += _int(bill.get("charge") or bill.get("unpaid_charge") or bill.get("bill_charge"))
        bill_charge += _int(bill.get("bill_charge"))
        paid += _int(bill.get("paid_amount"))

        cat = categorize(bill.get("acct_item_type_name") or bill.get("acct_type_name"))
        slot = cats.setdefault(cat, _empty_cat())
        slot["charge"] += fen(bill.get("charge") or bill.get("unpaid_charge") or bill.get("bill_charge"))
        slot["total"] += fen(bill.get("total_charge") or bill.get("bill_charge"))
        slot["bill"] += fen(bill.get("bill_charge"))
        slot["paid"] += fen(bill.get("paid_amount"))
        label = bill.get("acct_item_type_name") or BILL_CATEGORIES[cat][0]
        if label not in slot["items"]:
            slot["items"].append(label)
        if bill.get("billing_cycle_id"):
            slot["cycles"].add(str(bill["billing_cycle_id"]))

    for slot in cats.values():
        slot["cycles"] = sorted(slot["cycles"])

    return {
        "total_charge": round(fen(total_charge), 2),
        "payable": round(fen(payable), 2),
        "frozen": round(max(fen(total_charge) - fen(payable), 0.0), 2),
        "bill_charge": round(fen(bill_charge), 2),
        "paid": round(fen(paid), 2),
        "categories": cats,
        "count": len(charges),
    }


class VankeCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """一个集成条目（一个账号）对应一个协调器。"""

    def __init__(
        self,
        hass: HomeAssistant,
        client: VankeClient,
        *,
        scan_interval: int = DEFAULT_SCAN_INTERVAL,
        track_carport: bool = True,
        history_months: int = DEFAULT_HISTORY_MONTHS,
        parking_area: float = DEFAULT_PARKING_AREA,
        exclude_carports: str = DEFAULT_EXCLUDE_CARPORTS,
        name: str = DOMAIN,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=name,
            update_interval=timedelta(minutes=scan_interval),
        )
        self.client = client
        self.track_carport = track_carport
        self.history_months = max(int(history_months or DEFAULT_HISTORY_MONTHS), 1)
        self.parking_area = max(float(parking_area or 0.0), 0.0)
        self.exclude_carports = _parse_codes(exclude_carports)
        self._last_token_refresh = 0.0
        self._five_cache: dict[str, list[dict[str, Any]]] = {}
        self._carport_detail_cache: dict[str, list[dict[str, Any]]] = {}
        self._five_lock = asyncio.Semaphore(4)

    async def _ensure_auth(self) -> None:
        if not self.client.access_token:
            # 短信登录拿到的 token 已过期且没有 refresh_token，只能让用户重新认证
            raise ConfigEntryAuthFailed("登录状态已失效，请用短信验证码重新登录")

        expires_at = self.client.token_expires_at
        overdue = bool(expires_at) and time.time() > expires_at - 86400
        stale = self._last_token_refresh == 0.0 or time.time() - self._last_token_refresh > 3 * 86400
        if overdue or stale:
            try:
                await self.client.async_refresh()
                self._last_token_refresh = time.time()
            except (VankeAuthError, VankeError):
                if overdue:
                    raise ConfigEntryAuthFailed("refresh_token 已失效，请重新登录")

    # -------------------------------------------------------------- 五要素缓存
    async def _five(
        self,
        project_code: str,
        serv_code: str,
        cycle: str,
        item_id: Any,
        *,
        refresh: bool,
    ) -> list[dict[str, Any]]:
        key = billing.five_key(serv_code, cycle, item_id)
        if not refresh and key in self._five_cache:
            return self._five_cache[key]
        async with self._five_lock:
            try:
                rows = await self.client.async_five_records(
                    project_code, serv_code, cycle, item_id
                )
            except VankeError as err:
                _LOGGER.debug("五要素 %s/%s 获取失败: %s", serv_code, cycle, err)
                return self._five_cache.get(key, [])
            self._five_cache[key] = rows
            return rows

    async def _attach_five(
        self,
        project_code: str,
        months_raw: list[dict[str, Any]],
        *,
        recent: set[str],
    ) -> dict[str, list[dict[str, Any]]]:
        """给历史账单每个费用项补齐五要素（面积/用量、单价、折扣）。

        最近 2 个账期每次都刷新，其余账期命中缓存（首次全量拉取）。
        """
        tasks: list[Any] = []
        keys: list[str] = []
        for block in months_raw:
            cycle = str(block.get("billing_cycle_id") or "")
            for pay_item in block.get("bill_pay_item_list") or []:
                serv = pay_item.get("serv_code")
                item_id = pay_item.get("bill_acct_item_id")
                if not serv or item_id in (None, ""):
                    continue
                tasks.append(
                    self._five(
                        project_code, str(serv), cycle, item_id, refresh=cycle in recent
                    )
                )
                keys.append(billing.five_key(serv, cycle, item_id))

        if not tasks:
            return {}
        results = await asyncio.gather(*tasks, return_exceptions=True)
        five_map: dict[str, list[dict[str, Any]]] = {}
        for key, rows in zip(keys, results):
            five_map[key] = rows if isinstance(rows, list) else []
        return five_map

    # ------------------------------------------------------------------ 房产
    async def _fetch_house(self, house: dict[str, Any]) -> dict[str, Any]:
        code = str(billing.pick(house, "code", "serv_code", default="") or "")
        project_code = str(
            billing.pick(
                house, "projectCode", "project_code", default=self.client.project_code
            )
            or ""
        )
        now = datetime.now()
        end_month = now.strftime("%Y%m")
        start_month = months_back_start(self.history_months, now)

        charges: list[dict[str, Any]] = []
        history_raw: dict[str, Any] = {}
        months: list[dict[str, Any]] = []
        orders: list[dict[str, Any]] = []
        balance = 0.0

        if code:
            try:
                charges = await self.client.async_bill_total(project_code, code, end_month)
            except VankeError as err:
                _LOGGER.debug("房产 %s 汇总账单失败: %s", code, err)
            try:
                history_raw = await self.client.async_bill_history(
                    project_code, code, start_month, end_month
                )
            except VankeError as err:
                _LOGGER.debug("房产 %s 历史账单失败: %s", code, err)

            raw_months = list(history_raw.get("bill_list") or [])
            cycles = sorted(str(m.get("billing_cycle_id") or "") for m in raw_months)
            recent = set(cycles[-2:]) if cycles else set()
            five_map = await self._attach_five(project_code, raw_months, recent=recent)
            months = billing.build_months(history_raw, five_map, categorize)

            try:
                orders = await self.client.async_unpaid_orders(
                    serv_code=code, serv_type="1", project_code=project_code
                )
            except VankeError:
                orders = []
            try:
                bal = await self.client.async_balance(project_code, code)
                balance = round(
                    sum(fen(item.get("balance")) for item in (bal.get("balance_list") or [])), 2
                )
            except VankeError:
                balance = 0.0

        categories = billing.build_categories(months)
        unpaid_sum = round(sum(m["unpaid"] for m in months), 2)
        charge_summary = summarize_charge_list(charges)
        total_unpaid = charge_summary["total_charge"] or unpaid_sum
        payable = charge_summary["payable"] or unpaid_sum
        # 未缴金额以 total_bill 为准（历史账单里已缴月份 unpaid 都是 0）
        for cat, slot in charge_summary["categories"].items():
            if cat in categories:
                categories[cat]["unpaid"] = round(slot["charge"], 2)

        latest = months[0] if months else {"cycle": "", "total": 0.0, "unpaid": 0.0, "items": []}
        year = now.strftime("%Y")
        year_months = [m for m in months if m["cycle"].startswith(year)]
        unpaid_cycles = {m["cycle"] for m in months if m["unpaid"] > 0}

        return {
            "kind": "house",
            "code": code,
            "project_code": project_code,
            "project_name": billing.pick(house, "projectName", "project_name", default="") or "",
            "city_name": billing.pick(house, "cityName", "city_name", default="") or "",
            "building_code": billing.pick(house, "buildingCode", "building_code", default="") or "",
            "building_name": billing.pick(house, "buildingName", "building_name", default="") or "",
            "unit": billing.pick(house, "unit", default="") or "",
            "name": billing.pick(house, "name", default=code) or code,
            "readable_name": _readable_house_name(house, code),
            "identity": billing.pick(house, "identity"),
            "is_main": bool(billing.pick(house, "isMain", "is_main", default=False)),
            "owner_cust_name": history_raw.get("owner_cust_name"),
            "bill_list": charges,
            "months": months,
            "latest": latest,
            "categories": categories,
            "history": {
                "charge_year": round(sum(m["total"] for m in year_months), 2),
                "paid_year": round(sum(m["paid"] for m in year_months), 2),
                "unpaid_total": total_unpaid,
                "cycles": [m["cycle"] for m in months],
                "year": year,
                "raw": history_raw,
            },
            "orders": orders,
            "balance": balance,
            "total_charge": total_unpaid,
            "payable": payable,
            "frozen": round(max(total_unpaid - payable, 0.0), 2),
            "unpaid_cycles": len(unpaid_cycles),
            "cycle_count": len(months),
        }

    # ------------------------------------------------------------------ 车位
    async def _fetch_carport(self, carport: dict[str, Any]) -> dict[str, Any]:
        parking_code = str(
            billing.pick(carport, "parkingCode", "parking_code", default="") or ""
        )
        project_code = str(
            billing.pick(carport, "projectCode", "project_code", default=self.client.project_code)
            or ""
        )
        now = datetime.now()
        months: list[dict[str, Any]] = []
        raw_bills: list[dict[str, Any]] = []
        supported = True
        note = ""

        if parking_code:
            # 车位账单走物业账单那套 nf 接口：period_bill(qry_type=2) 拿账期，
            # detail_bill(qry_type=2, 单月) 拿明细项，five_records 拿面积/单价/折扣。
            periods: dict[str, dict[str, Any]] = {}
            try:
                for start, end in month_windows(self.history_months, now):
                    for block in await self.client.async_carport_period(
                        project_code, parking_code, start, end
                    ):
                        cycle = str(block.get("billing_cycle_id") or "")
                        if cycle:
                            periods[cycle] = block
            except (VankeAuthError, VankeApiError, VankeError) as err:
                supported = False
                note = f"车位账单查询失败：{err}"
                _LOGGER.debug("车位 %s 账期查询失败: %s", parking_code, err)

            for cycle in sorted(periods, reverse=True):
                period = periods[cycle]
                cache_key = f"{parking_code}|{cycle}"
                items = self._carport_detail_cache.get(cache_key)
                if items is None:
                    try:
                        items = await self.client.async_carport_detail(
                            project_code, parking_code, cycle
                        )
                    except VankeError as err:
                        _LOGGER.debug("车位 %s %s 明细失败: %s", parking_code, cycle, err)
                        items = []
                    self._carport_detail_cache[cache_key] = items

                amount_fen = _to_fen(period.get("bill_charge"))
                unpaid_fen = _to_fen(period.get("unpaid_amount", period.get("unpaid_charge")))
                total_fen = sum(_to_fen(i.get("bill_charge")) for i in items) or amount_fen
                pay_items: list[dict[str, Any]] = []
                for item in items:
                    row = dict(item)
                    if unpaid_fen and total_fen:
                        row["unpaid_charge"] = int(
                            round(_to_fen(item.get("bill_charge")) * unpaid_fen / total_fen)
                        )
                    else:
                        row["unpaid_charge"] = 0
                    pay_items.append(row)
                if not pay_items:
                    # 明细接口没返回时用账期汇总兜底，保证金额与逐月记录不断档
                    pay_items = [
                        {
                            "acct_item_type_name": "车位管理费",
                            "acct_type_name": "车位费",
                            "serv_code": parking_code,
                            "bill_charge": amount_fen,
                            "unpaid_charge": unpaid_fen,
                        }
                    ]
                raw_bills.append(
                    {"billing_cycle_id": cycle, "bill_pay_item_list": pay_items}
                )

            if not raw_bills:
                note = note or "车位账单接口未返回任何账期（该车位暂无账单）"
            else:
                cycles = sorted(str(m.get("billing_cycle_id") or "") for m in raw_bills)
                recent = set(cycles)  # 车位账期通常不多，全部补齐面积/单价/折扣
                five_map = await self._attach_five(project_code, raw_bills, recent=recent)
                months = billing.build_months({"bill_list": raw_bills}, five_map, categorize)

        categories = billing.build_categories(months)
        latest = months[0] if months else {"cycle": "", "total": 0.0, "unpaid": 0.0, "items": []}
        total_unpaid = round(sum(m["unpaid"] for m in months), 2)
        return {
            "kind": "carport",
            "parking_code": parking_code,
            "parking_name": billing.pick(carport, "parkingName", "parking_name", default=parking_code)
            or parking_code,
            "project_code": project_code,
            "project_name": billing.pick(carport, "projectName", "project_name", default="") or "",
            "is_auto_pay": bool(billing.pick(carport, "isAutoPay", "is_auto_pay", default=False)),
            "status": carport.get("status"),
            "bill_list": raw_bills,
            "months": months,
            "latest": latest,
            "categories": categories,
            "supported": supported,
            "note": note,
            "manual_area": self.parking_area,
            "total_charge": total_unpaid,
            "payable": total_unpaid,
            "frozen": 0.0,
            "unpaid_cycles": len({m["cycle"] for m in months if m["unpaid"] > 0}),
            "cycle_count": len(months),
        }

    # --------------------------------------------------------------- 主更新
    async def _async_update_data(self) -> dict[str, Any]:
        await self._ensure_auth()

        try:
            user = await self.client.async_user_detail()
            houses_raw = await self.client.async_houses()
        except VankeAuthError:
            try:
                await self.client.async_refresh()
                self._last_token_refresh = time.time()
                user = await self.client.async_user_detail()
                houses_raw = await self.client.async_houses()
            except (VankeAuthError, VankeError) as err2:
                raise ConfigEntryAuthFailed(str(err2)) from err2
        except VankeError as err:
            raise UpdateFailed(str(err)) from err

        houses: list[dict[str, Any]] = []
        results = await asyncio.gather(
            *(self._fetch_house(h) for h in houses_raw if billing.pick(h, "code")),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                _LOGGER.warning("房产账单获取失败: %s", result)
                continue
            houses.append(result)

        carports: list[dict[str, Any]] = []
        if self.track_carport:
            try:
                carports_raw = await self.client.async_carports()
                if self.exclude_carports:
                    _before = len(carports_raw)
                    carports_raw = [
                        c
                        for c in carports_raw
                        if billing.pick(c, "parkingCode", "parking_code", default=None)
                        not in self.exclude_carports
                    ]
                    if _before != len(carports_raw):
                        _LOGGER.debug(
                            "已按 exclude_carports 屏蔽 %d 个车位",
                            _before - len(carports_raw),
                        )
                car_results = await asyncio.gather(
                    *(
                        self._fetch_carport(c)
                        for c in carports_raw
                        if billing.pick(c, "parkingCode", "parking_code")
                    ),
                    return_exceptions=True,
                )
                for result in car_results:
                    if isinstance(result, Exception):
                        _LOGGER.debug("车位账单获取失败: %s", result)
                        continue
                    carports.append(result)
            except VankeError as err:
                _LOGGER.debug("车位列表获取失败: %s", err)

        prepay: dict[str, Any] = {}
        prepay_bills: dict[str, Any] = {}
        try:
            prepay = await self.client.async_prepay_account()
        except VankeError as err:
            _LOGGER.debug("预存账户失败: %s", err)
        try:
            prepay_bills = await self.client.async_prepay_bills(1, 10)
        except VankeError as err:
            _LOGGER.debug("预存流水失败: %s", err)

        return {
            "user": user or {},
            "mobile": self.client.mobile,
            "houses": houses,
            "carports": carports,
            "prepay": prepay,
            "prepay_bills": prepay_bills,
            "total_unpaid": round(sum(h["total_charge"] for h in houses), 2),
            "total_payable": round(sum(h["payable"] for h in houses), 2),
            "total_balance": round(sum(h["balance"] for h in houses), 2),
            "total_carport_unpaid": round(sum(c["total_charge"] for c in carports), 2),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }


def _readable_house_name(house: dict[str, Any], code: str = "") -> str:
    parts = [
        billing.pick(house, "projectName", "project_name", default="") or "",
        billing.pick(house, "buildingName", "building_name", default="") or "",
        billing.pick(house, "unit", default="") or "",
        billing.pick(house, "name", default="") or "",
    ]
    text = " ".join(p for p in parts if p).strip()
    return text or code or str(billing.pick(house, "code", default="") or "")
