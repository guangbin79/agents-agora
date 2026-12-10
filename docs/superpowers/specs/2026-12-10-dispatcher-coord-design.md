# dispatcher 横向协调面设计——coord 推送＋staff 留言板（2026-12-10）

> 状态：已实现（Req: F275）· 暂存：wiki `spec/2026-12-10-dispatcher-coord-design.md`，随实现任务 ag-f00c7c 落仓，内容以 wiki 页为准

## 意图与动机

worker 有同仓 peer 留言板（F22/F173），主会话（dispatcher）之间零横向通道：
board 只见状态不见意图，wiki 纯拉取无通知，message_post 链边寻址无法跨链
（F167 收口后更是明确禁止）。任务间协调——同仓打招呼/预警、跨任务交接/约
定期——只能靠人转述。补两面：coord 推送（会唤醒对方）＋staff 留言板
（纯拉取弱通知）。

## 目标

1. coord 推送通道：staff（root/dispatcher）对他人任务的 dispatcher 投递
   消息——落对方收件箱（message_pull），在线时注入唤醒（WAKE）。寻址＝
   任务寻址：task 参数填对方任务 tid，服务端解析 to_sid=row.dispatcher_sid。
2. staff 留言板：同仓分区、tag 类型化（复用 parse_tag 纯函数）、纯拉取
   读面 staff_board 的 dispatcher 横向留言面。写面走 message_post
   kind=staff_note＋显式 repo 参数（dispatcher 无单一作者任务，分区不能
   从任务行推导）。

## 非目标

- worker 跨链消息（F167 链边闸原样，worker 牌对新 kind 一律 403）
- 广播频道、留言删除/编辑、全量翻史
- dispatcher 收件箱血统补投（会话重启换 sid＝旧 sid 消息留库不补投；
  协调场景假设双方在飞，重启后靠 staff 板/任务页补看）
- 打通 worker peer 板（契约不污染）

## 反目标

- 污染 F22/F173 worker 板契约（软限/stale/untrusted 语义）
- raw sid 寻址暴露（会话 sid 短命且属内部拓扑）
- 每条 coord 都注入成噪音（coord 本身低频，投递即 WAKE，不做 digest）

## 方案（已裁决，含落选者）

- 寻址：任务寻址。落选 sid 直投（主会话 sid 重启即失效、无血统补拉、
  raw sid 是攻击面）；落选广播（噪音、无收件边界）。
- 留言板：独立 staff 板。复用 compose.py 的 parse_tag/_repo_key 纯函数，
  独立分区文件 state/staff-board.jsonl。落选打通 worker peer 板
  （is_stale 锚作者任务终态、软限 10/作者任务、untrusted 注入防御皆为
  worker 语义，dispatcher 作者映射不上，强拼＝契约污染）。

## 设计要点（裁决细节，builder 边界内可调）

- POST_KINDS（contracts.py）增 coord/staff_note；DeliveryPolicy.KINDS
  （domain.py）同步——coord 缺省即 WAKE（现有缺省分支），staff_note 走
  DIGEST 还是静默落库由 builder 按「弱通知」定。
- serverv3._message_post 链边分支处加 coord 分支：role 必须 staff，
  to_sid=row.dispatcher_sid；worker 牌 403 forbidden（同 F167 口径）。
  v2 legacy post 路由经 adapter 汇入同函数，同面生效。
- message_post 契约增可选 repo 字段（仅 staff_note 消费；他 kind 带
  repo 即 invalid_argument）。
- staff_board 新只读工具（roles=_STAFF）：repo＋tag 过滤、最近 N 条、
  带作者 sid/age；软限沿用 peer 口径（每作者 sid 每仓 10 条）——builder
  定值。不设 is_stale（无作者任务可锚），以 age 表达陈旧。
- 契约 golden fixture（F128）与 MCP schema 同步；BOARD 全局可见性不变
  （发现链：board/marks 见任务→tid→coord）。
- 测试先红后绿带 Req: 锚；按仓需求纪律立 F 条目（含落点/验收）。
- 部署注记：改 agorad 自身，merged 后须重跑 ./install.sh 并重启服务。

## 留给 builder（落定记录）

- staff_note 投递模式：静默落库（不经 messaging 投递面，纯拉取弱通知）。
- staff_board 读面 N：20（与 peer 读面同值）。
- 软限：10 条/作者 sid/仓（peer 口径同值）。
- 工具描述文案见 serverv3._TOOL_DESC["staff_board"]。
- F 条目：docs/reqs/entries/F275.md（F275 未撞号，直取）。
