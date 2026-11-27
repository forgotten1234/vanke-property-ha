# 万科物业（住这儿）Home Assistant 集成

把「住这儿」App 账号下的**房产、车位、物业费、水电费、燃气费、车位管理费、预存账户与历史账单**全部接进 Home Assistant。

**只读集成：只采集数据，不创建订单、不支付、不改动账号任何状态。**

接口来自对 `com.vanke.activity` 6.0.46 的反编译（纯 Java HTTP + Bearer Token，无 SO 签名、无包体加密），完整分析见 [`docs/万科物业接口分析.md`](docs/万科物业接口分析.md)。

---

## 功能

- 手机号 + 短信验证码登录（App 无密码登录入口），token 自动刷新，失效时走重新认证
- **逐月账单明细**：每个账期、每个费用项都带「计费面积/用量、单价、折扣及调整、本期金额」，与 App 账单页点条目弹出的明细气泡同源
- 默认回溯 **24 个月**（可在选项里改 1–36），已缴月份同样保留，不是只显示当月
- 费用按项拆分：物业服务费、水费、电费、燃气费、排污费、车位管理费、其他各自独立成实体，不再并进房产总额
- 每个房产、每个车位各成一个设备；每类费用的金额 / 面积用量 / 单价 / 折扣各成传感器，属性里挂逐月记录
- 三个只读服务，可作自动化返回值使用

## 安装（HACS，推荐）

仓库已是标准 HACS 自定义仓库结构：

```
├── custom_components/vanke_property/   # 集成本体（含 brand 图标）
├── hacs.json
├── README.md
└── docs/                              # 接口分析
```

1. 把本目录推到 GitHub（公开仓库，HACS 需要能访问）
2. HACS → 集成 → 右上角 `⋮` → **自定义存储库**
3. 填入仓库地址，类别选 **Integration**，添加
4. 在 HACS 里搜索「万科物业」→ 下载
5. 重启 Home Assistant → 设置 → 设备与服务 → 添加集成 → 搜索 **万科物业（住这儿）**

## 安装（手动）

> 需要 Home Assistant 2024.6 或更高版本（使用 `entry.runtime_data`）。

1. 把 `custom_components/vanke_property` 整个目录复制到：

```
/config/custom_components/vanke_property/
```

2. 重启 Home Assistant
3. 设置 → 设备与服务 → 添加集成 → **万科物业（住这儿）**

集成目录：

```
custom_components/vanke_property/
├── __init__.py           # 入口、平台转发、token 回写
├── api.py                # 接口客户端（登录 / 刷新 / 全部查询）
├── billing.py            # 逐月账单 + 五要素（面积/用量、单价、折扣）聚合
├── binary_sensor.py      # 欠费状态
├── config_flow.py        # 短信验证码登录、重认证、选项
├── const.py              # 域名、路径、客户端凭据、费用类别
├── coordinator.py        # 轮询与数据聚合
├── diagnostics.py        # 下载诊断信息 = 全量数据
├── sensor.py             # 金额 / 计数传感器
├── services.py           # refresh / dump_all / dump_bills
├── services.yaml
├── strings.json
├── translations/         # zh-Hans / zh / en
├── brand/                # 集成图标（取自 APK）
│   ├── icon.png          # 256×256
│   ├── icon@2x.png       # 512×512
│   ├── logo.png          # 512×512
│   └── logo@2x.png       # 1024×1024
└── README.md
```

### 图标

`brand/` 下的图标直接取自 APK 的 `res/mipmap-xxxhdpi/ic_launcher_foreground.png`（「住这儿」彩色如意结），
用 `tools/make_brand_icon.ps1` 裁掉自适应图标的大留白、加白色圆角底板后按 HA 规范导出四个尺寸。
HA 2025.2+ 会自动读取本地品牌图；更早版本会退回默认图标，不影响功能。

## 登录

**「住这儿」App 没有通用密码登录入口，只能用短信验证码登录**，集成也照此实现：

1. 添加集成 → 输入手机号（可顺带设轮询间隔）→ 点提交，集成立刻向该号码发短信验证码
2. 下一步只填验证码；填错留在本页提示「验证码不正确」，可勾选「重新发送」再发一次
3. 登录成功后保存 `access_token` / `refresh_token`，之后靠 `refresh_token` 续期，失效时走重新认证（同样发码 → 输码）

接口细节（实测可用）：`POST linksail/api/captcha/sms/code` 提交 `{"mobile": AES(手机号), "service": "login_user"}`，
`POST linksail/api/mobile/login` 提交 `{"mobile": AES(手机号), "captcha": 验证码}`，
刷新走 `POST auth/v3/external/oauth/accessToken`（camelCase 参数）。
手机号必须 AES-256-CBC 加密后 Base64，明文会被服务端拒绝（`400 手机号码格式错误`）。

- 登录后自动拉取账号下所有房产与车位
- token 到期前 24 小时自动刷新（refresh_token 失效则 3 天后兜底一次）
- 刷新间隔默认 30 分钟（可改 10–1440），过于频繁有被风控的风险

## 实体

### 账号设备（每账号 1 个）

| 实体 | 含义 |
| --- | --- |
| 全部欠费合计 | 所有房产应缴总额（元） |
| 全部可缴合计 | 所有房产当前可缴金额（元，已剔除冻结） |
| 预存余额合计 | 所有房产预存账户余额（元） |
| 车位欠费合计 | 所有车位欠费（元） |

### 房产设备（每套房 1 个）

| 实体 | 含义 |
| --- | --- |
| 应缴总额 | 该房产未结清总额（元） |
| 可缴金额 | 当前实际可缴（元） |
| 冻结金额 | 应缴 − 可缴（元） |
| 预存余额 | `nf/v3/query/balance_bill` 的 `balance_list` 求和 |
| 欠费账期数 | 涉及几个账期 |
| 本年应缴 / 本年已缴 | 当年各账期合计 |
| 本期账期 | 最新账期号（如 `202611`），属性带本期合计与未缴 |
| 本期账单合计 | 最新账期所有费用项之和（元），属性 `明细` 含每一项 |
| 历史账单 | 已采集的账期数（默认 24），属性 `月份` 是逐月完整记录 |
| `binary_sensor.…_存在欠费` | 便于自动化直接触发 |

### 每类费用（物业服务费 / 水费 / 排污费 / 电费 / 燃气费 / 车位管理费 / 其他，有账单才创建）

| 实体 | 含义 |
| --- | --- |
| `<类别>欠费` | 该类别未缴金额（元） |
| `<类别>本期金额` | 最新账期该类别金额（元） |
| `<类别>计费面积`（物业/车位）或 `<类别>用水量/用电量/用气量` | 五要素里的面积或用量，单位 ㎡ / 吨 / kWh / m³ |
| `<类别>单价` | 五要素里的单价（元/㎡、元/吨…）；多项阶梯价时为空并标记「阶梯计费」 |
| `<类别>折扣及调整` | 五要素里的 `adjustment_charge`，负数为减免（元） |

每个类别传感器的属性里都有 `明细`（本期每条费用项）和 `月度记录`（逐月金额 / 数量 / 单价 / 折扣），
所以「每个月的都记录下来」不依赖当月值：

```jinja
{{ state_attr('sensor.xx_wu_ye_fu_wu_fei_ben_qi_jin_e', '月度记录') }}
```

### 车位设备（每个车位 1 个）

| 实体 | 含义 |
| --- | --- |
| 车位欠费 | 该车位未缴合计（无账单时 0） |
| 车位本期合计 | 最新账期车位费用合计 |
| 车位本期账期 | 最新有账单的账期，如 `202611` |
| 车位历史账单 | 全部账期金额合计，属性 `月份` 里是逐月记录 |
| 车位面积 | 优先取车位账单五要素的面积；接口拿不到时回落到选项里的手填面积 |
| 车位管理费本期金额 / 单价 / 折扣及调整 | 车位账单的五要素明细（有账单时创建） |

**车位账单口径**：车位走和房子同一套 `nf` 账单接口，`serv_code` = 停车位编号、`qry_type=2`；
账期汇总用 `nf/v2/bill/period_bill`（12 个月一页），明细用 `nf/v2/bill/detail_bill`（单月），
面积/单价/折扣用 `api/zhuzher/yz/five_records`。本账号真实数据：202606–202611 共 6 期，
每期 `地库车位管理服务费` 80.00 元、面积 1.0、单价 80.00、折扣 0；
202606、202607 服务端没存面积单价，这两期面积/单价为空。
`api/zhuzher/carport/bills/query`（App 车位缴费页用的那条）在本小区返回 403 模块不可用，集成不再用它。
车位面积优先取五要素，取不到时回落到「配置 → 选项 → 车位面积」的手填值（㎡，填 0 表示不填）。

### 明细是怎么算出来的

- 逐月账单：`GET api/zhuzher/bills/query`（可按 `202401`–当月一次取全，含已缴月份）
- 车位逐月账单：`POST nf/v2/bill/period_bill`（`serv_code`=车位编号、`qry_type=2`、12 个月一页）
  + `POST nf/v2/bill/detail_bill`（同参数、单月取明细项）
- 每条的「面积/用量、单价、折扣」：`POST api/zhuzher/yz/five_records`，
  入参 `{project_code, serv_code, billing_cycle_id, bill_acct_item_id}`，即 App 账单明细气泡的数据源
- 金额单位：账单与五要素里的金额都是**分**，集成统一折算成元

真实账号（惠州万荟花园 17栋1201）的 202611 输出：

| 费用项 | 面积/用量 | 单价 | 折扣 | 本期金额 |
| --- | --- | --- | --- | --- |
| 高层物业服务费 | 91.01 ㎡ | 2.58 元/㎡ | 0 | 234.81 元 |
| 住宅水费 | 9 吨 | 4.10 元/吨 | 0 | 36.90 元 |
| 合计 | | | | 271.71 元 |

202602 的物业费单价为 3.32 元/㎡、折扣及调整 `−67.34` 元，最终 234.81 元，与 App 显示一致。

车位（惠州万荟花园二期地下一层233）逐期输出：

| 账期 | 费用项 | 面积/用量 | 单价 | 折扣 | 金额 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| 202611 | 地库车位管理服务费 | 1.0 | 80.00 元 | 0 | 80.00 元 | 已缴清 |
| 202610 | 地库车位管理服务费 | 1.0 | 80.00 元 | 0 | 80.00 元 | 已缴清 |
| 202609 | 地库车位管理服务费 | 1.0 | 80.00 元 | 0 | 80.00 元 | 已缴清 |
| 202608 | 地库车位管理服务费 | 1.0 | 80.00 元 | 0 | 80.00 元 | 已缴清 |
| 202607 | 地库车位管理服务费 | —（服务端无五要素） | — | 0 | 80.00 元 | 已缴清 |
| 202606 | 地库车位管理服务费 | —（服务端无五要素） | — | 0 | 80.00 元 | 已缴清 |

## 服务

| 服务 | 说明 |
| --- | --- |
| `vanke_property.refresh` | 立即刷新（`entry_id` 可选） |
| `vanke_property.dump_bills` | 按房产导出汇总账单 / 历史账单 / 可选账期账单 / 可选单月明细，**支持返回值** |
| `vanke_property.dump_all` | 导出集成当前持有的全部原始数据，**支持返回值** |

```yaml
- action: vanke_property.dump_bills
  data:
    serv_code: "你的房产编码"
  response_variable: bills
- action: notify.mobile
  data:
    message: "本月应缴 {{ bills.houses[0].summary.total_charge }} 元"
```

只要某个月的单月明细：

```yaml
- action: vanke_property.dump_bills
  data:
    month: "202611"
  response_variable: detail
```

## 仪表盘示例

```yaml
type: entities
title: 万科物业账单
entities:
  - entity: sensor.wo_ke_cheng_quan_bu_qian_fei_he_ji
    name: 全部欠费
  - entity: sensor.wo_ke_cheng_1dong_101_ying_jiao_zong_e
    name: 101 应缴
  - entity: sensor.wo_ke_cheng_1dong_101_wu_ye_fu_wu_fei_qian_fei
    name: 物业服务费
  - entity: sensor.wo_ke_cheng_1dong_101_shui_fei_qian_fei
    name: 水费
  - entity: sensor.wo_ke_cheng_1dong_101_dian_fei_qian_fei
    name: 电费
  - entity: binary_sensor.wo_ke_cheng_1dong_101_cun_zai_qian_fei
    name: 欠费状态
```

实体 ID 由设备名 + 实体名自动生成（中文转拼音），首次添加后到「设置 → 实体」核对即可。

## 数据字段

`nf/v2/bill/total_bill` 返回的是 `result.charge_list`（**不是** `bill_list`，当前有未缴时才有内容），金额单位分。

单月逐条账单 `nf/v2/bill/detail_bill` 返回 `result.bill_item_list`：

| 字段 | 含义 |
| --- | --- |
| `acct_item_type_name` | 费用名（高层物业服务费 / 住宅水费 / 车位管理费等） |
| `acct_type_name` | 费用大类（物业服务费 / 水费） |
| `bill_charge` / `unpaid_charge` | 本期金额 / 未缴金额（分） |
| `billing_cycle_id` | 账期（yyyyMM） |
| `bill_acct_item_id` / `serv_code` | 明细接口需要的两个主键 |
| `status_desc` / `pay_cust_name` | 缴费状态 / 缴费人 |

`api/zhuzher/bills/query` 返回按账期的 `bill_list[].bill_pay_item_list[]`，含 `should_pay_amount`、`unpaid_charge`、`status_desc`。

`api/zhuzher/yz/five_records` 返回 `FiveRecord[]`：

| 字段 | 含义 |
| --- | --- |
| `bill_item_type` | `1`=按面积/数量（物业费、车位费），`2`=按用量（水电燃气） |
| `billing_duration` | 面积 / 数量 / 用量 |
| `unit_price` | 单价（分）；阶梯计费时每条一档 |
| `mpower` | 仪表倍率（水表常见 `1.0000`） |
| `adjustment_charge` | 折扣及调整（分，负数为减免） |
| `serv_name` / `charge_type` | 计费对象 / 费用类型 |

计算口径：`type=1` 本期金额 = 面积(数量) × 单价 × 计费月数；`type=2` 本期金额 = ∑各档用量 × 倍率 × 各档单价。
集成本身不重算金额，直接取账单的 `bill_charge`，用五要素解释构成。

## 真机校验（不需要先装 HA）

`tools/login_cli.py` 走的就是集成里的同一套代码，交互式完成「发码 → 输码 → 拉账单」：

```bat
python tools\login_cli.py 13800000000
```

它会真的把验证码发到该号码上，登录后依次打印 `account/info`、`user/detail`、`houses`，
以及每套房的汇总账单 / 近 12 月账期账单 / 账户余额，可用来确认接口与自家账号是否兼容。

只想验证发码与登录接口是否可达（不碰账号数据）可跑 `python tools\probe_six.py`，
它用非法号码 `10000000000` 调发码/登录，正常应答是发码 `code=200`、登录 `验证码错误`。

## 已知限制

1. 接口为 App 私有接口，字段与风控策略随版本变化（基线 6.0.46 / API 20261112）。
2. 历史账单接口按主房产的 token 作用域返回，多小区账号在非主小区可能只有汇总账单。
3. 预存账户（`fd/api/prepayment/account`）是账号级接口，不一定所有小区开通。
4. 不调用下单 / 支付接口，不存在误扣款；缴费请仍用官方 App。
5. 仅限本人账号自查自用；批量代查、代缴违反用户协议且可能触发风控。

## 免责声明

本项目仅用于个人账号的账单数据采集与展示，与万科物业 / 万物云无任何关联，未获其授权。
使用前请自行评估是否符合《用户协议》与当地法律；由使用行为产生的后果由使用者自行承担。
