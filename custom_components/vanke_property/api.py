"""万科物业（住这儿）私有接口客户端 —— 只读数据采集版。

接口来自对 com.vanke.activity 6.0.46 的反编译，详见 docs/万科物业APK接口分析.md。
可查询：用户 / 房产 / 车位 / 汇总账单 / 账期账单 / 单月明细 / 历史账单 /
未缴订单 / 预存账户 / 预存流水 / 账户余额。

不含任何下单、支付、取消订单调用。
所有金额单位为「分」，对外统一转「元」。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import uuid
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    API_VERSION,
    APP_VERSION,
    AUTH_BASE_URL,
    BASE_URL,
    CLIENT_ID,
    CLIENT_SECRET,
    PATH_BALANCE_BILL,
    PATH_BILL_DETAIL,
    PATH_BILL_PERIOD,
    PATH_BILL_QUERY,
    PATH_BILL_TOTAL,
    PATH_BILL_UNPAID,
    PATH_CARPORT_BILLS_QUERY,
    PATH_CARPORT_BILLS_UNPAID,
    PATH_CARPORTS,
    PATH_FIVE_RECORDS,
    PATH_HOUSE_UNPAID,
    PATH_HOUSES,
    PATH_PREPAY_ACCOUNT,
    PATH_PREPAY_BILLS,
    PATH_REGISTERED,
    PATH_SIX_LOGIN,
    PATH_SIX_REFRESH,
    PATH_SIX_SMS_CODE,
    PATH_SIX_USER_INFO,
    PATH_UNPAID_ORDERS,
    PATH_USER_DETAIL,
    SMS_AES_IV,
    SMS_AES_KEY,
    SMS_SERVICE_LOGIN,
)

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=25)


class VankeError(Exception):
    """接口通用错误。"""


class VankeAuthError(VankeError):
    """登录态失效。"""


class VankeApiError(VankeError):
    """业务错误（code 非 0/200）。"""


def fen(value: Any) -> float:
    """分 → 元（新接口 nf/v2 用整数分）。"""
    try:
        return round(float(value) / 100, 2)
    except (TypeError, ValueError):
        return 0.0


def legacy_money(value: Any) -> float:
    """老接口（api/zhuzher/bills/*）金额兼容：字符串按元，数字按分。"""
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return round(float(value) / 100, 2)
    try:
        return round(float(str(value).replace(",", "").strip()), 2)
    except ValueError:
        return 0.0


def _as_bool(value: Any) -> bool:
    return bool(value) and value not in ("0", 0, "false", False, "False")


def encrypt_mobile(mobile: str) -> str:
    """按 App 里 CommonExtensionsKt.b() 的算法加密手机号。

    Base64( AES-256-CBC / PKCS7( utf8(mobile) ) )，
    key/iv 为 App 内硬编码常量（见 const.SMS_AES_KEY / SMS_AES_IV）。
    """
    raw = mobile.encode("utf-8")
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    cipher = Cipher(
        algorithms.AES(SMS_AES_KEY.encode("utf-8")),
        modes.CBC(SMS_AES_IV.encode("utf-8")),
    )
    encryptor = cipher.encryptor()
    return base64.b64encode(encryptor.update(raw) + encryptor.finalize()).decode("ascii")


class VankeClient:
    """一个账号对应一个客户端实例。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        mobile: str,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        device_id: str | None = None,
        token_expires_at: float = 0.0,
    ) -> None:
        self._session = session
        self.mobile = mobile
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.token_expires_at = token_expires_at
        self.device_id = device_id or str(uuid.uuid4())
        self.user_id: str | None = None
        self.project_code: str | None = None

    # ------------------------------------------------------------------ 基础
    def _headers(
        self,
        *,
        auth: bool = True,
        project_code: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = {
            "X-Device-ID": self.device_id,
            "X-Timestamp": str(int(time.time() * 1000)),
            "X-Version": APP_VERSION,
            "X-Platform": "Android",
            "X-API-Version": API_VERSION,
            "User-Agent": f"Zhuzher-Android-{APP_VERSION}-HA",
            "Accept": "application/json",
        }
        if auth and self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        project = project_code or self.project_code
        if project:
            headers["Zhuzher-Project-Code"] = project
        if extra:
            headers.update(extra)
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth: bool = True,
        project_code: str | None = None,
        extra_headers: dict[str, str] | None = None,
        base: str | None = None,
    ) -> Any:
        url = (base or BASE_URL) + path
        headers = self._headers(auth=auth, project_code=project_code, extra=extra_headers)
        try:
            async with self._session.request(
                method, url, params=params, json=json_body, headers=headers, timeout=TIMEOUT
            ) as resp:
                if resp.status in (401, 403):
                    raise VankeAuthError(f"HTTP {resp.status} on {path}")
                text = await resp.text()
                if resp.status >= 500:
                    raise VankeError(f"HTTP {resp.status} on {path}")
                try:
                    payload = json.loads(text)
                except ValueError as err:
                    raise VankeError(f"响应非 JSON: {text[:120]}") from err
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise VankeError(f"网络错误: {err}") from err

        if not isinstance(payload, dict):
            raise VankeError("响应格式异常")

        code = payload.get("code", payload.get("errorCode"))
        if code in (0, 200, "0", "200", None):
            return payload.get("data", payload.get("result"))
        message = payload.get("message") or payload.get("msg") or "未知错误"
        if code in (401, "401", 400401):
            raise VankeAuthError(str(message))
        raise VankeApiError(f"[{code}] {message}")

    # ------------------------------------------------------------------ 登录
    async def async_refresh(self) -> dict[str, Any]:
        """用 refresh_token 换新 token（新版 auth/v3 接口，camelCase 参数）。"""
        if not self.refresh_token:
            raise VankeAuthError("没有 refresh_token，需要重新用短信验证码登录")
        body = {
            "clientKey": CLIENT_ID,
            "clientSecret": CLIENT_SECRET,
            "grantType": "refresh_token",
            "refreshToken": self.refresh_token,
        }
        data = await self._request(
            "POST",
            PATH_SIX_REFRESH,
            json_body=body,
            auth=False,
            base=AUTH_BASE_URL,
        )
        self._apply_token(data)
        return data

    def _apply_token(self, data: Any) -> None:
        """解析 token；新版 TokenData(camelCase) 与老 UserToken(snake_case) 都兼容。"""
        if not isinstance(data, dict):
            raise VankeAuthError("登录响应格式异常")
        access = data.get("accessToken") or data.get("access_token")
        if not access:
            raise VankeAuthError("登录响应缺少 access_token")
        self.access_token = access
        self.refresh_token = (
            data.get("refreshToken") or data.get("refresh_token") or self.refresh_token
        )
        user_id = data.get("userID") or data.get("user_id")
        if user_id:
            self.user_id = str(user_id)

        # 服务端可能返回时间戳（秒/毫秒）或有效期秒数，统一折算成到期时间戳
        expires = data.get("expires") or data.get("expiresIn") or data.get("expires_in")
        try:
            value = float(expires)
        except (TypeError, ValueError):
            return
        if not value:
            return
        if value > 1e12:  # 毫秒时间戳
            self.token_expires_at = value / 1000
        elif value > 1e9:  # 秒时间戳
            self.token_expires_at = value
        else:  # 有效期秒数
            self.token_expires_at = time.time() + value

    async def async_send_sms(self, service: str = SMS_SERVICE_LOGIN) -> None:
        """发送短信验证码。

        App 新版登录页（six/activity/login/CodeFragment → LoginViewModel.w）：
        POST linksail/api/captcha/sms/code，body {"mobile": AES(手机号), "service": "login_user"}。
        实测明文手机号会被拒（400 手机号码格式错误），因此只提交密文。
        """
        await self._request(
            "POST",
            PATH_SIX_SMS_CODE,
            json_body={"mobile": encrypt_mobile(self.mobile), "service": service},
            auth=False,
            base=AUTH_BASE_URL,
        )

    async def async_login_by_code(self, code: str) -> dict[str, Any]:
        """短信验证码登录。

        POST linksail/api/mobile/login，body {"mobile": AES(手机号), "captcha": 验证码}。
        验证码错误时服务端返回 code=500「验证码错误」，直接抛出交给上层提示。
        """
        data = await self._request(
            "POST",
            PATH_SIX_LOGIN,
            json_body={"mobile": encrypt_mobile(self.mobile), "captcha": code},
            auth=False,
            base=AUTH_BASE_URL,
        )
        self._apply_token(data)
        return data

    async def async_user_info(self) -> dict[str, Any]:
        """新版账号信息（GET linksail/api/account/info），用于登录后核对身份。"""
        data = await self._request("GET", PATH_SIX_USER_INFO, base=AUTH_BASE_URL)
        return data or {}

    async def async_is_registered(self) -> bool:
        data = await self._request(
            "POST", PATH_REGISTERED, json_body={"mobile": self.mobile}, auth=False
        )
        if isinstance(data, dict):
            return _as_bool(data.get("registered", data.get("is_registered")))
        return _as_bool(data)

    # --------------------------------------------------------------- 用户信息
    async def async_user_detail(self) -> dict[str, Any]:
        data = await self._request("GET", PATH_USER_DETAIL)
        if isinstance(data, dict):
            if data.get("id") is not None:
                self.user_id = str(data["id"])
            if data.get("mainProjectCode"):
                self.project_code = data["mainProjectCode"]
        return data or {}

    async def async_houses(self) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            PATH_HOUSES,
            params={"includeApplication": 1, "includeFollower": 1, "includeProfile": 1},
        )
        return data or []

    async def async_carports(self) -> list[dict[str, Any]]:
        data = await self._request("GET", PATH_CARPORTS)
        return data or []

    # ------------------------------------------------------------------ 账单
    async def async_bill_total(
        self, project_code: str, serv_code: str, end_month: str
    ) -> list[dict[str, Any]]:
        """汇总账单：该房产当前所有未结费用项（物业费/水电/车位…）。"""
        data = await self._request(
            "POST",
            PATH_BILL_TOTAL,
            project_code=project_code,
            json_body={
                "project_code": project_code,
                "serv_code": serv_code,
                "qry_type": "1",
                "qry_charge_type": "0",
                "bill_end_month": end_month,
            },
        )
        payload = data or {}
        if isinstance(payload, dict):
            # 实测返回的是 charge_list（无未缴时为空数组），不是 bill_list
            return payload.get("charge_list") or payload.get("bill_list") or []
        return []

    async def async_bill_period(
        self,
        project_code: str,
        serv_code: str,
        start_month: str,
        end_month: str,
        qry_charge_type: str = "0",
    ) -> list[dict[str, Any]]:
        data = await self._request(
            "POST",
            PATH_BILL_PERIOD,
            project_code=project_code,
            json_body={
                "project_code": project_code,
                "serv_code": serv_code,
                "qry_type": "1",
                "qry_charge_type": qry_charge_type,
                "qry_bill_type": "1",
                "bill_start_month": start_month,
                "bill_end_month": end_month,
            },
        )
        return (data or {}).get("bill_list") or []

    async def async_bill_detail(
        self, project_code: str, serv_code: str, month: str, charge_type: str = "0"
    ) -> list[dict[str, Any]]:
        data = await self._request(
            "POST",
            PATH_BILL_DETAIL,
            project_code=project_code,
            json_body={
                "project_code": project_code,
                "serv_code": serv_code,
                "qry_type": "1",
                "qry_charge_type": charge_type,
                "qry_bill_type": "1",
                "bill_start_month": month,
                "bill_end_month": month,
            },
        )
        payload = data or {}
        if isinstance(payload, dict):
            # 实测返回的是 bill_item_list（每个元素=一个费用项）
            return payload.get("bill_item_list") or payload.get("bill_list") or []
        return []

    async def async_bill_history(
        self, project_code: str, serv_code: str, start_date: str, end_date: str
    ) -> dict[str, Any]:
        """历史账单（含已缴），按账期 + 费用项。

        start_date/end_date 形如 yyyyMM。
        """
        data = await self._request(
            "GET",
            PATH_BILL_QUERY,
            params={
                "project_code": project_code,
                "serv_code": serv_code,
                "start_date": start_date,
                "end_date": end_date,
            },
            project_code=project_code,
        )
        return data or {}

    async def async_bill_unpaid_legacy(
        self, project_code: str, serv_code: str, end_month: str
    ) -> dict[str, Any]:
        data = await self._request(
            "GET",
            PATH_BILL_UNPAID,
            params={
                "project_code": project_code,
                "serv_code": serv_code,
                "end_date": end_month,
            },
            project_code=project_code,
        )
        return data or {}

    async def async_unpaid_orders(
        self,
        *,
        serv_code: str | None = None,
        bill_type: str = "0",
        serv_type: str | None = None,
        project_code: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"bill_type": bill_type}
        if serv_code:
            params["serv_code"] = serv_code
        if serv_type:
            params["serv_type"] = serv_type
        data = await self._request(
            "GET", PATH_UNPAID_ORDERS, params=params, project_code=project_code
        )
        return (data or {}).get("order_list") or []

    async def async_house_unpaid_orders(
        self, serv_code: str, project_code: str
    ) -> dict[str, Any]:
        data = await self._request(
            "GET",
            PATH_HOUSE_UNPAID,
            params={"bill_type": "0", "serv_code": serv_code},
            project_code=project_code,
        )
        return data or {}

    async def async_carport_bills(
        self, project_code: str, parking_code: str, start: str, end: str
    ) -> list[dict[str, Any]]:
        """车位账单：按账期区间查询。

        App 里 CarportAllBillActivity.P() 只传四个参数：
        project_code / parking_code / start_date / end_date（yyyyMM），
        不能先查 unpaid（无欠费时它返回空数组，会把整段历史吞掉）。
        """
        data = await self._request(
            "GET",
            PATH_CARPORT_BILLS_QUERY,
            params={
                "project_code": project_code,
                "parking_code": parking_code,
                "start_date": start,
                "end_date": end,
            },
            project_code=project_code,
        )
        if isinstance(data, list):
            return data
        return (data or {}).get("bill_list") or []

    # ------------------------------------------------------ 车位账单（nf 体系）
    async def async_carport_period(
        self, project_code: str, parking_code: str, start: str, end: str
    ) -> list[dict[str, Any]]:
        """车位账期汇总：nf/v2/bill/period_bill，qry_type=2。

        实测 App 车位首页（CarportFragment）与欠费页（CarportUnpaidBillActivity）
        都用这套物业账单接口，serv_code 传停车位编号、qry_type=2，
        qry_bill_type=1 必填，否则 400「请求参数错误」。
        """
        data = await self._request(
            "POST",
            PATH_BILL_PERIOD,
            json_body={
                "project_code": project_code,
                "serv_code": parking_code,
                "qry_type": "2",
                "qry_charge_type": "0",
                "bill_start_month": start,
                "bill_end_month": end,
                "qry_bill_type": "1",
            },
            project_code=project_code,
        )
        return (data or {}).get("bill_list") or []

    async def async_carport_detail(
        self, project_code: str, parking_code: str, cycle: str
    ) -> list[dict[str, Any]]:
        """车位单账期明细：nf/v2/bill/detail_bill，qry_type=2，起止账期必须同月。"""
        data = await self._request(
            "POST",
            PATH_BILL_DETAIL,
            json_body={
                "project_code": project_code,
                "serv_code": parking_code,
                "qry_type": "2",
                "qry_charge_type": "0",
                "bill_start_month": cycle,
                "bill_end_month": cycle,
                "qry_bill_type": "1",
            },
            project_code=project_code,
        )
        return (data or {}).get("bill_item_list") or []

    # -------------------------------------------------------------- 预存 / 余额
    async def async_prepay_account(self) -> dict[str, Any]:
        data = await self._request("GET", PATH_PREPAY_ACCOUNT)
        return data or {}

    async def async_prepay_bills(self, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        data = await self._request(
            "GET", PATH_PREPAY_BILLS, params={"page": page, "per_page": per_page}
        )
        return data or {}

    # -------------------------------------------------------------- 费用明细（五要素）
    async def async_five_records(
        self,
        project_code: str,
        serv_code: str,
        billing_cycle_id: str,
        bill_acct_item_id: Any,
    ) -> list[dict[str, Any]]:
        """单条费用项的「五要素」明细：面积/用量、单价、折扣及调整、本期金额。

        App 里点账单条目弹的明细气泡就是它（PropertyMonthBillsV2Activity.g0）。
        返回 FiveRecord[]，字段：bill_item_type(1=按面积/数量,2=按用量)、
        billing_duration(面积/数量 或 用量(含倍率))、unit_price、adjustment_charge。
        """
        body = {
            "project_code": project_code,
            "serv_code": serv_code,
            "billing_cycle_id": billing_cycle_id,
            "bill_acct_item_id": bill_acct_item_id,
        }
        last: VankeError | None = None
        for base in (BASE_URL, AUTH_BASE_URL):
            try:
                data = await self._request(
                    "POST",
                    PATH_FIVE_RECORDS,
                    json_body=body,
                    project_code=project_code,
                    base=base,
                )
            except VankeError as err:
                last = err
                continue
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and isinstance(data.get("five_record_list"), list):
                return data["five_record_list"]
            return []
        if last:
            raise last
        return []

    async def async_balance(self, project_code: str, serv_code: str) -> dict[str, Any]:
        data = await self._request(
            "GET",
            PATH_BALANCE_BILL,
            params={"project_code": project_code, "serv_code": serv_code, "qry_type": 1},
            project_code=project_code,
        )
        return data or {}
