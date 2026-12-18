# root 凭据边界：让 worker 进程读不到 root 牌（设计说明，Req: F442）

2026-12-19 注：dsh/pi 已原生化（F428 原生化单，见 docs/reqs/entries/F428.md），本文候选分析中容器挂载相关前提已部分演变，裁定前先对照 F428

给操作者裁定的设计说明。只写文档，不改代码。所有代码位置均已逐一打开
核对（写函数名/段落名，不写行号——行号会漂）；机器现状一段来自操作者
陈述，本单未实测，可行性依赖实机的事实在文中标「未验证」并给验证方法。

## 1. 现状事实（仓库可证）

**root 凭据落位。** `agorad/access/credential_files_v4.py` 的
`write_root_descriptor`（F404）把 `.agora/root.json` 写成恰五键
descriptor（version/principal_id/session_id/role/token_file，0600，
tmp+replace，零 token 明文）；token 本体在 home 相对 `token_file`（缺省
键位 `TOKEN_FILE = ".agora/credential.token"`，`_atomic_write_0600`
自诞生即 0600）。即：**root 牌＝同 uid 可读的一对普通文件**。

**读它的三处（全部同 uid 进程内）。**

- `agorad/client_v4.py` 的 `discover()`：读 service.json＋root.json，
  按 `token_file` 读 token——CLI/壳层常态。
- `agorad/installer.py` 的 `service_home_problems()`（顺带做 0600 权限
  体检）与 `probe_shell_v4()`（token 只经 stdin 不上 argv/stdout）。
- `agora-plugin/core/cred.ts` 的 `readRootCredential()`：插件在
  bootstrap 双态皆缺时的主会话回退；`resolveInner()` 里有两道闸——
  `AGORA_WORKER === "1"` 时禁回退（F406，容器 worker 环境闸），铸
  role=root 前先服务端 heartbeat 核对、且不得覆写既有 worker 牌
  （防 role 翻转）。**这些闸约束的是插件自己的解析逻辑，不约束模型
  shell 的裸文件读。**

**worker 牌签发与消费（对照面）。** 派发时服务端把 worker 牌签到
`bootstrap/<pid>/<sid>/s<digest>/`：一次性指针 `credential.json`（0600，
`O_NOFOLLOW`＋home 相对白名单＋token_file 逐字白名单，F315/F321）＋
`credential.token`（0600）。插件侧 `locateBootstrap()`/`validatePointer()`
双态解析：指针在→零 bearer 自证 bind；指针已消费→直读 token 后服务端
heartbeat 验活＋验属＋`pr-worker-` 形闸（F399）。

**容器 worker 面（dsh/pi）。** `agorad/access/dsh.py` 与 `pi.py`：

- `_argv()` 以 `-u uid:gid` 起容器（**与宿主同 uid**），挂载五面：
  repo:ro／任务 env rw／暂存 home:ro／worker 自身 home rw／主仓 gitdir
  （`_gitdir_mount`，F187 防投毒校验）。
- 暂存 home（F409，`agorad/access/worker_home.py` 的 `prepare()`/
  `stage_token()`）：容器只见 service.json 七键副本＋**本 worker 自己
  的 token**（目录 0700/token 0600），真实 home 永不进容器；env 回收随
  行清扫（`drop_env`/`sweep`，F410）。
- `credential_sentinel()`（F417）在 create 最前拒「载荷根含
  root.json/credential.token/root.token」——凭据目录永不为挂载源。
- `AGORA_WORKER=1` 环境闸（F406/F407）禁插件 root.json 回退。

即：**容器 worker 是今天唯一读不到 root 牌的 worker 形态**，且护栏是
「不挂载」而非 uid。

**宿主面。** install.sh §5b 装 systemd **用户**单元（agorad.service 不
入自启＋agorad.path 触发拉起），单元无 `User=`（用户管理器语义，本就
不能换用户）；`agorad/transport/http_v4.py` 鉴权＝Bearer＋
X-Agora-Session-Id，**无对端 uid 核对面（无 SO_PEERCRED 类机制）**——
服务端认牌不认人，牌即身份。

**开源缺省（README 两语）。** 前提＝opencode＋git＋python3（stdlib 零
pip 依赖）；docker 仅 dsh/pi 容器车道需要；systemd path 单元属可选面
（installer.py 体检原文「可选面缺失（不挡服务）」）。卸载缺省保留
`$AGORA_HOME`（root.json、凭据与 `.agora/worker-home/` 暂存副本都在）。

**第一层（F441，另一张单）。** 尚在排队、仓库无条目：来自 worker 会话
的 root 调用被服务端拒并记录。它自己声明不是真边界——worker 可直接读
走文件，或读走后离线使用；服务端拒的是「用 root 牌调用」，防不了
「拿走牌本身」。

## 2. 机器现状与推论（操作者陈述，本单未实测）

- 命令行、daemon、每个宿主 worker 会话是**同一系统用户**；
  root.json 是本用户 0600；服务跑在用户管理器之下，单元里没有 `User=`。

推论（由上面代码事实推出）：任一宿主 worker 进程——包括它自己的 bash——
以同 uid 读 `$AGORA_HOME/.agora/credential.token` 即得 root 牌。今天
宿主 worker 的全部护栏（F441 服务端拒、F406 环境闸、插件 role 翻转
防线）防的是「用牌」，防不了「读牌」。

## 3. 威胁模型

要防的是两类对手，所需能力完全不同：

- **甲：会顺手走到 root 的 agent。** 一个行为正常但越走越偏的 worker：
  好奇读一下凭据目录、出于习惯拿 root 牌调工具。它只会走「默认路径上
  看得见的东西」——文件在、可读、没闸，它就可能拿。**对付甲不需要
  OS 边界**：服务端拒＋审计（F441）＋环境闸＋把凭据从它的自然路径上
  挪走，就够挡住绝大多数。
- **乙：蓄意剥掉身份的进程。** 主动找牌：裸 `cat`/syscall 读 0600
  文件、翻 `/proc`、ptrace 持牌进程、dump 内存。同 uid 下文件系统
  权限对它形同虚设。**对付乙只有 OS 边界有效**：不同 uid、不同
  namespace、或物理上不存在可读的凭据副本（容器「不挂载」语义）。

今天的事实评分：甲＝部分设防（第一层在排队，其余闸已在位但仍有
「读走再用」的绕行）；乙＝宿主 worker 形态下**完全不设防**——同 uid
0600 文件一读即得；唯一例外是容器 worker（凭据副本物理缺席）。任何
「让 worker 无论如何读不到 root 凭据」的方案，判定标准就是乙的得手
路径是否被斩断，甲只是顺带收益。

## 4. 候选方案

每案五项：改什么／对开源缺省安装的影响／迁移与回滚／工作量（按任务
估）／做完后一个 worker 进程仍做得到什么。

### C1 daemon 以独立的系统用户运行

- **改什么**：installer 增「建专用系统用户＋`$AGORA_HOME` 子树属主
  迁移＋systemd **系统级**单元（带 `User=`/`Group=`）」路径；
  `credential_files_v4.py` 落位与权限语义不变（属主变）；**宿主主会话
  的 root.json 回退必须退役**——`cred.ts` 的 `readRootCredential()`/
  `client_v4.py` 的 `discover()` 对主会话改为经 bootstrap 签发的代理
  身份（worker 同款双态解析，F399 面已存在，只是 principal 换形）；
  `installer.py` 的 `service_home_problems()`/`probe_shell_v4()` 与
  uninstaller 需按「跨 uid 读」改造（sudo helper 或以 daemon 用户跑）；
  文档两语改写安装一章。
- **对开源缺省的影响**：**破坏「零 root 安装」**——建系统用户＋装系统
  级单元需要一次 sudo；systemd 从可选变依赖，除非另写无 systemd 的
  替代（`setpriv`/`su` 包装 daemon——此路径未验证，验证法：在无
  systemd 的机器上试 `sudo setpriv --reuid=<专用用户> --clear-groups` 起
  daemon 并全链跑通一次派发）。这是本案最大的产品代价。
- **迁移与回滚**：一次性 sudo 安装脚本；存量 home 原地迁（停 daemon→
  chown→写系统单元→给既有主会话补签代理身份→起）。回滚＝chown 回
  用户＋恢复用户单元＋恢复 root.json 文件读面——全部逆向可走，凭据
  本身零格式变化。
- **工作量**：大，约 4–5 张单（installer/单元、属主与探针改造、
  主会话代理身份、uninstaller、双语文档），另配评审环。
- **做完后 worker 仍做得到**：读不到 root 牌（token 文件已是另一 uid
  的 0600，宿主 worker 的裸文件读、ptrace、/proc 全部失效——**真边
  界**）；仍持自己的任务牌，其权限面内的服务调用、env 写、git 提交
  照旧；主会话同样读不到 root 牌（需裁定 Q2 的入口重设计）。daemon
  本身被攻破（乙拿到 daemon 用户）时仍全失——边界只在「worker 进程」
  与「root 凭据」之间，不保护 daemon 自己。

### C2 不换用户，把凭据封存（内核 keyring／内存封存／不可 dump）

- **改什么**：token 不再落盘——daemon 持内存（mlock＋
  `PR_SET_DUMPABLE 0`）或写内核 keyring（stdlib 无 keyctl，需 ctypes
  面，未验证其在本机的可用性——验证法：`python3` 经 ctypes 调
  `add_key`/`keyctl` 读写一轮）；root.json 语义改为「指向 keyring id」
  或退役；`discover()`/`readRootCredential()`/`service_home_problems()`
  三处读面改造为「向本地 daemon 换取会话凭据」；rotate_root 同步改造。
- **对开源缺省的影响**：中——Linux 专属（keyring/dumpable 都是 Linux
  面），非 Linux 平台需保留文件回退；其余前提不变。
- **迁移与回滚**：token 从文件迁封存态；回滚＝落回文件（root.json＋
  token_file 既有面原样恢复）。迁移本身简单，代价在读面改造。
- **工作量**：中，约 2 张单（daemon 封存＋服务端本地换牌端点、客户端
  三处读面）。
- **做完后 worker 仍做得到**：**同 uid 下大概率仍读得到**——这是本案
  的真实限制，必须写明：落在缺省 user keyring 里的牌对同 uid 全部
  进程可读（同 uid 即「possessor」，keyctl 无按进程判别）；专用
  session keyring 可再收窄，但 daemon 与请求方同 uid 时换牌端点本身
  无判别面；`PR_SET_DUMPABLE 0` 只挡 ptrace
  与 coredump，不挡文件系统访问；daemon 内存里的牌在 ptrace 条件满足
  时仍可被同 uid 进程读（本机 `kernel.yama.ptrace_scope` 取值与
  「daemon 是否 worker 祖先」未验证——验证法：读本机
  `/proc/sys/kernel/yama/ptrace_scope`，并实测同 uid 非后代进程 attach
  daemon 是否被拒）。结论：**乙型对手仍能得手，甲型被挡**。封存是
  门槛抬高，不是边界——同 uid 一日，封存不改变敌我判定。

### C3 OpenCode 宿主 worker 全量容器化／沙箱（凭据物理缺席路线）

- **改什么**：把宿主 oc 会话形态的 worker 全部改走容器/沙箱车道——
  dsh/pi 的全套先例直接复用：暂存 home（F409）、`AGORA_WORKER=1`
  （F406/F407）、F417 哨兵、`_gitdir_mount`（F187）；缺的是 opencode
  本身的容器镜像与 oc 适配器（`agorad/access/oc.py` 的 HTTP 会话面）
  改容器内 serve 的会话面（镜像构建、端口/生命周期、模型钥匙注入）。
  非 docker 沙箱（user namespace/bubblewrap 类）可作为低依赖替代——
  未验证，验证法：实机用子 uid 映射起一个不挂凭据的沙箱跑通一次
  worker 会话。
- **对开源缺省的影响**：取决于裁定 Q5：定为缺省＝README 的「零
  docker」故事改写，镜像生命周期与模型钥匙成为默认负担；定为可选
  车道＝对缺省安装零影响，但**缺省安装的宿主 worker 仍不被保护**，
  只能靠文档明示残留。
- **迁移与回滚**：容器车道已是 opt-in，宿主 worker 切容器做成配置
  开关即可灰度；回滚＝关开关回宿主会话，零数据迁移。
- **工作量**：大，约 3–4 张单（opencode 容器镜像、oc 适配器容器化、
  可选沙箱替代面、双语文档）。
- **做完后 worker 仍做得到**：读不到 root 牌——但注意**边界来源是
  「不挂载」（F409 语义）而非 uid**：今天容器本来就 `-u uid:gid` 同
  uid 跑，任何被挂进来的同 uid 文件照样可读；真边界靠的是暂存 home
  只给自己的牌。残余＝内核/容器逃逸面（userns remap 与否未验证——
  验证法：对比 `-u` 与 `--userns=remap` 两种起法下容器内对宿主文件
  的可见性）、`--network=host` 的宿主网络面、以及自身任务牌的权限面。

### C4 维持第一层＋检测（同 uid 残留如实接受）

- **改什么**：F441 落地（worker 会话 root 调用服务端拒＋记录）＋
  rotate_root 周期化（把「牌被读走」的危害窗限到轮换周期，CLI 已有
  rotate-root 动词）＋检测增强：服务端按 principal×session 出格审计
  （worker 形 principal 持 root 牌调用＝高危事件，audit.ts 的
  `reportDeny` 已有插件侧上报先例）；可选：auditd/inotify 哨兵盯
  token 文件的读事件——**装规则需要 root 权限**，属可选面非缺省；
  文档明示同 uid 读面残留。
- **对开源缺省的影响**：小——全部增量且可选；不改变任何安装前提。
- **迁移与回滚**：纯增量，回滚＝删规则/关轮换。零迁移。
- **工作量**：小，约 1–2 张单（F441 已单列在排队＋轮换/审计增量单）。
- **做完后 worker 仍做得到**：读走 token 文件（同 uid 0600 照读）；
  拿牌离线用直到轮换使其失效；调用被拒被记录＝**事后检测，非事前
  防护**——乙型对手得手这一事实本身不改变，只是被限被知。

## 5. 推荐

**两步走：C4 现在、C1 作终点，C2/C3 只作过渡或替代。**

1. **第一步（立即，成本小）**：落 C4——F441 本就在排队；补轮换周期
   与 worker×root 出格审计。这一步把甲型对手关住、把乙型得手的危害
   窗限到轮换周期，且不碰任何安装前提；同时把「同 uid 下凭据文件
   可读」写成文档口径的已知残留，不再含糊。
2. **第二步（真边界，接受一次性 sudo）**：落 C1——daemon 独立系统
   用户＋宿主主会话降为代理身份。在普通 Linux 上，这是唯一能让
   「worker 进程无论如何读不到 root 凭据」字面成立的形态：乙的裸
   文件读、ptrace、keyctl 全部失效，因为可读的凭据副本根本不在
   worker 的 uid 域内。C2 不作为独立答案（同 uid 封存改变不了敌我
   判定，见其第五项）；C3 是 C1 的替代而非补充——适合「不愿动安装
   面、接受默认安装故事改写」的场景，二者按 Q1/Q5 二选一或并行。

**推荐依赖的假设**：①操作者接受一次性 sudo（建系统用户＋系统级
单元）；②服务以 systemd 运行（本机现状是用户管理器单元，改系统级
是增量而非另起）；③主会话可接受降为代理身份（root 牌只活在 daemon
与 root 专用入口，见 Q2）；④本机是操作者独占机，不存在「必须同
uid 共享」的其他使用者。

## 6. 需要操作者裁定的问题

1. **Q1 安装面：接受「一次 sudo＋systemd 系统级单元」吗？**
   接受→C1 可行，真边界可达；不接受→字面边界只剩 C3（worker 全
   容器，凭据物理缺席），C2/C4 都只是缓解。后果差异：C1 改安装
   产品故事（零 root 安装退场），C3 改 worker 运行形态（容器成为
   worker 前提）。
2. **Q2 主会话身份：root 牌可以只活在 daemon 内吗？** C1 要求主
   会话持代理身份。后果：人工紧急处置、root 专属操作（enforce、
   rotate、approval 批准）的入口要重新设计——要么 root 专用入口
   （sudo 到 daemon 用户跑 CLI），要么代理牌＋服务端操作白名单。
   不接受→C1 退化成「worker 受保护、主会话仍同 uid 持牌」——主
   会话进程被攻破即 root 失守，边界缩小但仍优于现状。
3. **Q3 过渡措施：C2 要不要在 C1 之前做？** 若操作者接受同 uid
   残留窗口（第一步到第二步之间），跳过 C2 省 2 张单；若此机上
   有其他不可信同 uid 进程长驻，C2 的 keyring/dumpable 值得先做
   （但记住它防不了蓄意同 uid 进程的全部路径）。
4. **Q4 检测投入：要不要 root 权限的哨兵（auditd/inotify）？**
   做＝文件被读即刻可知（需 sudo 装规则，进可选面文档）；不做＝
   检测只剩服务端调用审计——牌被安静读走且不使用时无感知。
5. **Q5 容器缺省：worker 全容器定为缺省还是可选车道？** 缺省＝
   默认安装故事改写（README 前提＋镜像生命周期＋模型钥匙），但
   缺省安装即受保护；可选＝缺省安装不受保护，靠文档明示，安装
   故事不动。与 Q1 联动：Q1 接受则 C3 优先级下降，Q1 拒绝则 C3
   是唯一真边界路径。
