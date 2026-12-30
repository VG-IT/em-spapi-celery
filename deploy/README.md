# VPS 部署指南（与 legacy em-celery 一致）

- 运行用户：**Admin**
- 配置文件：**`~/.em_celery/config.ini`**
- 日志目录：**`~/.em_celery/logs`**
- 代码目录：**`/home/Admin/em-spapi-celery`**
- systemd：**catalog / offer 两个 worker**；em-products 的实时报价检查由 offer worker 处理，目录补抓由 catalog worker 处理，都只消费、不发送

## 目录布局

```
/home/Admin/em-spapi-celery/     # 应用代码 + .venv
/home/Admin/.em_celery/
  config.ini                    # SP-API、ES（broker 用 BROKER_URL 环境变量）
  logs/                         # CLI 文件日志（可选）
  data/                         # 运行时数据
/etc/conf.d/em_celery           # systemd EnvironmentFile（与 legacy 一致）
```

## 监听哪些 Redis 队列

**推荐：在 `/etc/conf.d/em_celery` 配置**（每次 worker 启动时读取）：

```ini
CELERY_CATALOG_QUEUES=SpapiCatalogItemsUpdate_US,SpapiCatalogItemsUpdate_UK
CELERY_CATALOG_CONCURRENCY=2

CELERY_OFFER_QUEUES=SpapiItemOffersUpdate_US,SpapiItemOffersUpdate_UK,SpapiSingleItemOfferUpdate_US,SpapiSingleItemOfferUpdate_UK
CELERY_OFFER_CONCURRENCY=1   # 写更大也按 1 跑（启动时记一条警告）
```

> offer task 的 `rate_limit='6/m'` 是**每进程** 0.1 req/s，所以并发 4 会变成 0.4 req/s，容易触 429。`deploy/conf.d/em_celery.example` 用 `1`；要调高请先看 `docs/SPAPI_RATE_LIMITING.md`。

也支持 legacy 合并写法（会按队列名前缀自动拆分）：

```ini
CELERY_QUEUES=SpapiCatalogItemsUpdate_US,SpapiItemOffersUpdate_US,SpapiCatalogItemsUpdate_UK,SpapiItemOffersUpdate_UK,SpapiSingleItemOfferUpdate_US,SpapiSingleItemOfferUpdate_UK
CELERY_CONCURRENCY=2
```

改完后重启对应 worker 即可。

```bash
sudo systemctl restart em-spapi-celery-catalog-worker em-spapi-celery-offer-worker
```

## 挂到旧队列

1. `BROKER_URL` 在 `/etc/conf.d/em_celery`（systemd EnvironmentFile）
2. 队列名写在 `/etc/conf.d/em_celery`（见上）

Sender 继续用旧机器上的 em-celery 工具发任务。

## 实时报价检查与目录补抓（em-products）

em-ops 在 em-products 里排队要检查的报价和要补抓的商品目录。派单在 [amz-offers-task-sender](https://github.com/VG-IT/amz-offers-task-sender)（`amz_live_dispatch`，只在一台机器上跑，cron 每分钟一轮）：从 em-products 领一批，按市场投到共享 Redis 上的队列；本机 worker 用本机 `[spapi]` 凭证调 SP-API，结果直接回写 em-products。em-celery / em-tasks 已弃用。本项目只支持 Amazon SP-API，不处理 eBay。

| 单元 | 队列 | 任务 |
|------|------|------|
| `em-spapi-celery-offer-worker` | `SpapiSingleItemOfferUpdate_<MP>`，优先级 0（队列本身的 Redis list，无后缀） | `live_offer_check_spapi`（每条消息 1 个 ASIN，getItemOffers，不用 getItemOffersBatch） |
| `em-spapi-celery-offer-worker` | `SpapiSingleItemOfferUpdate_<MP>`，优先级 1（`:1`） | `bulk_offer_check_spapi`（批量检查，如 em-ops 建预选库：每条消息最多 20 个 ASIN，一次 getItemOffersBatch） |
| `em-spapi-celery-catalog-worker` | `SpapiCatalogItemsUpdate_<MP>`，优先级 0（队列本身的 Redis list，无后缀），批量的为优先级 1（`:1`） | `spapi_catalog_fill`（每条消息最多 20 个 ASIN，与 bulk catalog 写同一个 `amz_products_api_<mp>_v2` 索引） |
| `em-spapi-celery-catalog-worker` | `SpapiCatalogItemsUpdate_<MP>`，优先级 1（`:1`） | `spapi_catalog_search`（每条消息一个关键词搜索，最多 50 页、开始 10 分钟后不再翻页，搜到的商品写进同一个索引，ASIN 回报给 em-products） |

- 实时报价检查没有单独的队列和 worker：派单把每个检查作为一条优先级 0（最高）的消息投到单 ASIN 报价队列，offer worker 先取它们，再取 `:1`–`:9` 的单 ASIN 刷新（本项目的发送器默认 9）。`CELERY_OFFER_QUEUES` 必须包含派单会发来的每个市场的 `SpapiSingleItemOfferUpdate_<MP>`。
- getItemOffers 配额 0.5 次/秒、burst 1：进程内所有 getItemOffers 请求（实时检查和单 ASIN 刷新）共用一个节流器，间隔至少 2 秒。offer worker 并发保持 1。
- 批量检查在所有实时检查之后、所有刷新之前。它们走单 ASIN 队列而不是 `SpapiItemOffersUpdate_<MP>`：消费单 ASIN 队列的机器都配好了 `[em_products]`，能回写结果；定时报价刷新的发送器也会清空 `SpapiItemOffersUpdate_<MP>`。getItemOffersBatch 配额 0.1 次/秒、burst 1：进程内批量检查和 bulk 刷新共用一个 `rate_limit` 令牌桶和一个节流器，间隔至少 10 秒，所以有批量检查时 bulk 刷新会相应变慢。
- 上线顺序：em-products（含迁移）→ 所有消费 `SpapiSingleItemOfferUpdate_<MP>` 的机器 → 派单机 → em-ops。旧版本的 worker 不认识 `bulk_offer_check_spapi`，消息会被丢弃，检查要等 30 分钟租约到期才重新排队；旧版本的 em-products 不区分批量和实时，派单机会把实时检查当成批量的派出去。
- 目录补抓也没有单独的队列和 worker：派单以优先级 0 投到 bulk catalog 队列，catalog worker 先取它们，再取 `:9` 的 bulk 刷新。`CELERY_CATALOG_QUEUES` 必须包含派单会发来的每个市场的 `SpapiCatalogItemsUpdate_<MP>`。
- `config.ini` 需要 `[em_products] base_url / token`；`[catalog_fill] max_retries`（默认 3）是限流重试次数，超过后把这批行释放回 em-products。
- 先确认 offer worker 已在消费这些市场的 `SpapiSingleItemOfferUpdate_<MP>`、catalog worker 已在消费 `SpapiCatalogItemsUpdate_<MP>`，再在 amz-offers-task-sender 派单机 config 的 `[live_dispatch] spapi_marketplaces` 里加上这些市场；反过来会让这些市场的检查一直卡在 pending。

```bash
sudo systemctl restart em-spapi-celery-offer-worker em-spapi-celery-catalog-worker
journalctl -u em-spapi-celery-offer-worker -f
```

## 来源报价上报（source offers）

offer worker 每次单 ASIN 刷新（`spapi_update_single_item_offer`，队列 `SpapiSingleItemOfferUpdate_<MP>`）写完 ES 后，可以把这个 ASIN 的摘要（有货价格 / 缺货 / 下架）报给 em-products（`POST /api/v1/source_offers`，origin `live`），em-ops 据此跟进来源变动。bulk 批量刷新不上报。默认开启（`[source_offers]` 不写也开启，设 `report_enabled = false` 关闭），但需要 `[em_products]` 的 `base_url`，没配则只记一条警告、不上报；上报失败只记日志，不影响刷新，失败后暂停 60 秒。

```ini
[source_offers]
report_enabled = true
timeout = 5

[em_products]
base_url = https://<em-products host>
token = <EM_PRODUCTS_API_TOKEN>
```

改完重启 `em-spapi-celery-offer-worker`。开关按主机生效，覆盖本机 offer worker 的所有市场。响应里没有提到的 ASIN 不会被当成缺货上报。

## 安装

代码用 **git** 管理在 `/home/Admin/em-spapi-celery`；`install.sh` 只装依赖和 systemd，**不再 rsync**。

```bash
# 需已存在 Admin 用户（install.sh 会自动安装 uv）
sudo -u Admin git clone <repo-url> /home/Admin/em-spapi-celery
sudo /home/Admin/em-spapi-celery/deploy/install.sh

sudo -u Admin nano /home/Admin/.em_celery/config.ini
sudo nano /etc/conf.d/em_celery
sudo systemctl enable --now em-spapi-celery-catalog-worker em-spapi-celery-offer-worker
```

## systemd 服务

| 单元 | 队列来源 |
|------|----------|
| `em-spapi-celery-catalog-worker` | `CELERY_CATALOG_QUEUES`（或拆分后的 `CELERY_QUEUES`） |
| `em-spapi-celery-offer-worker` | `CELERY_OFFER_QUEUES`（或拆分后的 `CELERY_QUEUES`） |

```bash
systemctl status em-spapi-celery-catalog-worker em-spapi-celery-offer-worker
journalctl -u em-spapi-celery-catalog-worker -f
journalctl -u em-spapi-celery-offer-worker -f
```

改 `config.ini` 后重启对应服务。

## 配置

**config.ini**：固定路径 `~/.em_celery/config.ini`（Admin 用户 home 下）

**EnvironmentFile**：`/etc/conf.d/em_celery`（`BROKER_URL`、队列、并发等）

## 升级

```bash
cd /home/Admin/em-spapi-celery
sudo -u Admin git pull
sudo -u Admin uv sync --no-dev
sudo systemctl restart em-spapi-celery-catalog-worker em-spapi-celery-offer-worker
```

## 安全提示

- 勿将 `config.ini` 提交 git
- 建议 `chmod 640 ~/.em_celery/config.ini`
