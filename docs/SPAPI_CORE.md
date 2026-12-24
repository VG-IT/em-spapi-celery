# SP-API 核心：如何发起请求与返回结果

本文从**核心功能**讲起，说明本项目如何调用 Amazon SP-API、请求参数是什么、原始响应如何被转换、最终写入 ES 的数据长什么样。适合在读完 [ENTRY_POINTS.md](./ENTRY_POINTS.md) 后深入理解业务层。

相关文档：[OFFER_PIPELINE.md](./OFFER_PIPELINE.md)、[SYNC_FETCH_OFFERS.md](./SYNC_FETCH_OFFERS.md)、[SPAPI_AUTH_ISOLATION.md](./SPAPI_AUTH_ISOLATION.md)（多 VPS 授权隔离）

---

## 1. 调用栈总览

```mermaid
flowchart TB
  subgraph Config["配置 ~/.em_celery/config.ini"]
    SPAPI_CFG["[spapi] 凭证"]
  end

  subgraph Wrapper["em_celery 编排层"]
    BT[BaseTask.spapi / get_spapi]
    CT[Celery Task 或 sync CLI]
  end

  subgraph Business["em_tasks 业务层"]
    OT[SpapiUpdateItemOffersTask]
    CAT[SpapiUpdateCatalogItemsTask]
  end

  subgraph Client["em_tasks/spapi/Spapi"]
    GO[get_item_offers_batch]
    SC[search_catalog_items]
  end

  subgraph Vendor["vendor/dropshipping"]
    PROD[Products API]
    CAPI[CatalogItems API v2022-04-01]
    CONV[SpItemOfferBatchConverter]
    PARSER[SpapiCatalogItemsParser]
  end

  subgraph Amazon["Amazon SP-API"]
    EP1["GET /products/pricing/v0/items/{asin}/offers"]
    EP2["searchCatalogItems"]
  end

  SPAPI_CFG --> BT
  CT --> OT & CAT
  OT --> GO
  CAT --> SC
  GO --> PROD --> EP1 --> CONV
  SC --> CAPI --> EP2 --> PARSER
  CONV --> ES_OFF[(ES offer 索引)]
  PARSER --> ES_CAT[(ES catalog 索引)]
```

| 层级 | 目录 / 类 | 职责 |
|------|-----------|------|
| 凭证 | `em_celery/__init__.py` → `get_spapi()` | 从 config 组装 credentials |
| 客户端 | `em_tasks/spapi/Spapi` | 封装两个 API、重试、marketplace 映射 |
| 底层 SDK | `vendor/dropshipping/spapi` | 对 `python-amazon-sp-api` 的 wrapper |
| 转换 | `offer_converters.py`、`spapi_catalog_items_parser.py` | 原始 JSON → 项目内部结构 |
| 持久化 | `EsOfferService`、`ProductService` | 写入 Elasticsearch |

---

## 2. 认证与客户端创建

### 2.1 授权方式：LWA OAuth 2.0（Login with Amazon）

依赖库 **`python-amazon-sp-api` 1.4.3**（`sp_api` 包）使用 **LWA 刷新令牌** 换取 access token，在请求头携带 `x-amz-access-token` 调用 SP-API。

**不再需要** 早期 SP-API 的 IAM `aws_access_key` / `aws_secret_key`（AWS SigV4 签名）；库内 `required_credentials` 仅要求：

| 字段 | config.ini 键 | 作用 |
|------|---------------|------|
| `refresh_token` | `lwa_refresh_token` | Seller 授权后的长期刷新令牌 |
| `lwa_app_id` | `lwa_client_id` | Developer App 的 LWA Client ID |
| `lwa_client_secret` | `lwa_client_secret` | Developer App 的 LWA Client Secret |

流程（`sp_api.auth.AccessTokenClient`）：

1. `POST https://api.amazon.com/auth/o2/token`，`grant_type=refresh_token`
2. 返回 `access_token`（约 1 小时有效，库内 TTL 缓存）
3. 每次 SP-API 请求 Header：`x-amz-access-token: <access_token>`

Grantless 操作（本项目未用）可用 `client_credentials` + scope，仍只需 LWA app id/secret。

### 2.2 依据：为何不需要 `aws_access_key` / `aws_secret_key`

SP-API 早期版本要求开发者用 **IAM 用户密钥（AWS SigV4）** 对请求签名，并同时配置 LWA。当前 **Selling Partner API 已改为以 LWA access token 为唯一调用凭证**；本项目锁定的 SDK 版本亦不再读取或校验 AWS 密钥。

#### 1）依赖库 `python-amazon-sp-api==1.4.3`（`uv.lock`）

库内 `CredentialProvider` 的 **必填项** 仅 LWA 三项（`sp_api/base/credential_provider.py`）：

```python
required_credentials = [
    'lwa_app_id',
    'lwa_client_secret',
]
# 实际调用 seller API 时还需 refresh_token（由 FromCodeCredentialProvider 传入）
```

`CredentialProvider.Config` 只定义 `refresh_token`、`lwa_app_id`、`lwa_client_secret`，**无** `aws_access_key` / `aws_secret_key` 字段。

#### 2）HTTP 鉴权头为 LWA token，非 SigV4

`sp_api/base/client.py` 构造请求头：

```python
'x-amz-access-token': self.restricted_data_token or self.auth.access_token,
```

Access token 由 `AccessTokenClient` 向 `https://api.amazon.com/auth/o2/token` 用 `grant_type=refresh_token` 换取（`sp_api/auth/access_token_client.py`），**不涉及** AWS Access Key 签名。

#### 3）Amazon 官方文档

| 主题 | 链接 |
|------|------|
| 配置 LWA 凭证 | [Configure LWA credentials](https://developer-docs.amazon.com/sp-api/docs/connecting-to-the-selling-partner-api) |
| 授权工作流（refresh token） | [Authorizing Selling Partner API applications](https://developer-docs.amazon.com/sp-api/docs/authorizing-selling-partner-api-applications) |
| Grantless 操作（仅需 client_id/secret） | [Grantless operations](https://developer-docs.amazon.com/sp-api/docs/grantless-operations) |

官方 Connecting 文档说明：调用 SP-API 需在请求中包含 **LWA access token**；IAM 角色/用户主要用于访问卖家 S3 等 **AWS 资源**（如 Reports 文档下载），**不是** Catalog/Offer REST 调用的常规前置条件。

#### 4）本项目变更摘要

| 项 | 变更 |
|----|------|
| `~/.em_celery/config.ini` `[spapi]` | 删除 `aws_access_key`、`aws_secret_key` |
| `get_spapi()` | 仅传 LWA 三字段 |
| `BaseTask.spapi` | 复用 `get_spapi()`，避免重复组装 |

若旧 config 仍保留 AWS 键，可安全删除；SDK 不会读取。

### 2.3 配置段 `[spapi]`

```ini
[spapi]
lwa_refresh_token = ...
lwa_client_id = ...
lwa_client_secret = ...
```

### 2.4 组装 credentials

`get_spapi()`（`em_celery/__init__.py`），Worker 经 `BaseTask.spapi` 复用同一函数：

```python
credentials = {
    'refresh_token': spapi_cfg['lwa_refresh_token'],
    'lwa_app_id': spapi_cfg['lwa_client_id'],
    'lwa_client_secret': spapi_cfg['lwa_client_secret'],
}
return Spapi(credentials)
```

### 2.5 API 客户端缓存

`Spapi` 按 marketplace **懒加载并缓存**两类客户端：

| 方法 | 底层类 | API 版本 |
|------|--------|----------|
| `get_products_api(marketplace)` | `dropshipping.spapi.Products` | Products Pricing v0 |
| `get_catalog_items_api(marketplace)` | `dropshipping.spapi.CatalogItems` | **2022-04-01** |

marketplace 必须是 `base.Marketplaces` 中已知的代码（如 `US`、`UK`、`CA`），否则 `ValueError`。

---

## 3. Marketplace 映射

**文件：** `em_tasks/spapi/__init__.py`

### 3.1 Marketplace ID

内部用小写 marketplace 代码（如 `us`），请求 Amazon 时转为 **MarketplaceId**：

| 代码 | MarketplaceId | 区域 |
|------|---------------|------|
| US | ATVPDKIKX0DER | NA |
| CA | A2EUQ1WTGCTBG2 | NA |
| UK | A1F83G8C2ARO7P | EU |
| DE | A1PA6795UKMFR9 | EU |
| ES | A1RKKUPIHCS9HS | EU |
| … | （共 22 个） | … |

完整列表见 `marketplaceIdList` / `marketplaceRegions`。

### 3.2 Locale（Catalog 专用）

`get_locale(marketplace)` 为 Catalog 搜索选择 locale，例如：

- US / JP → `en_US`
- UK / DE / BE → `en_GB`
- ES → `es_ES`
- CA → `en_CA`

---

## 4. Offer 请求：`get_item_offers_batch` / `get_item_offers`

**入口：** `Spapi.get_item_offers_batch(marketplace, asins, condition='New')`（批量）/ `Spapi.get_item_offers(marketplace, asin, condition)`（单条，见 §4.6）  
**业务调用方：** `SpapiUpdateItemOffersTask.run()`（`single=False` / `single=True`）  
**Amazon API：** Product Pricing — batch get item offers / get item offers（**两个独立 operation**，配额各自计算）

### 4.1 请求如何构造

对每个 ASIN 生成一条 batch 子请求：

```python
requests = [
    {
        'uri': '/products/pricing/v0/items/{asin}/offers',
        'method': 'GET',
        'MarketplaceId': marketplace_id,   # 如 ATVPDKIKX0DER
        'ItemCondition': condition,        # 如 New / new
    }
    for asin in asins
]
responses = sp_products_api.get_item_offers_batch(requests)
```

约束：

- 每批 ASIN 数量：**最多 20**（由 Sender / sync CLI 切分：Sender 固定 20，`spapi_all_catalog_items_task_send_from_es` 对 JP 用 10；Celery task 层**不切分**，原样透传）
- `condition` 按 `ItemCondition` 字段**原样发送**（task 构造时已强制 `.lower()`，见 §4.6）；CLI 与 task 默认传 `new`，而 SDK 枚举为 `New`/`Used`/…——大小写风险与失败方式见 §4.6

### 4.2 原始响应结构（概念）

`get_item_offers_batch` 返回的 payload 大致为：

```json
{
  "responses": [
    {
      "request": { "Asin": "B0XXXX", "MarketplaceId": "...", "ItemCondition": "New" },
      "body": {
        "payload": {
          "ASIN": "B0XXXX",
          "Summary": { ... },
          "Offers": [
            {
              "ListingPrice": { "Amount": 9.99, "CurrencyCode": "USD" },
              "Shipping": { "Amount": 0.0, "CurrencyCode": "USD" },
              "SubCondition": "new",
              "SellerId": "...",
              "IsBuyBoxWinner": true,
              "IsFulfilledByAmazon": true,
              ...
            }
          ]
        }
      }
    }
  ]
}
```

若某个 ASIN 无效，`body.errors` 会有错误详情而非 `payload`。

### 4.3 转换：`SpItemOfferBatchConverter`

**文件：** `vendor/dropshipping/dropshipping/utils/offer_converters.py`

遍历 `responses`，输出 **dict[asin → item_offer]**：

```python
{
  "B0XXXX": {
    "asin": "B0XXXX",
    "offers": [ { ... 标准化 offer 对象 ... }, ... ],
    "summary": "",           # batch 路径当前写空字符串
    "time": "2026-07-08T21:00:00"
  }
}
```

每个 offer 对象字段（`type: "SpItemOffer"`）：

| 字段 | 含义 |
|------|------|
| `asin`, `country`, `condition`, `subcondition` | 标识 |
| `product_price`, `shipping_price`, `price` | 商品价格、运费、落地价（四舍五入） |
| `currency` | 货币代码 |
| `shipping_time` | `min`、`max` 天数（小时数除以 24，舍去小数）、`availability_type`；SP-API 原值 `min_hours`、`max_hours`、`available_date`（可发货日期，`FUTURE_WITH_DATE` 时才有），没有返回时不写 |
| `rating`, `feedback` | 卖家好评率、反馈数 |
| `domestic`, `ships_from` | 是否本国发货 |
| `fba` | 是否 FBA |
| `is_buybox_winner`, `is_featured_merchant` | Buy Box / Featured |
| `seller_id`, `prime_information`, `condition_notes` | 卖家与 Prime 信息 |

错误 ASIN 处理：

- `body.errors` 存在 → `offers: []`，附带 `errors` 字段，并触发 `invalid_asin` 信号
- 无法解析 marketplace/condition → 空 offers + `errors`

### 4.4 补全缺失 ASIN

若 `add_default_offer=True`（默认），请求中有但响应里**没有**的 ASIN 会补：

```python
{'asin': asin, 'offers': [], 'summary': '', 'time': now}
```

### 4.5 写入 ES

`EsOfferService.save_item_offers('lowest_offer_listings', offers, marketplace, condition)`：

- 索引：`lowest_offer_listings_{marketplace}_{condition}`（非 `new` 时 condition 归一为 `any`）
- 文档 `_id` = ASIN
- `_source.offers` / `_source.summary` 为 **JSON 字符串**
- `_source.time` = 写入时刻 UTC

### 4.6 单 ASIN 变体：`get_item_offers`

**入口：** `Spapi.get_item_offers(marketplace, asin, condition)`（`em_tasks/spapi/__init__.py:207`）  
**触发：** Celery task `spapi_update_single_item_offer`（`SpapiUpdateItemOffersTask(single=True)`）；入队方为 CLI `spapi_fetch_item_offers`  
**Amazon API：** Product Pricing — `getItemOffers`（单条，**非 batch**）

单条接口不走 batch 请求体，实际发出的请求（US 为例）：

```http
GET https://sellingpartnerapi-na.amazon.com/products/pricing/v0/items/B0D1XD1ZV3/offers?MarketplaceId=ATVPDKIKX0DER&ItemCondition=new
host: sellingpartnerapi-na.amazon.com
user-agent: <sp_api SDK>
x-amz-access-token: <LWA access token>
x-amz-date: 20261215T093000Z
content-type: application/json
```

- **GET、无 body**；`Asin` 是 **path 参数**，所以一条 task 只能一个 ASIN（`single=True` 且 `len(asins) != 1` 直接 `ValueError`）
- `MarketplaceId` 在 query；`CustomerType` 未传，服务端默认 `Consumer`
- endpoint 由 marketplace 决定（US→`sellingpartnerapi-na`，UK/DE/BE→`eu`），逻辑在 SDK `Marketplaces`，不是本仓库硬编码
- 鉴权只有 LWA `x-amz-access-token`，无 SigV4（§2.2）

响应被包装成 batch 信封后复用同一个转换器，因此 ES 文档与 batch 路径**完全一致**：

```python
batch_like = SimpleNamespace(payload={'responses': [{
    'request': {'Asin': asin, 'MarketplaceId': marketplace_id, 'ItemCondition': condition},
    'body': {'payload': response.payload},
}]})
offers = self.sp_item_offer_batch_converter.convert(batch_like)
```

即同样写 `lowest_offer_listings_{mp}_{condition}`，`_id = asin`，`summary` 固定 `''`（§4.3–§4.5 适用）。

> **`ItemCondition` 大小写未经验证**：CLI（`--condition` 默认 `new`）与 task 签名（`condition='new'`）都传小写，而 `SpapiUpdateItemOffersTask.__init__` 又强制 `self.condition = condition.lower()`（`em_tasks/tasks/spapi_update_item_offers_task.py:78`，batch 与 single 共用）——即使调用方传 `New` 也会被改成 `new`，无法在 CLI 侧绕过。SDK 文档列出的枚举是 `New` / `Used` / `Collectible` / `Refurbished` / `Club`。若 Amazon 区分大小写，失败是**静默**的：
>
> ```
> 400 → SellingApiBadRequestException
>   → SpapiUpdateItemOffersTask.run() 的 except 分支 break
>   → offers=None → 只记 api_failed=1，不写 ES，不抛给 Celery
> ```
>
> 表现为“该 ASIN 没有 offer”而不是报错。确认方式：一次真实单 ASIN 调用，或查生产 `spapi_item_offers_task_stats` 的 `api_failed` 比例。

> 限流：该 operation 官方默认 **0.5 req/s、burst 1**（SDK docstring 同值），与本仓库 `rate_limit='30/m'` 数值相等，但属**两套独立的桶**（客户端桶仅单 Worker 实例生效），见 [SPAPI_RATE_LIMITING.md §1.4](./SPAPI_RATE_LIMITING.md) 与 §8.2。

---

## 5. Catalog 请求：`search_catalog_items`

**入口：** `Spapi.search_catalog_items(asins, marketplace)`  
**业务调用方：** `SpapiUpdateCatalogItemsTask.search_catalog_items()`  
**Amazon API：** Catalog Items **searchCatalogItems**（2022-04-01）

### 5.1 请求参数

```python
params = {
    'marketplaceIds': [market_id],
    'includedData': 'summaries,attributes,dimensions,identifiers,images,productTypes,relationships,salesRanks,classifications',
    'locale': locale,                    # 按 marketplace 选择
    'identifiers': ','.join(asins),      # 最多 20 个 ASIN
    'identifiersType': 'ASIN',
}
items = catalog_api.search_catalog_items(**params)
```

也支持 `search_type='keywords'` 时用 `keywords` 而非 `identifiers`（本项目 task 默认 identifiers）。

### 5.2 原始响应

`response.payload` 含 `items` 数组，每个 item 含：

- `asin`
- `summaries`, `attributes`, `dimensions`, `images`, `salesRanks`, `classifications`, …

若单条有 `Error` 字段，parser 会打日志并跳过。

### 5.3 转换：`SpapiCatalogItemsParser.parse()`

**文件：** `em_tasks/spapi/spapi_catalog_items_parser.py`

输出 **dict[asin → product_doc]**，主要字段：

| 字段 | 来源 |
|------|------|
| `asin`, `title`, `brand` | attributes / summaries |
| `weight`, `lwh` | dimensions 换算（pint 单位库） |
| `sales_rank`, `sales_ranks` | salesRanks |
| `top_category`, `second_category`, `third_category`, `categories` | classifications 树 |
| `images` | 图片 URL 列表 |
| `item_dimensions`, `item_package_weight`, … | attributes 扩展 |
| 原始块 | `summaries`, `attributes`, `dimensions` 等保留 |

### 5.4 写入 ES

`SpapiUpdateCatalogItemsTask.run()`：

1. `ProductService.save_products('amz_products_api_{mp}_v2', docs)`
2. 请求了但 API 未返回的 ASIN → `amz_products_missing`（`_id = "{mp}:{asin}"`）

---

## 6. 重试与异常

### 6.1 异常分类

**文件：** `em_tasks/spapi/__init__.py`

```python
exceptions_to_retry = (
    SellingApiRequestThrottledException,      # 429 限流
    SellingApiServerException,                # 5xx
    SellingApiTemporarilyUnavailableException,
    SellingApiStateConflictException,
)

exceptions_not_retry = (
    SellingApiNotFoundException,
    SellingApiForbiddenException,             # 403 权限
    SellingApiTooLargeException,
    SellingApiUnsupportedFormatException,
)
```

### 6.2 三层重试

```mermaid
flowchart TD
    A[Spapi 方法内部] -->|exceptions_to_retry| B["sleep(max_retries), 最多 12 次"]
    C[SpapiUpdate*Task.run] -->|exceptions_to_retry| D["sleep(3s) 循环"]
    E[Celery Task 包装] -->|Forbidden| F["Telegram + shutdown + Reject"]
    E -->|retry 类| G[Reject requeue]
    E -->|not_retry / 其他| H[Ignore]
```

| 层级 | 位置 | 行为 |
|------|------|------|
| Layer 1 | `Spapi.search_catalog_items` / `get_item_offers_batch` / `get_item_offers` | 最多 12 次，sleep 递减 |
| Layer 2 | `SpapiUpdateItemOffersTask` / `SpapiUpdateCatalogItemsTask` | `exceptions_to_retry` → sleep 3s 再调 Layer 1 |
| Layer 3 | `em_celery/tasks/spapi_update_*_task.py` | Celery `Reject` / `Ignore`、Telegram |

特殊：

- `SellingApiBadRequestException` 且 message 含 `invalid ASIN` → `SellingApiInvalidAsinException`
- `SellingApiForbiddenException` → Layer 1 sleep 3s（catalog）或 7s（offer）后抛出
- **Layer 1 的每次重试都是一次真实 HTTP，不受 Celery `rate_limit` 约束**（Layer 0 只计 task 启动）。所以“1 task = 1 HTTP”仅限成功路径；持续 429/5xx 时单任务可短时发出最多 12 次请求，实际 req/s 会高于 30/m（单条）或 6/m（batch）的设定值

---

## 7. 端到端示例（Offer）

```
1. Celery 收到 task: marketplace=us, asins=[B0A, B0B], condition=new

2. SpapiUpdateItemOffersTask.run()
   └─ spapi.get_item_offers_batch('us', ['B0A','B0B'], 'new')

3. Spapi 构造 2 条 batch GET → Products.get_item_offers_batch

4. SpItemOfferBatchConverter.convert(responses)
   └─ {
        'B0A': { asin, offers: [...], summary: '', time },
        'B0B': { asin, offers: [], summary: '', time },
      }

5. EsOfferService.save_item_offers(...)
   └─ bulk index → lowest_offer_listings_us_new
```

同步脚本 `spapi_fetch_item_offers_sync` 在第 2–5 步与 Worker **完全相同**，只是不经过 Celery。

---

## 8. 端到端示例（Catalog）

```
1. task: marketplace=de, asins=[B0C, ...]  (≤20)

2. SpapiUpdateCatalogItemsTask.run()
   └─ spapi.search_catalog_items(asins, marketplace='de')

3. CatalogItems.search_catalog_items(marketplaceIds, identifiers, includedData, locale)

4. SpapiCatalogItemsParser.parse(response)
   └─ { 'B0C': { asin, title, brand, weight, categories, ... } }

5. ProductService.save_products('amz_products_api_de_v2', [...])
   缺失 ASIN → amz_products_missing（_id = "{mp}:{asin}"）
```

---

## 9. 代码索引

| 主题 | 文件 |
|------|------|
| SP-API 封装 | `em_tasks/spapi/__init__.py` |
| Catalog 解析 | `em_tasks/spapi/spapi_catalog_items_parser.py` |
| Offer 转换 | `vendor/dropshipping/dropshipping/utils/offer_converters.py` |
| 底层 SDK wrapper | `vendor/dropshipping/dropshipping/spapi/` |
| Offer 业务 task | `em_tasks/tasks/spapi_update_item_offers_task.py` |
| Catalog 业务 task | `em_tasks/tasks/spapi_update_catalog_items_task.py` |
| Celery 包装 + 凭证 | `em_celery/tasks/base.py`、`em_celery/tasks/spapi_update_*_task.py` |
| 同步 CLI | `em_celery/tools/spapi_fetch_item_offers_sync.py` |
| 单 ASIN CLI | `em_celery/tools/spapi_fetch_item_offers.py` |
| Offer 写 ES | `vendor/dropshipping/dropshipping/utils/offer_services.py` |
| Catalog 写 ES | `em_tasks/utils/product_service.py` |

---

## 10. 常见问题

**Q：Offer 和 Catalog 用的是同一个 `Spapi` 实例吗？**  
A：是。每个 Worker 进程内 `BaseTask.spapi` 懒加载一个 `Spapi`，按 marketplace 缓存 Products / CatalogItems 客户端。

**Q：`condition=new` 和 SP-API 的 `ItemCondition=New` 关系？**  
A：task 层传小写 `new`；batch 请求里作为 `ItemCondition` 原样带给 API；写 ES 时索引名为 `lowest_offer_listings_{mp}_new`。

**Q：为什么 batch offer 的 `summary` 是空字符串？**  
A：`SpItemOfferBatchConverter` 里故意注释掉了 `payload.get('Summary')`，当前只持久化 `offers` 列表。

**Q：如何本地只测 SP-API 不写 Celery？**  
A：`spapi_fetch_item_offers_sync -m us -a B0XXX`，见 [SYNC_FETCH_OFFERS.md](./SYNC_FETCH_OFFERS.md)。

**Q：Rate limit 是多少？**  
A：Celery task 注解：`spapi_update_item_offers` **6/m**，`spapi_update_catalog_items` **2/s**（均为**每个 Worker 实例**独立 TokenBucket）。Amazon 429 由 Layer 1–3 重试处理。多机如何叠加，见 [SPAPI_RATE_LIMITING.md](./SPAPI_RATE_LIMITING.md)。
