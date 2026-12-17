# release-v4：wheel 与 pipx 分发生命周期（Req: F416）

P4B Task 13 的交付面：agents-agora 以 wheel 分发（PyPI 打包形态），用户经
pipx 安装后用 `agora-install`/`agora-uninstall` 装卸。本文记录该生命周期的
自动化验证方式（harness）、运行时布局与已知边界。

## 生命周期

```
python3 -m build --wheel  →  pipx install <wheel>  →  agora-install
        ↑                                              │
        └── pipx install --force <wheel>（升级）←── 日常使用
                                                       ↓
                                               agora-uninstall
```

- **构建**：专用 venv（`python3 -m venv --without-pip`）内 `pip --python`
  注入 `build` 与 `setuptools>=77`（SPDX license 表达式需要），再
  `python -m build --wheel --no-isolation`。wheel 的 RECORD 须含
  py-modules（board_tui/agora_mcp/agora_mcp_v4）、完整 agorad 包与
  pyproject 数据面全件（插件、skills、dsh/pi 两 shim、install.sh、agora、
  体检脚本、uninstall.sh）。
- **安装**：`agora-install`（agorad.installer）定位安装记录内的
  share/agents-agora 数据面，注入 AGORA_PKG_ROOT/AGORA_AGORAD_SRC 后转跑
  install.sh——载荷（agorad 包）是**副本**拷到 `$AGORA_HOME/.agora/agorad`，
  不是引用；升级后必须重跑 agora-install 才生效。
- **升级**：`pipx install --force <wheel>`（勿用 `pipx upgrade`——它从 PyPI
  重新解析，对本地 wheel 不适用），随后重跑 agora-install 刷新载荷副本；
  旧 daemon 按 service.json 记录的 pid 停止后，一次新的 agora-mcp
  tools/list 会经 F398 冷启动自 lift 拉起新载荷。
- **卸载**：`agora-uninstall`（agorad.uninstaller）八步防复活顺序；
  非交互调用必须带 `AGORA_UNINSTALL_CONFIRM=<解析出的 home 的 realpath>`
  （F415 确认闸，无按路径豁免），缺省保留 AGORA_HOME。

## 运行时布局（pkg 模式）

| 部件 | 位置 |
| --- | --- |
| console scripts | `$PIPX_BIN_DIR/`（agora-board/agora-mcp/agora-install/agora-uninstall/agorad） |
| 数据面 | `<pipx venv>/share/agents-agora/`（install.sh/agora/插件/skills/shim/体检/卸载薄壳） |
| daemon 载荷 | `$AGORA_HOME/.agora/agorad/`（site-packages 的 agorad 拷贝；pkg 模式不写 PAYLOAD_VERSION） |
| 服务发现 | `$AGORA_HOME/.agora/service.json`（恰七键 v4 形） |
| root 牌 | `$AGORA_HOME/.agora/root.json` 五键 descriptor＋token_file 引用（0600） |

## 自动验证 harness

`bash tests/release/clean_env.sh`（约 5-10 分钟，测试环境只需 python3、
git、opencode、pipx）：

1. 真机哨兵首拍（裸 systemctl 只读快照真 HOME 两单元 sha256/is-active/
   is-enabled）；
2. 能力探针（pipx/pip/ensurepip/git/opencode，缺件响亮 exit 1 并打印安装
   命令，如实报 UNVERIFIED）；
3. 临时夹具（HOME/AGORA_HOME/XDG_*/PIPX_HOME/PIPX_BIN_DIR/GIT_CONFIG 全指
   夹具；PATH 白名单＝假 systemctl shim＋PIPX_BIN_DIR＋python3/git/opencode
   供给目录，docker/bun/真 systemctl 不入册）；
4. 构建 wheel→RECORD 清单对账（单源 pyproject）→pipx 安装→agora-install；
5. v4 目录（MCP tools/list 集合 == GET /api/v4/catalog）；
6. verify_only 全链经已装公共面（root 牌从 root.json 读出只经 stdin 进
   _meta.agora；worker 路径 credential.issue/session.bind/task.create/
   task.dispatch（仓内 OpenCode 桩接管 spawn，零模型调用）/task.start/
   task.complete out_of_band→closed，断言 completion_result 与 gate-artifacts
   verify_env/verify_integration 双记录）；
7. 升级腿（--force 重装→重跑 agora-install→载荷哈希==新 venv
   site-packages/agorad→杀旧 daemon→冷启动拉起新 pid→无残留进程）；
8. 卸载腿（确认闸＋足迹移除＋释锁端口空＋等待探测无复活）；
9. 真机哨兵尾拍（首尾全等；真 HOME 零新增 agorad.* 单元文件，不等即
   harness 失败）。

已装布局解析口径（Req: F417 封洞）：此前容器 shim 打包在 share/agents-agora
下，而 `payload_root()` 判 `parents[2]`——pipx 安装解析到 site-packages
（载荷件不在，容器 worker 起不来），安装态部署 daemon（install.sh 装的
`$AGORA_HOME/.agora/agorad/main.py`）解析到 `.agora` 本身——那是 root
凭据所在地，会把 root 牌只读挂进走宿主网络的容器。影响范围：OpenCode
宿主与从检出目录直接运行的 daemon 不受影响；pipx 安装与安装态部署 daemon
（两种安装模式）此前都受影响。现已三层收口：`payload_root()` 按序解析
（仓检出→worker-share→share/agents-agora→userbase），install.sh 把容器
载荷拷进 `$AGORA_HOME/.agora/worker-share`（独立挂载源，与凭据分居），
网关在构造任何容器参数前拒绝解析结果含 root.json/credential.token/
root.token 的目录（适配器 unavailable，run 落 failed 可再派发）。harness
同项检查已从「报告 finding」改为失败。

## 证据归档

一次完整运行的脱敏输出与记录在 `tests/release/out/<stamp>/`
（run.log＋records.json：版本、RECORD 计数、目录哈希、已装载荷路径、卸载
终态、unverified 清单、哨兵结论）。归档经脱敏与终检：无牌值/Bearer/密钥形
字符串，无真实 home 路径与用户名。

- 归档 stamp：`20261217T064330Z`（F416 引入；运行时代码＝基线 5f1d7a6＋
  其交付文件，与入库版逐字一致）
- unverified（如实记录）：真实 opencode serve＋真实模型 leg——按任务契约
  以仓内 stub 零模型运行，真服务腿未验证。
- 已封洞记录（Req: F417）：已装布局下 `payload_root()` 曾解析到
  site-packages（pipx）或 `.agora` 本身（安装态 daemon）——后者会把 root
  凭据挂进容器；现按三布局解析＋凭据拒绝闸封堵，harness 同项检查改为失败。
- 归档 stamp：`20261217T084525Z`（F417 首次完整 harness 通过；运行代码＝评审环
  R1 修复前交付文件）
- 归档 stamp（评审环 R1 修复后）：`20261217T092056Z`（install.sh
  worker-share 改显式运行时清单＋uninstaller 足迹登记后的完整重跑；卸载腿
  worker-share 移除断言同过）
- 归档 stamp（评审环 R2 修复后终版）：`20261217T094658Z`（worker-share
  plugin 顶层改 glob 自同步后完整重跑——终版运行时代码的全程证据）
