# 计划：为所有 VM 的 offer worker 补齐 `SpapiSingleItemOfferUpdate_{MP}` 队列

目标：
1. 每台 VM 先拉取 `/home/Admin/em-spapi-celery` 最新代码并同步依赖。
2. 每个 VM 的 `/etc/conf.d/em_celery` 中，`CELERY_OFFER_QUEUES` 在原有
   `SpapiItemOffersUpdate_{MP}` 卖场的基础上，追加对应的
   `SpapiSingleItemOfferUpdate_{MP}`，保证单条 offer 异步任务（`spapi_fetch_item_offers`）
   不会静默堆积在无人消费的 Redis 队列里。
3. 代码与配置修改完成后，重启 `em-spapi-celery-offer-worker` 使两者生效；catalog worker
   用 `systemctl try-restart` 一并重启（仅重启正在运行的实例），避免其在已替换的源码/`.venv`
   上继续运行旧进程。

数据来源：`ansible/vm_marketplaces.tsv`（2026-12-15 从各 VM 读取 `/etc/conf.d/em_celery` 导出）。
队列命名规则来自 `em_celery/tools/spapi_fetch_item_offers.py`。

## 1. 现状与目标变更清单

| VM IP | Host | 原有 offer 卖场 | 本次需新增的队列 |
|---|---|---|---|
| <vm-ip> | c1003 | US, MX | `SpapiSingleItemOfferUpdate_US`, `SpapiSingleItemOfferUpdate_MX` |
| <vm-ip> | c630us | US, CA, MX, BR | `SpapiSingleItemOfferUpdate_US`, `SpapiSingleItemOfferUpdate_CA`, `SpapiSingleItemOfferUpdate_MX`, `SpapiSingleItemOfferUpdate_BR` |
| <vm-ip> | c810us | US | `SpapiSingleItemOfferUpdate_US` |
| <vm-ip> | c845us | US, CA, MX, BR | `SpapiSingleItemOfferUpdate_US`, `SpapiSingleItemOfferUpdate_CA`, `SpapiSingleItemOfferUpdate_MX`, `SpapiSingleItemOfferUpdate_BR` |
| <vm-ip> | ga01eu | UK, DE, FR, NL | `SpapiSingleItemOfferUpdate_UK`, `SpapiSingleItemOfferUpdate_DE`, `SpapiSingleItemOfferUpdate_FR`, `SpapiSingleItemOfferUpdate_NL` |
| <vm-ip> | ga03-jp | JP | `SpapiSingleItemOfferUpdate_JP` |
| <vm-ip> | ga03-na | US, CA, MX | `SpapiSingleItemOfferUpdate_US`, `SpapiSingleItemOfferUpdate_CA`, `SpapiSingleItemOfferUpdate_MX` |
| <vm-ip> | in-api | IN | `SpapiSingleItemOfferUpdate_IN` |
| <vm-ip> | mi01eu | BE, PL, IT, UK, DE, NL, FR | `SpapiSingleItemOfferUpdate_BE`, `SpapiSingleItemOfferUpdate_PL`, `SpapiSingleItemOfferUpdate_IT`, `SpapiSingleItemOfferUpdate_UK`, `SpapiSingleItemOfferUpdate_DE`, `SpapiSingleItemOfferUpdate_NL`, `SpapiSingleItemOfferUpdate_FR` |
| <vm-ip> | mi01us | — | **跳过**：无 `/etc/conf.d/em_celery`，worker unit 未安装 |
| <vm-ip> | pl087 | US, MX, BR | `SpapiSingleItemOfferUpdate_MX`, `SpapiSingleItemOfferUpdate_BR`（已有 `..._US`） |
| <vm-ip> | pl087eu | DE, UK | `SpapiSingleItemOfferUpdate_DE`, `SpapiSingleItemOfferUpdate_UK` |
| <vm-ip> | pl089-us | US, CA | 无需变更（已全部存在） |
| <vm-ip> | pl099uk | DE, UK, IT | `SpapiSingleItemOfferUpdate_DE`, `SpapiSingleItemOfferUpdate_UK`, `SpapiSingleItemOfferUpdate_IT` |
| <vm-ip> | pl099usmx | US, CA, MX | `SpapiSingleItemOfferUpdate_US`, `SpapiSingleItemOfferUpdate_CA`, `SpapiSingleItemOfferUpdate_MX` |
| <vm-ip> | pl103 | SG | `SpapiSingleItemOfferUpdate_SG` |
| <vm-ip> | pl119eu | DE, UK | 无需变更（已全部存在） |
| <vm-ip> | pl125 | FR, UK, DE, IT, ES | `SpapiSingleItemOfferUpdate_FR`, `SpapiSingleItemOfferUpdate_UK`, `SpapiSingleItemOfferUpdate_DE`, `SpapiSingleItemOfferUpdate_IT`, `SpapiSingleItemOfferUpdate_ES` |
| <vm-ip> | pl125-au | AU | `SpapiSingleItemOfferUpdate_AU` |
| <vm-ip> | sae | AE | `SpapiSingleItemOfferUpdate_AE` |
| <vm-ip> | t003-eu | DE, UK, FR, ES | 无需变更（已全部存在） |
| <vm-ip> | tr | TR | `SpapiSingleItemOfferUpdate_TR` |

汇总：需要修改队列配置 **18 台**；队列已完整 **3 台**（`pl089-us`、`pl119eu`、`t003-eu`，
仍需拉取最新代码、同步依赖并重启 offer worker）；`mi01us` 跳过；`c630us` 的 catalog worker
当前 inactive（不在本计划范围内，仅记录）。

## 0. 审计发现（2026-12-15 只读核对）

- **阻塞项 — `t003-eu`（<vm-ip>）**：`sky` 用户 `sudo -n` 需要密码，`Admin` SSH 用现有
  本地 key 登录被拒；无法修改 `/etc/conf.d/em_celery`、以 `Admin` 执行 `git pull`/`uv sync`
  或重启 worker。该机当前队列已完整（`main` 在 `d6ea654`），但代码更新/重启需先解决权限。
- **分支例外 — `pl087`（<vm-ip>）**：当前在 `feat/spapi-single-item-offers`
  （`f6f72b2`），不是 `main`；工作区干净，`main` 为 `e8a21bb`，两者都在 `origin/main`
  （`52ed6f6`）历史中。执行前先切换：
  `sudo -n -u Admin git -C /home/Admin/em-spapi-celery checkout main`，再执行后续 pull。
- **配置文件属主/权限已记录**：`pl103`、`pl125` 为 `root:Admin 640`，其余可访问主机为
  `root:root 644`。3.2 的脚本已保留原 owner/group/mode；禁止统一写成 `root:root 640` 或
  `install -m 640`，否则 `Admin` 无法 `source /etc/conf.d/em_celery`。
- **Ansible 托管漂移**：`pl103` 配置文件头部标注由 Ansible 模板管理；本次手工修改后需同步
  Ansible 侧 inventory/host_vars，否则后续重跑 playbook 可能覆盖。
- **代码事实**：所有可访问主机工作区干净，当前 HEAD 均为 `origin/main`（`52ed6f6`）的祖先；
  `uv` 版本跨度为 `0.11.26`–`0.13.9`，Canary 需验证 `uv sync --no-dev` 在旧版本上可执行。
- **catalog 重启范围**：本计划在 3.1 增加了 `systemctl try-restart em-spapi-celery-catalog-worker`，
  超出了原始“只重启 offer worker”的要求；这是为了避免共用源码/`.venv` 被替换后 catalog 继续运行旧进程。
  执行前需明确确认是否接受这一扩展；`c630us` 的 catalog 为 inactive，`try-restart` 不会拉起它。
- **配置编辑脚本**：已落为独立文件 `deploy/bin/add_single_offer_queues.py`（默认 dry-run，`--apply`
  写入，保留文件权限），经 `ssh ... 'sudo -n python3 -' < 脚本` 的标准输入传给远端，
  不再把脚本内容嵌在双引号本地命令里（那样会被本地 shell 破坏引号并展开 `$`）。

## 2. 执行前检查（只读）

1. 确认当前 SSH 通路：当前可用的是 `sky` + `~/.ssh/google_compute_engine`；
   `Admin` 用现有本地 key 登录被拒，执行前需确认是否有可用的 `Admin` key 或继续使用有 sudo 权限的账号。
   逐台确认 `sudo -n true` 成功；`t003-eu` 当前失败，作为阻塞项单独跟踪。
2. 逐台确认 `offer worker` 状态与配置文件权限：
   - `systemctl is-active em-spapi-celery-offer-worker`
   - `sudo ls -l /etc/conf.d/em_celery`
   - 读取现有 `CELERY_OFFER_QUEUES` 作为备份基线，确认与 `ansible/vm_marketplaces.tsv` 一致。
3. 逐台确认代码目录与 git 工作区状态（只读）：
   - `/home/Admin/em-spapi-celery` 存在，运行用户为 `Admin`，`uv` 可执行（`/home/Admin/.local/bin/uv`），`.venv` 存在。
   - 当前分支应为 `main`，工作区干净（`git status --porcelain` 为空）。已知例外：`pl087` 当前在
     `feat/spapi-single-item-offers`，执行时先 `checkout main`。若有本地未提交修改或未知分支，**停止该主机**并先人工处理，不要强行 `reset`/`stash`。
   - 记录当前 `HEAD` commit hash，用于回滚和升级审计。
4. 对每台主机先做 dry-run：只打印“代码旧 commit → 新 commit”和“配置原值 → 目标值”的 diff，不写入。
5. 逐台审阅本次拉取的代码范围（各 VM 当前版本未知，`git pull` 带来的可能不止 single-offer 改动）：
   - `sudo -n -u Admin git -C ${REPO} log --oneline <OLD_SHA>..origin/main`
   - `sudo -n -u Admin git -C ${REPO} diff --stat <OLD_SHA>..origin/main -- uv.lock pyproject.toml em_tasks/ em_celery/ vendor/`
   - 重点确认 catalog 路径（`em_tasks/tasks/spapi_update_catalog_items_task.py`、`em_celery/tasks/`）
     与依赖（`uv.lock`）的变化可以接受；catalog worker 会随本计划一起重启（见 3.1）。
6. 记录 `/etc/conf.d/em_celery` 的 owner/group/mode（`sudo stat -c '%U:%G %a' /etc/conf.d/em_celery`），
   写入后必须与此一致（见 3.2）。

## 3. 修改规则

### 3.1 代码更新规则

- 使用 `Admin` 用户操作代码目录：`sudo -n -u Admin git -C /home/Admin/em-spapi-celery ...`。
- 拉取方式固定为 fast-forward，禁止产生 merge commit：
  `git fetch origin` → `git pull --ff-only origin main`。
- 若代码目录有未提交修改、分支不是 `main`、或无法 fast-forward，记录并跳过该主机，不强行覆盖。
  已知例外：`pl087` 先由执行人确认工作区干净后 `checkout main`，再执行 `pull --ff-only origin main`。
- 拉取后在代码目录执行 `uv sync --no-dev`（按 `deploy/README.md` 升级流程），确保 `.venv` 与新 `pyproject.toml`/`uv.lock` 一致。
- 代码更新和配置修改都完成后，只重启一次 `em-spapi-celery-offer-worker`，并执行
  `systemctl try-restart em-spapi-celery-catalog-worker`。
  - 原因：`git pull` + `uv sync` 会替换 catalog worker 正在使用的源码与 `.venv`。不重启的话，
    catalog 进程会在新旧代码混杂的状态下懒加载模块；一旦崩溃，`Restart=on-failure` 会在不受控的
    时间点以新代码拉起。`deploy/README.md` 的升级流程也是两个 worker 一起重启。
  - 用 `try-restart` 而不是 `restart`：只重启当前 active 的实例，inactive 的（如 `c630us` 的
    catalog worker）保持 inactive，不会被本计划拉起。

### 3.2 队列配置修改规则

写入逻辑必须幂等，按 `CELERY_OFFER_QUEUES` 中已有的 `SpapiItemOffersUpdate_{MP}`
提取卖场集合，然后对每个卖场追加缺失的 `SpapiSingleItemOfferUpdate_{MP}`：

- 保留现有队列顺序和所有非 `SpapiItemOffersUpdate_*` 的既有条目（例如已存的
  `SpapiSingleItemOfferUpdate_*`），不删除、不重排。
- 不修改 `CELERY_CATALOG_QUEUES`、`BROKER_URL`、并发等其它配置。
- 只替换 `CELERY_OFFER_QUEUES=...` 这一行，其余文件内容原样保留。
- 文件中必须**恰好 1 行** `CELERY_OFFER_QUEUES=`，否则中止该主机、人工处理：
  - 0 行：主机可能使用 legacy `CELERY_QUEUES` 合并写法。此时新增 `CELERY_OFFER_QUEUES` 会覆盖
    按前缀拆分的结果（`runtime._env_queues` 中专用变量优先），改变 offer worker 的订阅，不能自动处理。
  - 多行：systemd 与 `source` 都取最后一行，无法判断意图。
- 值带引号（`"..."` / `'...'`）时中止，人工处理。
- 写前备份：`sudo -n cp -a /etc/conf.d/em_celery /etc/conf.d/em_celery.bak.$(date +%Y%m%d%H%M%S)`。
- 写入时在同目录创建临时文件，**复制原文件的 owner/group/mode** 后再 `os.replace` 原子替换，避免半写入。
  **禁止使用 `install -m 640`**：`install` 默认把文件改成 `root:root`，而 `run-worker.sh` 以
  `User=Admin` 运行，并在 `set -euo pipefail` 下 `source /etc/conf.d/em_celery`；若原文件是
  Admin 可读（如 `root:Admin 640`），改成 `root:root` 后 `source` 失败，worker 进入
  `Restart=on-failure` 崩溃循环。
- 写后检查：`CELERY_OFFER_QUEUES` 行内无重复项；新队列数量与预期一致；
  `stat -c '%U:%G %a'` 与写前记录一致。

脚本：`deploy/bin/add_single_offer_queues.py`（默认 dry-run 只打印 OLD/NEW/ADD，传 `--apply` 才写入；
中止时打印 `ABORT: ...` 并以非 0 退出）。在**本地仓库根目录**执行，脚本经 ssh 标准输入传给远端
`python3 -`：

```bash
$SSH 'sudo -n python3 - '        < deploy/bin/add_single_offer_queues.py   # dry-run
$SSH 'sudo -n python3 - --apply' < deploy/bin/add_single_offer_queues.py   # 写入
```

**禁止**把脚本内容贴进 `$SSH "sudo python3 - <<'PY' ... PY"`：外层双引号由本地 shell 解析，
脚本里的 `"` 会提前结束字符串，`$`/反引号也会在本地展开；heredoc 定界符的引号只在远端生效，挡不住本地这一层。
远端不需要拉取到新代码即可运行该脚本（它只依赖系统 `python3` 标准库）。

示例（`tr`）：
- 原：`SpapiItemOffersUpdate_TR`
- 新：`SpapiItemOffersUpdate_TR,SpapiSingleItemOfferUpdate_TR`

示例（`pl125`）：
- 原：`SpapiItemOffersUpdate_FR,SpapiItemOffersUpdate_UK,SpapiItemOffersUpdate_DE,SpapiItemOffersUpdate_IT,SpapiItemOffersUpdate_ES`
- 新：在原值末尾追加
  `SpapiSingleItemOfferUpdate_FR,SpapiSingleItemOfferUpdate_UK,SpapiSingleItemOfferUpdate_DE,SpapiSingleItemOfferUpdate_IT,SpapiSingleItemOfferUpdate_ES`

## 4. 分批执行计划

`CELERY_OFFER_QUEUES` 仅在服务启动时读取，代码也需要重启进程才会加载新版本，因此每台在完成
“拉取最新代码 + `uv sync --no-dev` + 修改配置”后统一重启一次 `em-spapi-celery-offer-worker`，
并 `try-restart` catalog worker（见 3.1）。
按批次执行，每批结束做验证再进入下一批。

### 批次 0 — 基线确认（只读）
- 对所有 18 台目标 VM 做 dry-run，生成 diff 汇总并与第 1 节表格人工核对。
- 确认无其它正在进行的发布或 worker 维护。

### 批次 1 — Canary（1 台）
- 选择 `tr`（<vm-ip>，单卖场 `TR`，风险最小）。
- 记录旧 commit → 备份配置 → 拉取最新代码 → `uv sync --no-dev` →
  追加 `SpapiSingleItemOfferUpdate_TR` → 重启 offer worker → `try-restart` catalog worker。
- 验证通过后观察一小段时间，再继续后续批次。

### 批次 2 — 单卖场 VM（3 台）
- `c810us`（US）
- `ga03-jp`（JP）
- `in-api`（IN）

### 批次 3 — 中小型多卖场 VM（6 台）
- `c1003`（US, MX）
- `pl087`（补 MX, BR；**当前在 feature 分支，先 `checkout main` 再 pull**）
- `pl087eu`（DE, UK）
- `pl099uk`（DE, UK, IT）
- `pl099usmx`（US, CA, MX）
- `pl103`（SG）

### 批次 4 — 大型多卖场 VM（8 台）
- `c630us`（US, CA, MX, BR）
- `c845us`（US, CA, MX, BR）
- `ga01eu`（UK, DE, FR, NL）
- `ga03-na`（US, CA, MX）
- `mi01eu`（BE, PL, IT, UK, DE, NL, FR）— 注意 offer worker 为 active 但 disabled
- `pl125`（FR, UK, DE, IT, ES）
- `pl125-au`（AU）— 注意 offer worker 为 active 但 disabled
- `sae`（AE）

### 批次 5 — 队列已完整但需更新代码（3 台）
- `pl089-us`、`pl119eu`：只读复核目标队列已全部存在（无需改配置）→
  记录旧 commit → 拉取最新代码 → `uv sync --no-dev` → 重启 `em-spapi-celery-offer-worker` →
  `try-restart` catalog worker。
  （若 `git rev-parse HEAD` 与 `origin/main` 相同且无依赖变化，可都不重启，记录即可。）
- `t003-eu`：**阻塞** — 队列已完整，但 `sky` 无免密 sudo 且 `Admin` SSH 登录被拒，
  无法执行 `git pull`/`uv sync`/重启；需先补齐可用权限后再执行。

### 跳过
- `mi01us`（<vm-ip>）：无配置文件且无 worker unit，待后续单独部署后再补。

## 5. 单台执行步骤模板

```bash
IP=<vm-ip>
SSH="ssh -o BatchMode=yes -o ConnectTimeout=10 -i ~/.ssh/google_compute_engine sky@${IP}"
REPO=/home/Admin/em-spapi-celery

# 0) 记录旧 commit；确认分支为 main 且工作区干净（有输出则停止）
$SSH "sudo -n -u Admin git -C ${REPO} rev-parse HEAD"
$SSH "sudo -n -u Admin git -C ${REPO} symbolic-ref --short HEAD"   # 必须为 main（pl087 先 checkout main）
$SSH "sudo -n -u Admin git -C ${REPO} status --porcelain"        # 必须为空
# 记录配置文件权限与 catalog worker 状态（写后/重启后比对）
$SSH "sudo -n stat -c '%U:%G %a' /etc/conf.d/em_celery"
$SSH 'systemctl is-active em-spapi-celery-catalog-worker'

# 1) 备份配置
$SSH 'sudo -n cp -a /etc/conf.d/em_celery /etc/conf.d/em_celery.bak.$(date +%Y%m%d%H%M%S)'

# 1.5) 审阅本次代码范围（见第 2 节第 5 条）
$SSH "sudo -n -u Admin git -C ${REPO} fetch origin"
$SSH "sudo -n -u Admin git -C ${REPO} log --oneline HEAD..origin/main"
$SSH "sudo -n -u Admin git -C ${REPO} diff --stat HEAD..origin/main -- uv.lock pyproject.toml em_tasks/ em_celery/ vendor/"

# 2) 拉取最新代码（fast-forward only）并同步依赖
$SSH "sudo -n -u Admin git -C ${REPO} pull --ff-only origin main"
$SSH "sudo -n -u Admin bash -lc 'cd ${REPO} && uv sync --no-dev'"

# 3) 幂等更新 CELERY_OFFER_QUEUES（在本地仓库根目录执行；先 dry-run 核对 OLD/NEW/ADD，再 --apply）
$SSH 'sudo -n python3 - '        < deploy/bin/add_single_offer_queues.py
$SSH 'sudo -n python3 - --apply' < deploy/bin/add_single_offer_queues.py

# 4) 检查代码新 commit、配置 diff、文件权限未变
$SSH "sudo -n -u Admin git -C ${REPO} rev-parse --short HEAD"
$SSH 'sudo -n grep "^CELERY_OFFER_QUEUES=" /etc/conf.d/em_celery'
$SSH "sudo -n stat -c '%U:%G %a' /etc/conf.d/em_celery"            # 必须与第 0 步一致
$SSH "sudo -n -u Admin test -r /etc/conf.d/em_celery && echo readable"  # 原先 Admin 可读则必须仍可读

# 5) 代码与配置改完后重启 offer worker（只重启一次）；catalog 仅在 active 时重启
$SSH 'sudo -n systemctl restart em-spapi-celery-offer-worker'
$SSH 'sudo -n systemctl try-restart em-spapi-celery-catalog-worker'

# 6) 验证服务与运行进程实际加载的队列
$SSH 'systemctl is-active em-spapi-celery-offer-worker'
$SSH 'systemctl is-active em-spapi-celery-catalog-worker'      # 必须与第 0 步一致
$SSH 'pid=$(systemctl show -p MainPID --value em-spapi-celery-offer-worker); sudo -n cat /proc/$pid/environ | tr "\0" "\n" | grep "^CELERY_OFFER_QUEUES="'

# 7) 重启后日志检查（等待至少 30 秒后执行）
$SSH 'sudo -n systemctl show -p NRestarts -p ActiveEnterTimestamp em-spapi-celery-offer-worker'
$SSH 'sudo -n journalctl -u em-spapi-celery-offer-worker --since "<restart-time>" --no-pager -n 200'
$SSH 'sudo -n journalctl -u em-spapi-celery-catalog-worker --since "<restart-time>" --no-pager -n 100'
$SSH 'sudo -n journalctl -u em-spapi-celery-offer-worker --since "<restart-time>" --no-pager | grep -iE "error|exception|traceback|critical|fatal|refused|denied" || true'
```

说明：模板中所有 `sudo` 均带 `-n`，需要密码时立即失败而不是挂起；
第 3 步只处理 `CELERY_OFFER_QUEUES` 行并保留其它内容与文件权限，脚本中止（`ABORT`、非 0 退出）时停止该主机；
`git pull --ff-only` 失败或 `git status --porcelain` 非空时立即停止该主机；
正式执行前先在 1 台 Canary 上确认代码更新、配置更新、依赖同步和重启整套流程。

## 6. 每批验证标准

- 代码目录 `HEAD` 已更新到 `origin/main`（`git rev-parse HEAD` == `git rev-parse origin/main`），
  且 `git status --porcelain` 仍为空、`.venv` 已执行 `uv sync --no-dev`。
- `systemctl is-active em-spapi-celery-offer-worker` 返回 `active`。
- `sudo grep '^CELERY_OFFER_QUEUES=' /etc/conf.d/em_celery` 包含全部目标
  `SpapiSingleItemOfferUpdate_{MP}` 且无重复。
- 重启后进程环境中的 `CELERY_OFFER_QUEUES` 与配置文件一致（注意 `/proc/<pid>/environ` 需用
  `sudo cat` 读取，不能把重定向放在 `sudo` 外面，否则 `sky` 会 Permission denied）。
- **重启后日志检查（必须执行）**：重启后等待至少 30 秒，再检查 journal：
  - `systemctl show -p NRestarts -p ActiveEnterTimestamp <unit>`：`NRestarts` 为 `0`（或与重启前一致），服务保持 active。
  - `sudo journalctl -u em-spapi-celery-offer-worker --since "<restart-time>" --no-pager` 中应看到：
    `Connected to redis://...`、启动 banner 的 `[queues]` 列出原队列与新增的
    `SpapiSingleItemOfferUpdate_{MP}`、`[tasks]` 包含 `spapi_update_single_item_offer`，以及
    `offer-worker@<host> ready.`。
  - 日志中不应出现 `ERROR` / `Exception` / `Traceback` / `critical` / `fatal` / `Connection refused` /
    `Permission denied` 等错误；已知无害警告（`python-telegram-bot` 使用 upstream urllib3、
    Elasticsearch 未启用安全认证）应区分，不作为失败。
  - 若目标队列暂无流量，`ready` + 队列/任务注册正确 + 无错误/无重启即通过；后续观察是否有任务日志。
  - catalog worker 同样检查重启后日志：`Connected to redis`、队列正确、`catalog-worker@<host> ready.`，
    无启动报错、无持续崩溃重启。
- `/etc/conf.d/em_celery` 的 owner/group/mode 与写前记录一致，Admin 的可读性未变。
- catalog worker 状态与执行前一致：原 active 的已重启且仍 active，
  `journalctl -u em-spapi-celery-catalog-worker -n 100 --no-pager` 无启动报错；原 inactive 的（`c630us`）仍 inactive。
- 对 `mi01eu`、`pl125-au` 额外确认重启后仍为 active（unit 仍 disabled，不改变开机行为）。

## 7. 回滚方案

单台配置异常时：
1. 找到最近备份 `/etc/conf.d/em_celery.bak.<timestamp>`。
2. `sudo cp -a <backup> /etc/conf.d/em_celery`。
3. `sudo systemctl restart em-spapi-celery-offer-worker`。
4. 验证服务 active 且原队列行恢复。

单台代码异常时（使用执行前记录的旧 commit hash）：
1. 确认工作区干净后，`sudo -n -u Admin git -C /home/Admin/em-spapi-celery checkout <OLD_SHA>`
   （或 `git reset --hard <OLD_SHA>`，仅在已确认无本地修改时使用）。
2. `sudo -n -u Admin bash -lc 'cd /home/Admin/em-spapi-celery && uv sync --no-dev'`
   恢复旧依赖环境。
3. 恢复配置备份（如本次也改了队列），再 `sudo systemctl restart em-spapi-celery-offer-worker`
   和 `sudo systemctl try-restart em-spapi-celery-catalog-worker`。
4. 验证两个 worker 状态与执行前一致、运行 commit 为旧版本、队列行为恢复。

批次级异常：停止后续批次，仅回滚当前批次主机；记录失败主机 IP、旧/新 commit、错误输出与
`journalctl` 片段。

## 8. 注意事项

- 本计划不写数据库/ES，不触发 SP-API；只更新 `/home/Admin/em-spapi-celery` 代码、
  改本机 systemd EnvironmentFile，重启 `em-spapi-celery-offer-worker` 并 `try-restart` catalog worker。
- 所有 21 台正常运行的 VM（18 台改队列 + 3 台仅改代码）都执行代码更新与
  `uv sync --no-dev`，并在代码或配置有变化后重启 offer worker、`try-restart` catalog worker。
- 代码升级流程按 `deploy/README.md`：`sudo -u Admin git pull`、`sudo -u Admin uv sync --no-dev`、
  重启 worker；本计划统一改成 `git fetch` + `git pull --ff-only origin main`，避免 merge commit。
- catalog worker 用 `try-restart`：代码与 `.venv` 已被替换，正在运行的 catalog 必须重启以加载一致的新代码；
  `c630us` 当前 catalog inactive，`try-restart` 不会拉起它，恢复它需另开计划。
- 不要在台账中导出或提交 `BROKER_URL` 等凭据；台账仅保留 IP / 卖场 / 队列名。
- `mi01us` 缺少 `/etc/conf.d/em_celery` 与 worker unit，本次跳过，后续需要单独部署并补拉代码。
- `pl103` 配置文件由 Ansible 模板管理，手工修改后需同步 Ansible 侧配置，避免下次 playbook 覆盖。
- `t003-eu` 在解决 sudo/SSH 权限前不能执行代码更新和重启，需单独跟踪。

## 9. 执行记录

| 时间 (UTC) | Host | IP | 代码 | 配置变更 | 结果 |
|---|---|---|---|---|---|
| 2026-12-15 22:51 | `tr` | <vm-ip> | `0e46959` → `52ed6f6` | `SpapiItemOffersUpdate_TR` → `SpapiItemOffersUpdate_TR,SpapiSingleItemOfferUpdate_TR` | 已通过（Canary） |
| 2026-12-15 22:56 | `c810us` | <vm-ip> | `e8a21bb` → `52ed6f6` | `SpapiItemOffersUpdate_US` → `SpapiItemOffersUpdate_US,SpapiSingleItemOfferUpdate_US` | 已通过 |
| 2026-12-15 22:59 | `ga03-jp` | <vm-ip> | `d6ea654` → `52ed6f6` | `SpapiItemOffersUpdate_JP` → `SpapiItemOffersUpdate_JP,SpapiSingleItemOfferUpdate_JP` | 已通过 |
| 2026-12-16 13:28 | `in-api` | <vm-ip> | `e8a21bb` → `52ed6f6` | `SpapiItemOffersUpdate_IN` → `SpapiItemOffersUpdate_IN,SpapiSingleItemOfferUpdate_IN` | 已通过 |
| 2026-12-16 13:42 | `c1003` | <vm-ip> | `0e46959` → `52ed6f6` | `SpapiItemOffersUpdate_US,SpapiItemOffersUpdate_MX` → 追加 `SpapiSingleItemOfferUpdate_US,SpapiSingleItemOfferUpdate_MX` | 已通过 |
| 2026-12-16 13:49 | `pl087` | <vm-ip> | `f6f72b2`（feat 分支）→ `checkout main` (`e8a21bb`) → `52ed6f6` | `SpapiItemOffersUpdate_US/MX/BR,SpapiSingleItemOfferUpdate_US` → 追加 `SpapiSingleItemOfferUpdate_MX,SpapiSingleItemOfferUpdate_BR` | 已通过 |
| 2026-12-16 13:53 | `pl087eu` | <vm-ip> | `52ed6f6` → `52ed6f6`（Already up to date） | `SpapiItemOffersUpdate_DE,SpapiItemOffersUpdate_UK` → 追加 `SpapiSingleItemOfferUpdate_DE,SpapiSingleItemOfferUpdate_UK` | 已通过 |
| 2026-12-16 13:56 | `pl099uk` | <vm-ip> | `d6ea654` → `52ed6f6` | `SpapiItemOffersUpdate_DE/UK/IT` → 追加 `SpapiSingleItemOfferUpdate_DE/UK/IT` | 已通过 |
| 2026-12-16 14:01 | `pl099usmx` | <vm-ip> | `d6ea654` → `52ed6f6` | `SpapiItemOffersUpdate_US/CA/MX` → 追加 `SpapiSingleItemOfferUpdate_US/CA/MX` | 已通过 |
| 2026-12-16 14:14 | `pl103` | <vm-ip> | `a224acf` → `52ed6f6` | `SpapiItemOffersUpdate_SG` → 追加 `SpapiSingleItemOfferUpdate_SG` | 已通过（保留 `root:Admin 640`） |
| 2026-12-16 14:19 | `c630us` | <vm-ip> | `e8a21bb` → `52ed6f6` | `SpapiItemOffersUpdate_US/CA/MX/BR` → 追加 `SpapiSingleItemOfferUpdate_US/CA/MX/BR` | 已通过（catalog 保持 inactive；重启旧进程超时被 SIGKILL） |
| 2026-12-16 14:23 | `c845us` | <vm-ip> | `3c1df5d` → `52ed6f6` | `SpapiItemOffersUpdate_US/CA/MX/BR` → 追加 `SpapiSingleItemOfferUpdate_US/CA/MX/BR` | 已通过 |
| 2026-12-16 14:25 | `ga01eu` | <vm-ip> | `e8a21bb` → `52ed6f6` | `SpapiItemOffersUpdate_UK/DE/FR/NL` → 追加 `SpapiSingleItemOfferUpdate_UK/DE/FR/NL` | 已通过 |
| 2026-12-16 14:29 | `ga03-na` | <vm-ip> | `e8a21bb` → `52ed6f6` | `SpapiItemOffersUpdate_US/CA/MX` → 追加 `SpapiSingleItemOfferUpdate_US/CA/MX` | 已通过 |
| 2026-12-16 14:34 | `mi01eu` | <vm-ip> | `d6ea654` → `52ed6f6` | `SpapiItemOffersUpdate_BE/PL/IT/UK/DE/NL/FR` → 追加 对应 7 个 `SpapiSingleItemOfferUpdate_*` | 已通过（unit 保持 disabled） |
| 2026-12-16 14:38 | `pl125` | <vm-ip> | `19bfc9d` → `52ed6f6` | `SpapiItemOffersUpdate_FR/UK/DE/IT/ES` → 追加 `SpapiSingleItemOfferUpdate_FR/UK/DE/IT/ES` | 已通过（保留 `root:Admin 640`） |
| 2026-12-16 14:41 | `pl125-au` | <vm-ip> | `19bfc9d` → `52ed6f6` | `SpapiItemOffersUpdate_AU` → 追加 `SpapiSingleItemOfferUpdate_AU` | 已通过（unit 保持 disabled） |
| 2026-12-16 14:44 | `sae` | <vm-ip> | `a224acf` → `52ed6f6` | `SpapiItemOffersUpdate_AE` → 追加 `SpapiSingleItemOfferUpdate_AE` | 已通过 |
| 2026-12-16 14:47 | `pl089-us` | <vm-ip> | `52ed6f6` → `52ed6f6`（Already up to date） | 无需修改（已含 US/CA 的 `SpapiSingleItemOfferUpdate_*`） | 已通过（无需重启） |
| 2026-12-16 14:50 | `pl119eu` | <vm-ip> | `52ed6f6` → `52ed6f6`（Already up to date） | 无需修改（已含 DE/UK 的 `SpapiSingleItemOfferUpdate_*`） | 已通过（无需重启） |

### `tr` (<vm-ip>) — Canary

- 备份：`/etc/conf.d/em_celery.bak.20261215225103`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-15 22:51:27 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_TR`、`SpapiSingleItemOfferUpdate_TR`、`spapi_update_single_item_offer`、
  `offer-worker@tr ready.`；无 error/exception/traceback。观察窗口内暂无任务流量。

### `c810us` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261215225540`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-15 22:56:01 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_US`、`SpapiSingleItemOfferUpdate_US`、`spapi_update_single_item_offer`、
  `offer-worker@c810us ready.`；重启后已有任务正常处理并 `succeeded`（ES `_bulk` 200）；
  catalog `catalog-worker@c810us ready.`；无 error/exception/traceback。

### `ga03-jp` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261215225910`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-15 22:59:41 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_JP`、`SpapiSingleItemOfferUpdate_JP`、`spapi_update_single_item_offer`、
  `offer-worker@ga03-jp ready.`；重启后多个任务正常处理并 `succeeded`（ES `_bulk` 200）；
  catalog 重启后正常拉起；无 error/exception/traceback（仅有业务侧 Invalid ASIN WARNING，非启动/代码异常）。

### `in-api` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216132831`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 13:28:50 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_IN`、`SpapiSingleItemOfferUpdate_IN`、`spapi_update_single_item_offer`、
  `offer-worker@in-api ready.`；重启后多个任务正常处理并 `succeeded`（ES `_bulk` 200）；
  catalog `catalog-worker@in-api ready.`；重启后无 error/exception/traceback
  （重启前 13:28:49 旧进程收到 SIGTERM 的 WorkerLostError 属于正常停机日志，仅保留业务侧 Invalid ASIN WARNING）。

### `c1003` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216134102`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 13:42:36 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_US/MX`、`SpapiSingleItemOfferUpdate_US/MX`、`spapi_update_single_item_offer`、
  `offer-worker@c1003 ready.`；重启后任务正常处理并 `succeeded`（ES `_bulk` 200）；
  catalog `catalog-worker@c1003 ready.`；无 error/exception/traceback。

### `pl087` (<vm-ip>)

- 分支例外处理：从 `feat/spapi-single-item-offers`（`f6f72b2`）执行 `checkout main`（`e8a21bb`，工作区干净），
  再拉取 fast-forward 到 `52ed6f6`；当前分支已为 `main`。
- 备份：`/etc/conf.d/em_celery.bak.20261216134843`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 13:49:19 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 6 个队列
  （US/MX/BR 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@pl087 ready.`；重启后 offer 与 catalog 任务均正常处理并 `succeeded`
  （ES `_bulk` 200）；无 error/exception/traceback（仅业务侧 Invalid ASIN WARNING）。

### `pl087eu` (<vm-ip>)

- 代码已是 `52ed6f6`（pull 返回 `Already up to date`）；仍执行 `uv sync --no-dev`、import/entrypoint 检查通过。
- 备份：`/etc/conf.d/em_celery.bak.20261216135319`
- 配置权限：`root:root 644`（保持未变）
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 13:53:38 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_DE/UK`、`SpapiSingleItemOfferUpdate_DE/UK`、`spapi_update_single_item_offer`、
  `offer-worker@pl087eu ready.`；重启后任务正常处理并 `succeeded`（ES `_bulk` 200）；
  catalog `catalog-worker@pl087eu ready.`；重启后无 error/exception/traceback
  （重启前停机阶段 13:53:37 的 SIGTERM WorkerLostError 属正常停机日志）。

### `pl099uk` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216135549`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 13:56:28 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 6 个队列
  （DE/UK/IT 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@pl099uk ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 DE/UK/IT 正常并 `catalog-worker@pl099uk ready.`；无 error/exception/traceback。

### `pl099usmx` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216135821`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:01 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 6 个队列
  （US/CA/MX 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@pl099usmx ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 US/CA/MX 正常并 `catalog-worker@pl099usmx ready.`；
  无 error/exception/traceback（仅业务侧 Invalid ASIN WARNING）。

### `pl103` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216141359`（`root:Admin 640`）
- 配置权限：写前 `root:Admin 640`，写后保持 `root:Admin 640`，Admin 可读验证通过。
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:14:27 UTC）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_SG`、`SpapiSingleItemOfferUpdate_SG`、`spapi_update_single_item_offer`、
  `offer-worker@pl103 ready.`；catalog 队列 SG 正常并 `catalog-worker@pl103 ready.`；
  无 error/exception/traceback。注：`pl103` 配置文件由 Ansible 模板管理，本次已手工修改，
  仍需后续同步 Ansible 侧配置以免重跑 playbook 覆盖。

### `c630us` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216141715`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 写入配置后重启 `em-spapi-celery-offer-worker`：14:17:35 开始 warm shutdown，旧进程未在默认 90 秒内退出，
  14:19:05 被 systemd `stop-sigterm` 超时后 SIGKILL，随后新进程启动并于 14:19:09 达到 `offer-worker@c630us ready.`。
- `try-restart` catalog worker 后 catalog 仍保持 `inactive`（与执行前一致，未拉活）。
- 验证：offer worker `active`、`NRestarts=0`；启动日志列出 8 个队列
  （US/CA/MX/BR 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`Connected to redis`；重启后新进程已正常接收任务并 `succeeded`
  （ES `_bulk` 200）；重启后无 error/exception/traceback。
- 注意：旧进程停机超过 90 秒可能源自旧进程正在进行中的任务/网络等待，旧任务消息由 Redis 重投递；
  后续若遇同类超时需关注 `TimeoutStopSec` 与在途任务日志。

### `c845us` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216142226`
- 配置权限：`root:root 644`（保持未变）
- `uv 0.11.26` 下 `uv sync --no-dev` 成功 + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:23:04 UTC，约 6 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 8 个队列
  （US/CA/MX/BR 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@c845us ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 US/CA/MX/BR 正常并 `catalog-worker@c845us ready.`；无 error/exception/traceback。

### `ga01eu` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216142442`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:25:02 UTC，约 6 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 8 个队列
  （UK/DE/FR/NL 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@ga01eu ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 UK/DE/FR/NL 正常并 `catalog-worker@ga01eu ready.`；无 error/exception/traceback。

### `ga03-na` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216142902`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:29:57 UTC，约 7 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 6 个队列
  （US/CA/MX 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@ga03-na ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 US/CA/MX 正常并 `catalog-worker@ga03-na ready.`；
  无 error/exception/traceback（仅业务侧 Invalid ASIN WARNING）。

### `mi01eu` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216143345`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 配置新增 7 个单条队列：BE、PL、IT、UK、DE、NL、FR 的 `SpapiSingleItemOfferUpdate_*`。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:34:32 UTC，约 6 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；unit 保持 `disabled`（不变）；
  启动日志列出全部 14 个队列（7 个 `SpapiItemOffersUpdate_*` + 7 个 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@mi01eu ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 7 个市场正常并 `catalog-worker@mi01eu ready.`；无 error/exception/traceback。

### `pl125` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216143658`（`root:Admin 640`）
- 配置权限：写前 `root:Admin 640`，写后保持 `root:Admin 640`，Admin 可读验证通过。
- `uv 0.12.0` 下 `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:38:21 UTC，约 4 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出全部 10 个队列
  （FR/UK/DE/IT/ES 的 `SpapiItemOffersUpdate_*` 与 `SpapiSingleItemOfferUpdate_*`）、
  `spapi_update_single_item_offer`、`offer-worker@pl125 ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog 队列 5 个市场正常并 `catalog-worker@pl125 ready.`；
  无 error/exception/traceback（仅业务侧 Invalid ASIN WARNING）。

### `pl125-au` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216144035`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:41:15 UTC，约 5 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；两个 unit 均保持 `disabled`（不变）；
  启动日志列出 `SpapiItemOffersUpdate_AU`、`SpapiSingleItemOfferUpdate_AU`、
  `spapi_update_single_item_offer`、`offer-worker@pl125-au ready.`；重启后任务正常处理并 `succeeded`
  （ES `_bulk` 200）；catalog `catalog-worker@pl125-au ready.`；
  无 error/exception/traceback（仅业务侧 Invalid ASIN WARNING）。

### `sae` (<vm-ip>)

- 备份：`/etc/conf.d/em_celery.bak.20261216144352`
- 配置权限：`root:root 644`（保持未变）
- `uv sync --no-dev` + import/entrypoint 检查通过。
- 重启 `em-spapi-celery-offer-worker`（2026-12-16 14:44:18 UTC，约 5 秒完成）并 `try-restart` catalog worker。
- 验证：两个 worker 均 active、offer worker `NRestarts=0`；启动日志列出
  `SpapiItemOffersUpdate_AE`、`SpapiSingleItemOfferUpdate_AE`、`spapi_update_single_item_offer`、
  `offer-worker@sae ready.`；重启后任务正常处理并 `succeeded`（ES `_bulk` 200）；
  catalog 队列 AE 正常并 `catalog-worker@sae ready.`；无 error/exception/traceback。

### `pl089-us` (<vm-ip>)

- 代码已为 `52ed6f6`（`git pull --ff-only origin main` 返回 `Already up to date`）；执行 `uv sync --no-dev`、import/entrypoint 检查通过。
- 配置已包含 `SpapiItemOffersUpdate_US/CA` 与 `SpapiSingleItemOfferUpdate_US/CA`，未改配置。
- 服务状态：offer/catalog 均 active、`NRestarts=0`；运行中进程环境已包含全部 4 个队列；最近 30 分钟日志无 error/exception/traceback。
- 因代码无变化且配置无需修改，按计划未重启 worker。

### `pl119eu` (<vm-ip>)

- 代码已为 `52ed6f6`（`git pull --ff-only origin main` 返回 `Already up to date`）；执行 `uv sync --no-dev`、import/entrypoint 检查通过。
- 配置已包含 `SpapiItemOffersUpdate_DE/UK` 与 `SpapiSingleItemOfferUpdate_DE/UK`，未改配置。
- 服务状态：offer/catalog 均 active、`NRestarts=0`；运行中进程环境已包含全部 4 个队列；最近 30 分钟日志无 error/exception/traceback。
- 因代码无变化且配置无需修改，按计划未重启 worker。

### 待执行/阻塞

- 批次 2（`c810us`、`ga03-jp`、`in-api`）已全部完成。
- 批次 3（`c1003`、`pl087`、`pl087eu`、`pl099uk`、`pl099usmx`、`pl103`）已全部完成。
- 批次 4（`c630us`、`c845us`、`ga01eu`、`ga03-na`、`mi01eu`、`pl125`、`pl125-au`、`sae`）已全部完成。
- 批次 5：`pl089-us`、`pl119eu` 已完成；仅剩阻塞的 `t003-eu`（权限未解决，队列已完整但代码更新/重启未执行）。
