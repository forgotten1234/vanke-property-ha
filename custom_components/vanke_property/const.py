"""常量定义：万科物业（住这儿）Home Assistant 集成。"""

DOMAIN = "vanke_property"
NAME = "万科物业"
VERSION = "1.3.0"

# 线上网关（ChaosHost）+ 支付通道（NewPayChannelHost），来自 APK 逆向
BASE_URL = "https://api.5th.zone/p/chaos/"

# 新版（six 层）账号体系：ApiHost = https://api.5th.zone/，
# 登录/发码/刷新 token 走 linksail、auth/v3 前缀，不带 p/chaos/
AUTH_BASE_URL = "https://api.5th.zone/"

APP_VERSION = "6.0.46"
API_VERSION = "20261112"

CLIENT_ID = "d0f42e4t0x3z3ung70flqcp1lf3h8nox"
CLIENT_SECRET = "i3uu1u16d46m4e9txingtsncme8fm5gt"

DEFAULT_SCAN_INTERVAL = 30  # 分钟
MIN_SCAN_INTERVAL = 10
# 逐月账单最多回溯的月数（历史接口可查 202401 起，单次请求即可拿全）
DEFAULT_HISTORY_MONTHS = 24
MAX_HISTORY_MONTHS = 36

CONF_MOBILE = "mobile"
CONF_PASSWORD = "password"
CONF_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_TOKEN_EXPIRES = "token_expires"
CONF_DEVICE_ID = "device_id"
CONF_PROJECT_CODE = "project_code"
CONF_SERV_CODE = "serv_code"
CONF_HOUSE_NAME = "house_name"
CONF_PROJECT_NAME = "project_name"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_TRACK_CARPORT = "track_carport"
CONF_HISTORY_MONTHS = "history_months"
# 部分小区未开通车位账单查询（HTTP 403 模块不可用），此时车位面积只能手填
CONF_PARKING_AREA = "parking_area"
CONF_EXCLUDE_CARPORTS = "exclude_carports"
DEFAULT_PARKING_AREA = 0.0
# 逗号 / 空格 / 换行分隔的 parking_code，命中的车位不建实体、不计入欠费合计。
# 用于「已经退租但物业仍挂账」的车位。
DEFAULT_EXCLUDE_CARPORTS = ""

# 接口路径（相对 AUTH_BASE_URL / BASE_URL）

# 登录链路（six 层，实测可用）
#   GET  linksail/api/account/info          已登录用户信息
#   POST linksail/api/captcha/sms/code      {"mobile": AES(手机号), "service": "login_user"}
#   POST linksail/api/mobile/login          {"mobile": AES(手机号), "captcha": "验证码"} → TokenData
#   POST auth/v3/external/oauth/accessToken 刷新 token（camelCase 参数）
PATH_SIX_SMS_CODE = "linksail/api/captcha/sms/code"
PATH_SIX_LOGIN = "linksail/api/mobile/login"
PATH_SIX_REFRESH = "auth/v3/external/oauth/accessToken"
PATH_SIX_USER_INFO = "linksail/api/account/info"

# 老接口（仅保留给工具脚本/接口文档参考，集成已不再调用）
PATH_LOGIN = "api/zhuzher/oauth/access_token"
PATH_SMS_SEND = "api/zhuzher/captcha/codes"
PATH_LOGIN_BY_CODE = "chaos/api/users/v1/login/mobile"
PATH_REGISTERED = "chaos/api/users/v1/mobile/registered"

# 短信登录：App 会把 mobile 用 AES/CBC 加密后 Base64 再提交
# （CommonExtensionsKt.b()，密钥与 IV 为硬编码常量，见 docs/万科物业接口分析.md）
SMS_SERVICE_LOGIN = "login_user"
SMS_AES_KEY = "wgZ5ht7SUzXhuHa42QFEJ34JdzpCbGcR"
SMS_AES_IV = "wgZ5ht7SUzXhuHa4"
PATH_USER_DETAIL = "snare/api/zhuzher/user/detail"
PATH_HOUSES = "snare/api/zhuzher/me/houses"
PATH_CARPORTS = "fd/api/carport/v1/me"
PATH_BILL_TOTAL = "nf/v2/bill/total_bill"
PATH_BILL_PERIOD = "nf/v2/bill/period_bill"
PATH_BILL_DETAIL = "nf/v2/bill/detail_bill"
PATH_UNPAID_ORDERS = "nf/v3/order/unpaid_list"
PATH_HOUSE_UNPAID = "nf/v3/order/assert_unpaid_list"
PATH_BILL_QUERY = "api/zhuzher/bills/query"
PATH_BILL_UNPAID = "api/zhuzher/bills/unpaid"
PATH_CARPORT_BILLS_UNPAID = "api/zhuzher/carport/bills/unpaid"
PATH_CARPORT_BILLS_QUERY = "api/zhuzher/carport/bills/query"
PATH_PREPAY_ACCOUNT = "fd/api/prepayment/account"
PATH_PREPAY_BILLS = "fd/api/prepayment/account/bills"
PATH_BALANCE_BILL = "nf/v3/query/balance_bill"

# 费用五要素明细（面积/用量、单价、折扣及调整、本期金额），
# App: PropertyApiService.getFiveRecord("api/zhuzher/yz/five_records")
# body {project_code, serv_code, billing_cycle_id, bill_acct_item_id} → FiveRecord[]
PATH_FIVE_RECORDS = "api/zhuzher/yz/five_records"

# 费用类型归并：用于把 acct_item_type_name 映射到固定的实体类型
BILL_CATEGORIES = {
    "property": ("物业服务费", ("物业", "管理费", "service")),
    "water": ("水费", ("水",)),
    "sewage": ("排污费", ("排污", "污水")),
    "electricity": ("电费", ("电",)),
    "gas": ("燃气费", ("燃气", "煤气", "气费")),
    "carport": ("车位管理费", ("车位", "停车")),
    "other": ("其他费用", ()),
}

SERV_TYPE_HOUSE = "1"
SERV_TYPE_CARPORT = "2"

