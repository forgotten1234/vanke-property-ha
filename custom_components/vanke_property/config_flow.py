"""配置流程：短信验证码登录（「住这儿」App 没有通用密码登录入口）。"""
from __future__ import annotations

import logging
import uuid
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import VankeApiError, VankeAuthError, VankeClient, VankeError
from .const import (
    CONF_DEVICE_ID,
    CONF_EXCLUDE_CARPORTS,
    CONF_HISTORY_MONTHS,
    CONF_MOBILE,
    CONF_PARKING_AREA,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_TOKEN_EXPIRES,
    CONF_TRACK_CARPORT,
    DEFAULT_EXCLUDE_CARPORTS,
    DEFAULT_HISTORY_MONTHS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_HISTORY_MONTHS,
    MIN_SCAN_INTERVAL,
    NAME,
)

_LOGGER = logging.getLogger(__name__)

CONF_CODE = "code"
CONF_RESEND = "resend"


def _sms_error(err: Exception) -> str:
    """把发码失败原因映射到翻译 key。"""
    text = str(err)
    if "700" in text:
        return "captcha_required"
    if "未注册" in text or "不存在" in text:
        return "not_registered"
    return "sms_failed"


class VankeConfigFlow(ConfigFlow, domain=DOMAIN):
    """输入手机号 → 收验证码 → 登录 → 创建条目。"""

    VERSION = 1

    def __init__(self) -> None:
        self._mobile: str = ""
        self._device_id: str = str(uuid.uuid4())
        self._scan_interval: int = DEFAULT_SCAN_INTERVAL
        self._track_carport: bool = True
        self._history_months: int = DEFAULT_HISTORY_MONTHS
        self._resent: bool = False
        self._reauth = False

    # ------------------------------------------------------------------ 入口
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._mobile = str(user_input[CONF_MOBILE]).strip().replace(" ", "")
            self._scan_interval = int(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
            self._track_carport = bool(user_input.get(CONF_TRACK_CARPORT, True))
            self._history_months = int(
                user_input.get(CONF_HISTORY_MONTHS, DEFAULT_HISTORY_MONTHS)
            )

            client = self._client()
            try:
                await client.async_send_sms()
            except VankeApiError as err:
                _LOGGER.debug("发送验证码失败: %s", err)
                errors["base"] = _sms_error(err)
            except VankeError as err:
                _LOGGER.debug("发送验证码失败: %s", err)
                errors["base"] = "sms_failed"
            else:
                return await self.async_step_sms()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MOBILE): str,
                    vol.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): vol.All(
                        int, vol.Range(min=MIN_SCAN_INTERVAL, max=1440)
                    ),
                    vol.Optional(CONF_TRACK_CARPORT, default=True): bool,
                    vol.Optional(CONF_HISTORY_MONTHS, default=DEFAULT_HISTORY_MONTHS): vol.All(
                        int, vol.Range(min=1, max=MAX_HISTORY_MONTHS)
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"name": NAME},
        )

    # ------------------------------------------------------------ 验证码登录
    async def async_step_sms(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        note = ""

        if user_input is not None:
            if user_input.get(CONF_RESEND):
                try:
                    await self._client().async_send_sms()
                except VankeApiError as err:
                    errors["base"] = _sms_error(err)
                except VankeError:
                    errors["base"] = "sms_failed"
                else:
                    note = "resent"
                    self._resent = True
            else:
                code = str(user_input.get(CONF_CODE, "")).strip()
                client = self._client()
                try:
                    await client.async_login_by_code(code)
                except VankeAuthError:
                    errors["base"] = "invalid_code"
                except VankeApiError as err:
                    _LOGGER.debug("验证码登录失败: %s", err)
                    errors["base"] = "captcha_required" if "700" in str(err) else "invalid_code"
                except VankeError as err:
                    _LOGGER.debug("验证码登录失败: %s", err)
                    errors["base"] = "cannot_connect"
                else:
                    return await self._async_create_entry(client)

        return self.async_show_form(
            step_id="sms",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CODE): str,
                    vol.Optional(CONF_RESEND, default=False): bool,
                }
            ),
            errors=errors,
            description_placeholders={"mobile": self._mobile, "note": note},
        )

    # ------------------------------------------------------------------ 重认证
    async def async_step_reauth(self, entry_data: dict[str, Any] | None = None) -> FlowResult:
        self._reauth = True
        data = entry_data or {}
        if not data:  # 兼容部分版本不传 entry_data 的调用
            entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
            data = entry.data if entry else {}
        self._mobile = data.get(CONF_MOBILE, "")
        self._device_id = data.get(CONF_DEVICE_ID) or str(uuid.uuid4())
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._client().async_send_sms()
            except VankeApiError as err:
                _LOGGER.debug("重认证发送验证码失败: %s", err)
                errors["base"] = _sms_error(err)
            except VankeError as err:
                _LOGGER.debug("重认证发送验证码失败: %s", err)
                errors["base"] = "sms_failed"
            else:
                return await self.async_step_reauth_code()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"mobile": self._mobile},
        )

    async def async_step_reauth_code(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = self._client()
            try:
                await client.async_login_by_code(str(user_input.get(CONF_CODE, "")).strip())
            except VankeAuthError:
                errors["base"] = "invalid_code"
            except (VankeApiError, VankeError):
                errors["base"] = "cannot_connect"
            else:
                entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
                if entry:
                    self.hass.config_entries.async_update_entry(
                        entry,
                        data={
                            **entry.data,
                            CONF_TOKEN: client.access_token,
                            CONF_REFRESH_TOKEN: client.refresh_token,
                            CONF_DEVICE_ID: client.device_id,
                            CONF_TOKEN_EXPIRES: client.token_expires_at,
                        },
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_code",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            errors=errors,
            description_placeholders={"mobile": self._mobile},
        )

    # ------------------------------------------------------------------ 公共
    def _client(self) -> VankeClient:
        return VankeClient(
            async_get_clientsession(self.hass),
            self._mobile,
            device_id=self._device_id,
        )

    async def _async_create_entry(self, client: VankeClient) -> FlowResult:
        await self.async_set_unique_id(self._mobile)
        self._abort_if_unique_id_configured()

        user: dict[str, Any] = {}
        houses: list[dict[str, Any]] = []
        try:
            user = await client.async_user_info()
        except VankeError as err:
            _LOGGER.debug("获取新版账号信息失败: %s", err)
        try:
            user = {**(await client.async_user_detail()), **user}
        except VankeError as err:
            _LOGGER.debug("获取用户详情失败: %s", err)
        try:
            houses = await client.async_houses()
        except VankeError as err:
            _LOGGER.debug("获取房产列表失败: %s", err)

        title = self._mobile
        if houses:
            first = houses[0]
            title = f"{first.get('project_name') or NAME} {first.get('name') or ''}".strip()
        elif user.get("nickname") or user.get("nickName"):
            title = str(user.get("nickname") or user.get("nickName"))

        return self.async_create_entry(
            title=title[:64],
            data={
                CONF_MOBILE: self._mobile,
                CONF_TOKEN: client.access_token,
                CONF_REFRESH_TOKEN: client.refresh_token,
                CONF_DEVICE_ID: client.device_id,
                CONF_TOKEN_EXPIRES: client.token_expires_at,
            },
            options={
                CONF_SCAN_INTERVAL: self._scan_interval,
                CONF_TRACK_CARPORT: self._track_carport,
                CONF_HISTORY_MONTHS: self._history_months,
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return VankeOptionsFlow()


class VankeOptionsFlow(OptionsFlow):
    """只调整轮询间隔与是否采集车位。"""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                        ),
                    ): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL, max=1440)),
                    vol.Optional(
                        CONF_TRACK_CARPORT,
                        default=self.config_entry.options.get(CONF_TRACK_CARPORT, True),
                    ): bool,
                    vol.Optional(
                        CONF_HISTORY_MONTHS,
                        default=self.config_entry.options.get(
                            CONF_HISTORY_MONTHS, DEFAULT_HISTORY_MONTHS
                        ),
                    ): vol.All(int, vol.Range(min=1, max=MAX_HISTORY_MONTHS)),
                    vol.Optional(
                        CONF_PARKING_AREA,
                        default=self.config_entry.options.get(CONF_PARKING_AREA, 0.0),
                    ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=500.0)),
                    vol.Optional(
                        CONF_EXCLUDE_CARPORTS,
                        default=self.config_entry.options.get(
                            CONF_EXCLUDE_CARPORTS, DEFAULT_EXCLUDE_CARPORTS
                        ),
                    ): str,
                }
            ),
        )
