# VM 账号 / 区域 / 卖场 树状报告

生成时间（UTC）：2026-12-16 14:57

数据来源：
- 卖场/队列清单：`ansible/vm_marketplaces.tsv`（2026-12-15/16 全量核对自各 VM `/etc/conf.d/em_celery`）
- 账号身份：只读读取各 VM `/home/Admin/.em_celery/config.ini` 的 `[spapi] lwa_refresh_token` 与 `lwa_client_id` 用于去重统计，报告中不输出任何凭据或摘要
- 统计范围：列表中的 23 台 VM 中，剔除 `mi01us`（无 config、无 worker unit）；纳入 22 台活跃 VM（`beijing-eu` 于 2026-12-24 按 tsv 补入，见备注）
- 口径：`账号` = 不同的 `lwa_refresh_token`（Seller Partner 授权身份）；`应用` = `lwa_client_id`（Developer App）；`卖场` = 队列配置中的 marketplace 代码

## 1. 树状结构（区域 → 账号 → 卖场）

```text
集群（22 个活跃 VM / 22 个账号 / 18 个卖场 / 3 个区域）
├── 北美 (NA)：8 个账号 / 4 个卖场 / 22 条账号-卖场关系
│   ├── 账号 c1003
│   │   ├── US
│   │   └── MX
│   ├── 账号 c630us
│   │   ├── US
│   │   ├── CA
│   │   ├── MX
│   │   └── BR
│   ├── 账号 c810us
│   │   └── US
│   ├── 账号 c845us
│   │   ├── US
│   │   ├── CA
│   │   ├── MX
│   │   └── BR
│   ├── 账号 ga03-na（与 ga03-jp 共用 Developer App）
│   │   ├── US
│   │   ├── CA
│   │   └── MX
│   ├── 账号 pl087（与 pl087eu 共用 Developer App）
│   │   ├── US
│   │   ├── MX
│   │   └── BR
│   ├── 账号 pl089-us
│   │   ├── US
│   │   └── CA
│   └── 账号 pl099usmx（与 pl099uk 共用 Developer App）
│       ├── US
│       ├── CA
│       └── MX
├── 欧洲/中东/印度 (EU)：11 个账号 / 11 个卖场 / 34 条账号-卖场关系
│   ├── 账号 beijing-eu
│   │   ├── FR
│   │   ├── NL
│   │   ├── PL
│   │   └── BE
│   ├── 账号 ga01eu
│   │   ├── UK
│   │   ├── DE
│   │   ├── FR
│   │   └── NL
│   ├── 账号 in-api
│   │   └── IN
│   ├── 账号 mi01eu
│   │   ├── BE
│   │   ├── PL
│   │   ├── IT
│   │   ├── UK
│   │   ├── DE
│   │   ├── NL
│   │   └── FR
│   ├── 账号 pl087eu（与 pl087 共用 Developer App）
│   │   ├── DE
│   │   └── UK
│   ├── 账号 pl099uk（与 pl099usmx 共用 Developer App）
│   │   ├── DE
│   │   ├── UK
│   │   └── IT
│   ├── 账号 pl119eu
│   │   ├── DE
│   │   └── UK
│   ├── 账号 pl125（与 pl125-au 共用 Developer App）
│   │   ├── FR
│   │   ├── UK
│   │   ├── DE
│   │   ├── IT
│   │   └── ES
│   ├── 账号 sae
│   │   └── AE
│   ├── 账号 t003-eu
│   │   ├── DE
│   │   ├── UK
│   │   ├── FR
│   │   └── ES
│   └── 账号 tr
│       └── TR
└── 远东 (FE)：3 个账号 / 3 个卖场 / 3 条账号-卖场关系
    ├── 账号 ga03-jp（与 ga03-na 共用 Developer App）
    │   └── JP
    ├── 账号 pl103
    │   └── SG
    └── 账号 pl125-au（与 pl125 共用 Developer App）
        └── AU
```

## 2. API 限额共享关系

- **同一账号（同一 VM、同一 `refresh_token`）下的所有国家/卖场共享同一个 SP-API account-application 配额桶**。Amazon 按 `Selling Partner + Developer App` 配对计桶，不按国家/站点拆分；因此同一账号下的多个国家会争抢同一份配额。本报告中每个账号节点下的国家均属于同一区域。
- **不同账号默认不共享 account-application 桶**（各自 `refresh_token` 不同）；但本环境有 4 个 Developer App (`client_id`) 被 2 个账号共用，涉及 per-application 限额时会同 App 共享：
  - 共享 App：pl087, pl087eu
  - 共享 App：pl125, pl125-au
  - 共享 App：ga03-jp, ga03-na
  - 共享 App：pl099uk, pl099usmx
- 同区域内不同账号的国家集合存在重叠（例如 US 由 8 个账号同时消费、UK/DE 由 7 个账号同时消费）；这些是不同账号的独立配额桶，但发送到同名队列的任务可能被任一监听该队列的账号 worker 消费，实际执行账号取决于队列竞争结果。

## 3. 统计汇总

| 指标 | 数值 |
|---|---:|
| 活跃 VM 数 | 22 |
| 账号数（唯一 `refresh_token`） | 22（`beijing-eu` 暂按独立账号计，待核对） |
| Developer App 数（唯一 `client_id`） | 17（未含 `beijing-eu`，待核对） |
| 区域数 | 3 |
| 唯一卖场数 | 18 |
| 账号-卖场关系数（VM × 卖场） | 59 |
| 队列订阅总数（每个账号-卖场 3 条） | 177 |
| 唯一队列名数（18 卖场 × 3 类） | 54 |

### 3.1 按区域

| 区域 | 账号数 | 卖场数 | 账号-卖场关系数 | 卖场列表 |
|---|---:|---:|---:|---|
| 北美 (NA) | 8 | 4 | 22 | BR, CA, MX, US |
| 欧洲/中东/印度 (EU) | 11 | 11 | 34 | AE, BE, DE, ES, FR, IN, IT, NL, PL, TR, UK |
| 远东 (FE) | 3 | 3 | 3 | AU, JP, SG |

### 3.2 按卖场（该卖场被多少个账号消费）

| 卖场 | 区域 | 账号数 | 账号列表 |
|---|---|---:|---|
| US | NA | 8 | c1003, c630us, c810us, c845us, ga03-na, pl087, pl089-us, pl099usmx |
| DE | EU | 7 | ga01eu, mi01eu, pl087eu, pl099uk, pl119eu, pl125, t003-eu |
| UK | EU | 7 | ga01eu, mi01eu, pl087eu, pl099uk, pl119eu, pl125, t003-eu |
| MX | NA | 6 | c1003, c630us, c845us, ga03-na, pl087, pl099usmx |
| CA | NA | 5 | c630us, c845us, ga03-na, pl089-us, pl099usmx |
| FR | EU | 5 | beijing-eu, ga01eu, mi01eu, pl125, t003-eu |
| BR | NA | 3 | c630us, c845us, pl087 |
| IT | EU | 3 | mi01eu, pl099uk, pl125 |
| NL | EU | 3 | beijing-eu, ga01eu, mi01eu |
| BE | EU | 2 | beijing-eu, mi01eu |
| ES | EU | 2 | pl125, t003-eu |
| PL | EU | 2 | beijing-eu, mi01eu |
| AE | EU | 1 | sae |
| AU | FE | 1 | pl125-au |
| IN | EU | 1 | in-api |
| JP | FE | 1 | ga03-jp |
| SG | FE | 1 | pl103 |
| TR | EU | 1 | tr |

### 3.3 按账号（VM）

| 账号/主机 | IP | 区域 | 卖场数 | 卖场 |
|---|---|---|---:|---|
| beijing-eu | <vm-ip> | EU | 4 | FR, NL, PL, BE |
| ga01eu | <vm-ip> | EU | 4 | UK, DE, FR, NL |
| in-api | <vm-ip> | EU | 1 | IN |
| mi01eu | <vm-ip> | EU | 7 | BE, PL, IT, UK, DE, NL, FR |
| pl087eu | <vm-ip> | EU | 2 | DE, UK |
| pl099uk | <vm-ip> | EU | 3 | DE, UK, IT |
| pl119eu | <vm-ip> | EU | 2 | DE, UK |
| pl125 | <vm-ip> | EU | 5 | FR, UK, DE, IT, ES |
| sae | <vm-ip> | EU | 1 | AE |
| t003-eu | <vm-ip> | EU | 4 | DE, UK, FR, ES |
| tr | <vm-ip> | EU | 1 | TR |
| ga03-jp | <vm-ip> | FE | 1 | JP |
| pl103 | <vm-ip> | FE | 1 | SG |
| pl125-au | <vm-ip> | FE | 1 | AU |
| c1003 | <vm-ip> | NA | 2 | US, MX |
| c630us | <vm-ip> | NA | 4 | US, CA, MX, BR |
| c810us | <vm-ip> | NA | 1 | US |
| c845us | <vm-ip> | NA | 4 | US, CA, MX, BR |
| ga03-na | <vm-ip> | NA | 3 | US, CA, MX |
| pl087 | <vm-ip> | NA | 3 | US, MX, BR |
| pl089-us | <vm-ip> | NA | 2 | US, CA |
| pl099usmx | <vm-ip> | NA | 3 | US, CA, MX |

## 4. 备注

- `beijing-eu`（<vm-ip>）于 2026-12-24 补入。已登录核对：catalog / offers / single offer 三类队列（FR, NL, PL, BE）齐全，两个 worker 均为 active + enabled。未读取授权配置，`refresh_token` 是否独立、是否共用 Developer App 仍待确认。
- `mi01us`（原 IP <vm-ip>）：2026-12-24 查 GCP 实例状态为 TERMINATED（已关机）；此前核对时无 `config.ini`、无 `/etc/conf.d/em_celery`、无 worker unit，未计入账号/卖场统计。
- `t003-eu`（<vm-ip>）已纳入账号/卖场统计，队列已完整；其代码仍为 `d6ea654`，尚未完成最新代码更新/重启（受 sudo/SSH 权限阻塞）。
- `pl103` 配置由 Ansible 模板管理，手工变更需回写 Ansible 配置，避免后续重跑覆盖。
- 2026-12-24 实测：22 台 VM 的 catalog / offer worker 全部 active（含此前 inactive 的 `c630us` catalog worker）；`mi01eu`、`pl125-au` 两个 unit 仍为 disabled，重启后不会自动拉起。
- 旧版 em-celery 残留（2026-12-24 实测，不计入统计）：`in-api` 的旧 `celery.service`（IN，此前与新 worker 同时消费 catalog / offer 队列）、`ali-veregloria153` 的 `celery_catalog.service`（UK，此前反复崩溃重启约 247 万次）和 `ali-eli` 的 `celery.service`（JP，此前为 failed）均已于 2026-12-24 停止并 disable。
- 本报告不包含任何明文 `BROKER_URL`、LWA secret、密码或 refresh_token，也不展示凭据摘要。
