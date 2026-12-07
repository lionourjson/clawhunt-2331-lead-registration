# 会员空间平台 · 线索录入与报备接口（S3-SALES-005）

FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16 实现：

- `POST /api/sales/leads`：顾问手工录入线索即「报备」；
- `POST /api/sales/leads/collision-check`：只接收企业名、信用代码、手机号，调用撞单检测并返回结果，不写库，供表单失焦预检。

全部测试数据为虚构数据，仓库不含任何真实个人或企业信息。

## 验收标准逐条对照

| # | 验收标准 | 实现 | 测试 |
| --- | --- | --- | --- |
| 1 | 正常报备返回 201，registered_at 为服务端时间且与请求体传值无关（测试断言） | `app/service.py` `register_lead()`：`now = clock()` 写入 registered_at / assigned_at；`LeadCreateRequest` 为 `extra="ignore"`，客户端传的 registered_at / assigned_at / owner_id / pool_status / stage 不生效 | `test_acceptance_1_register_returns_201_with_server_time_ignoring_client_values`、`test_acceptance_1_registered_at_comes_from_server_clock` |
| 2 | strong 撞单返回 409 且 code=LEAD_COLLISION，响应含对方报备时间 | `app/collision.py` `DbCollisionDetector`（block 判定）+ `app/service.py` `collision_error()`：body 含 `matched_registered_at`（对方报备时间）、`matched_stage`（对方阶段）、`matched_lead_id`（申诉用） | `test_acceptance_2_strong_collision_by_uscc_returns_409_with_counterpart_time` 等 |
| 3 | 两个并发请求报备同一 uscc，恰好 1 个 201、1 个 409（并发测试） | 迁移里的部分唯一索引 `uq_sales_leads_org_uscc_active (org_id, uscc) WHERE uscc IS NOT NULL AND deleted_at IS NULL`；后提交者捕获该索引的 `IntegrityError` → 回滚 → 读出先提交者 → 409 LEAD_COLLISION | `tests/test_concurrency.py`：自然并发 5 轮、强制并发（两方都先通过检测）、**对照组（删掉唯一索引后两个都 201）** |
| 4 | 持有量达到上限时返回 422 与 code=LEAD_HOLDING_LIMIT（测试用例） | `app/service.py`：同一顾问 `pg_advisory_xact_lock` 内计数，上限来自 `app/pool_settings.py`（公海参数表 → 环境变量默认 150） | `test_acceptance_4_default_limit_150_returns_422_lead_holding_limit`、`test_holding_149_still_allows_one_more`、`test_concurrent_registrations_at_holding_limit_exactly_one_201_one_422` |

## 本单范围逐项

| 范围原文 | 实现 | 测试 |
| --- | --- | --- |
| company_name（必填，2–60 字） | `app/schemas.py` `_check_company_name`（去首尾空白后计长）+ 表 CHECK | `test_company_name_length_boundaries`（2、60 通过；1、61、空白、缺失 422） |
| uscc（可选，填写时校验 18 位格式与校验位） | `app/validators.py` `validate_uscc`（GB 32100-2015：31 字符集、权重、校验位） | `test_uscc_format_and_check_digit`、`test_uscc_check_char_matches_gb32100_formula`、`test_lowercase_uscc_is_normalized` |
| industry、headcount_range、source_channel、contact_name、intent_space_type、intent_seats、remark | `LeadCreateRequest`（长度上限；intent_seats 1–10000） | `test_intent_seats_and_length_limits`、`test_optional_fields_can_be_omitted` |
| contact_mobile（大陆手机号格式校验，入库加密并写哈希） | `normalize_mobile`（支持 +86/0086/空格/横线）；`app/crypto.py` Fernet 加密存 `contact_mobile_enc`、HMAC-SHA256 存 `contact_mobile_hash`；表里没有明文列；响应只给掩码 | `test_contact_mobile_is_encrypted_and_hashed`（整行 row_to_json 里搜不到明文）、`test_mobile_format` |
| confirm_not_duplicate 与 duplicate_reason（weak 撞单时必填） | weak 时两者缺一 → 422 `LEAD_DUPLICATE_CONFIRM_REQUIRED`（附候选）；确认后落库 `duplicate_confirmed`、`duplicate_reason`、`weak_matched_lead_id` | `test_weak_collision_requires_confirm_and_reason`、`test_no_collision_ignores_confirm_flags` |
| 先调用防撞单检测服务 | 路由依赖 `get_collision_detector` → `CollisionDetector.detect()` | 全部撞单用例 |
| block 时返回 409，body 含 code=LEAD_COLLISION、对方报备时间、对方阶段和 matched_lead_id | `collision_error()` | `test_acceptance_2_*`、`test_strong_collision_reports_counterpart_current_stage` |
| claim_from_pool 时返回 409 与 code=LEAD_IN_POOL，提示去公海领取 | 强匹配全部在公海 → `LEAD_IN_POOL`，message「请到公海领取」；同时命中持有中的线索时以 block 优先 | `test_lead_in_pool_returns_409_lead_in_pool`、`test_owned_match_takes_priority_over_pool_match` |
| 创建线索：owner_id=当前顾问、pool_status=owned、stage=new | `register_lead()` | `test_acceptance_1_*` |
| registered_at 与 assigned_at 取服务端时间并忽略客户端传值 | 同上（时钟可注入 `get_clock`） | `test_acceptance_1_*` |
| 写归属日志 action=register | `sales_lead_ownership_logs`（与线索同事务） | `test_acceptance_1_register_returns_201_*` 断言日志行；`test_acceptance_2_*` 断言撞单时不写日志 |
| 并发：唯一索引保证只有先提交者成功，后者 409 | 见验收 3 | `tests/test_concurrency.py` |
| 持有上限（默认 150，读公海参数配置）→ 422 LEAD_HOLDING_LIMIT | `sales_pool_settings`：站点行优先于组织默认行，无配置用 `LEAD_HOLDING_LIMIT_DEFAULT`（150）；计数口径：本人 owned、未删除、阶段不是 signed/lost | `test_limit_is_read_from_pool_settings_org_and_site`、`test_limit_is_per_consultant`、`test_signed_lost_pool_and_deleted_leads_do_not_count` |
| collision-check：只接收企业名、信用代码、手机号，不写库 | `CollisionCheckRequest`（`extra="forbid"`，至少一项）；处理结束 `rollback()` | `tests/test_collision_check.py`（写前写后行数与 updated_at 快照一致；多传 remark → 422） |
| 交付物：OpenAPI 描述 | `docs/openapi.json`（`python scripts/export_openapi.py` 生成） | `test_openapi_json_is_in_sync_and_describes_errors` |

## 撞单检测规则（默认实现，可替换）

同组织（org_id）内、未软删除的线索：

- **strong**：uscc 相同，或手机号哈希相同，或企业名归一后相同（NFKC、去空白/括号/标点、小写）；
- **weak**：企业名去掉一个组织形式后缀（股份有限公司/有限责任公司/有限公司/公司）和「集团」后的核心名相同，或一方包含另一方（双方核心名都至少 4 字）；
- 判定：strong 且有 owned → `block`；strong 全在公海 → `claim_from_pool`；只有 weak → `weak`；否则 `pass`。多条命中时取报备时间最早的作为 `matched_*`，全部候选在 `matches`。

## 错误码

| HTTP | code | 场景 |
| --- | --- | --- |
| 401 | UNAUTHENTICATED | 没有身份信息 |
| 403 | FORBIDDEN | 调用者不是招商顾问（`sales_consultant`） |
| 409 | LEAD_COLLISION | strong 撞单且对方持有，或并发时后提交 |
| 409 | LEAD_IN_POOL | 线索在公海，去公海领取 |
| 422 | LEAD_HOLDING_LIMIT | 持有量达到上限（带 holding_count / holding_limit） |
| 422 | LEAD_DUPLICATE_CONFIRM_REQUIRED | weak 撞单未确认或未填写原因 |
| 422 | VALIDATION_ERROR | 字段校验失败（errors[].field / message，中文提示） |

## 依赖与对接点（接口桩）

- **S2-IAM**：`app/iam.py` 的 `get_current_user` 是桩，从请求头 `X-User-Id`、`X-Org-Id`、`X-Site-Id`、`X-Roles` 取身份。接入时换成 S2-IAM 提供的依赖即可，路由不用改；角色校验在 `require_sales_consultant`。
- **防撞单检测服务**：如果另有工单提供检测服务，实现 `CollisionDetector` 协议，再覆盖依赖 `get_collision_detector`。
- **公海参数**：如果公海参数由其他模块管理，实现 `PoolSettingsProvider`，再覆盖 `get_pool_settings_provider`。
- 线索阶段流转（S3-SALES-003）与公海领取、退海、申诉不在本单范围内；本单只写入 `stage=new`、`pool_status=owned`。

## 运行与测试

需要 Python 3.11+ 和 PostgreSQL 16。

```bash
pip install -r requirements.txt
cp .env.example .env   # 按说明填写；测试时加密密钥会自动生成测试用随机值
export DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:5432/<空测试库>
python -m alembic upgrade head
python -m pytest -v
```

conftest 启动时会执行 `alembic upgrade head`，并断言迁移版本为 `0001_sales_leads`、服务器主版本为 16。测试不用 SQLite，也不用事务回滚做隔离，因为并发用例需要两个真实事务各自提交；每个用例开始前 TRUNCATE 业务表。

启动服务：`uvicorn app.main:app`（另需 `pip install uvicorn`），OpenAPI 文档地址是 `/docs`。

## 测试结果

本机（Windows，Python 3.14.3，PostgreSQL 16.10）上的完整输出见 `docs/pytest_output.txt`，结果为 **51 passed**。迁移的 upgrade、downgrade、upgrade 输出见 `docs/alembic_output.txt`。
