"""Req: F274 — worker 回合被供应商错误打断后服务自动续作（断点续作面）。

断言清单（任务页 ag-75349a，逐条机械判定）：
a. 会话尾条带 provider.rate-limit 错误且空闲：退避首档到期的一次 tick 后
   恰好注入一次续作提示，落 turn_resume 审计行；窗内不重复注入。
b. 连续续作（worker 无响应）间隔按退避增长（首档→×4→封顶）。
c. 达到预算后不再注入：续作账销、任务进入既有升级通道（stalled 拍人＋
   F160 布防）。
d. 续作管理期内 fail_streak 不变，无 stalled 拍人、无 auto_redispatch。
e. 尾条无错误的空闲会话零注入（worker 等自己后台任务不误伤）。
f. 会话忙碌（回合进行中）、会话死亡（走既有 reinject-fail 升级）两种情况
   行为与现状一致。
g. 退避可被正常活动重置（任务链新消息→deadline 自当下重开）。

判据实证（opencode 2.5.1 /session/{sid}/message，2026-12-10 只读采样＋
派发方补证据）：限流打断连写多行——assistant 记录带 finish="error"＋
error.type="provider.rate-limit"（同族 provider.internal/transport/quota/
auth/invalid-request/invalid-output/no-route），紧随带同型 error 的 idle，
其后 6ms 可再落一条干净 idle（尾条不一定带 error，只看尾条必漏判）。
探针判据无序化：本回合（最近真 user 行起，[agora] 服务注入语不计）内
出现过 provider.* error、其后无 assistant 产出、进度尾并列集全为 idle→
打断；只用 max＋并列集合，不依赖端点/seq 序，同毫秒多行不影响裁决。
dsh/pi 投影不带 error 域→探针 miss＝零行为（现状不变，commit 点名）。
"""
import contextlib
import dataclasses
import unittest
from types import SimpleNamespace

from agorad.domain import Task, VerifySpec
from agorad.healthsvc import (KIND_REINJECT, KIND_STALLED, RESUME_BUDGET,
                              RESUME_GAP0_MS, HealthService)

DISPATCHER, WORKER = "ses-d1", "ses-w1"
MIN = 60_000
RATE_LIMIT = "provider.rate-limit"


class MemStore:
    """内存 TaskRepo 桩（uow＝nullcontext；消息行 SimpleNamespace）。"""

    def __init__(self):
        self.tasks = {}
        self.events = []
        self.msgs = []

    def uow(self):
        return contextlib.nullcontext()

    def get_task(self, tid):
        return self.tasks.get(tid)

    def tasks_all(self):
        return list(self.tasks.values())

    def upsert_task(self, t):
        self.tasks[t.id] = t

    def append_event(self, ev):
        self.events.append(ev)

    def events_for_task(self, tid):
        return [e for e in self.events if e.task == tid]

    def messages_all(self):
        return list(self.msgs)

    def put_msg(self, tid, ts_ms, kind="note", frm=WORKER, to=DISPATCHER):
        self.msgs.append(SimpleNamespace(task_id=tid, kind=kind, ts_ms=ts_ms,
                                         from_sid=frm, to_sid=to))


class MsgStub:
    """Notifier 桩：post 记账（escalate 拍人面）。"""

    def __init__(self):
        self.posts = []

    def post(self, from_sid, to_sid, task_id, kind, body, *,
             dedup_key=None, escalate_kind=None):
        self.posts.append((from_sid, to_sid, task_id, kind, escalate_kind))
        return SimpleNamespace(id=len(self.posts))

    def record(self, **kw):
        return SimpleNamespace(id=0)

    def dispatch(self, mid):
        return True


class OcStub:
    """oc 桩：session/inject/messages（F274 探针经 getattr messages 面）。"""

    def __init__(self):
        self.sessions = {}
        self.msgs = {}
        self.injects = []
        self.inject_fails = False

    def session(self, sid):
        return self.sessions.get(sid)

    def inject(self, sid, text):
        self.injects.append((sid, text))
        return not self.inject_fails

    def messages(self, sid):
        return self.msgs.get(sid, [])


class FakeClock:
    def __init__(self):
        self.ms = 1_000_000


def asst_err(created, et=RATE_LIMIT):
    """实证形：assistant 回合错误记录（finish=error＋provider.* error）。"""
    return {"type": "assistant",
            "time": {"created": created, "completed": created + 800},
            "finish": "error", "error": {"type": et, "message": "fair use"}}


def idle_err(created, et=RATE_LIMIT):
    """实证形：紧随的错误 idle（outcome=failed＋同型 error）。"""
    return {"type": "idle", "time": {"created": created},
            "outcome": "failed", "error": {"type": et}}


def idle_ok(created):
    """实证形：打断尾的干净 idle（无 error——带错 idle 后 6ms 可再落）。"""
    return {"type": "idle", "time": {"created": created},
            "outcome": "succeeded"}


def asst_ok(created):
    return {"type": "assistant", "time": {"created": created},
            "content": [{"type": "text", "text": "done"}]}


def user_msg(created, text="[agora] ping"):
    return {"type": "user", "time": {"created": created}, "text": text}


class _Base(unittest.TestCase):
    def setUp(self):
        self.store = MemStore()
        self.oc = OcStub()
        self.msg = MsgStub()
        self.clock = FakeClock()
        self.health = HealthService(self.store, self.oc, self.msg,
                                    clock=lambda: self.clock.ms)

    def seed(self, tid="ag-t1", state="running", worker_sid=WORKER):
        t = Task(id=tid, state=state, title=tid, goal="g",
                 dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                 worker_sid=worker_sid, created_ms=self.clock.ms,
                 updated_ms=self.clock.ms,
                 verify=VerifySpec(cmd="true", state="registered",
                                   registered_by=DISPATCHER,
                                   registered_at_ms=1))
        self.store.upsert_task(t)
        return tid

    def err_tail(self, tid, base, et=RATE_LIMIT):
        """实证错误尾（新到旧序同端点——探针判定不依赖端点序）：assistant
        错误＋紧随带错 idle＋再后 6ms 一条干净 idle（派发方实证据修订形：
        尾条可不带 error），会话空闲（idle≥updated）。"""
        self.oc.sessions[WORKER] = {"time": {"created": 0, "updated": base,
                                             "idle": base + 20}}
        self.oc.msgs[WORKER] = [idle_ok(base + 16), idle_err(base + 10, et),
                                asst_err(base, et)]

    def injects(self):
        return [(sid, text) for sid, text in self.oc.injects if sid == WORKER]

    def resumes(self):
        return [(sid, text) for sid, text in self.oc.injects
                if sid == WORKER and "断点续作" in text]

    def touch(self, tid):
        with self.store.uow():
            fresh = self.store.get_task(tid)
            self.store.upsert_task(dataclasses.replace(
                fresh, last_seen_ms=self.clock.ms))

    def events(self, tid, name=None):
        return [e.event for e in self.store.events_for_task(tid)
                if name is None or e.event == name]

    def esc_kinds(self, tid):
        return [e.detail.get("kind") for e in self.store.events_for_task(tid)
                if e.event == "escalate"]


class TestAutoResume(_Base):  # Req: F274 断言清单 a–g
    def test_a_single_inject_then_audit(self):  # Req: F274 a
        tid = self.seed()
        self.err_tail(tid, self.clock.ms)
        self.health.tick()  # 布防 tick：首档等待，不注入
        self.assertEqual(self.resumes(), [])
        self.clock.ms += RESUME_GAP0_MS
        self.health.tick()
        inj = self.resumes()
        self.assertEqual(len(inj), 1)  # 恰一次
        self.assertIn("断点续作", inj[0][1])
        self.assertEqual(self.events(tid, "turn_resume"), ["turn_resume"])
        self.clock.ms += MIN  # 窗内不重复
        self.health.tick()
        self.assertEqual(len(self.resumes()), 1)

    def test_b_backoff_growth_then_cap(self):  # Req: F274 b
        tid = self.seed()
        self.err_tail(tid, self.clock.ms)
        fires = []
        for _ in range(60):  # 2h 以 2min 步进扫描
            self.clock.ms += 2 * MIN
            self.health.tick()
            if len(self.resumes()) > len(fires):
                fires.append(self.clock.ms)
        self.assertEqual(len(fires), RESUME_BUDGET)  # 预算封顶不再注入
        gaps = [b - a for a, b in zip(fires, fires[1:])]
        self.assertEqual(gaps[0], 4 * RESUME_GAP0_MS)  # ×4 增长（8m）
        self.assertEqual(gaps[1], 30 * MIN)  # 32m→封顶 30m
        self.assertEqual(gaps[2], 30 * MIN)  # 封顶持平

    def test_c_budget_out_falls_to_existing_ladder(self):  # Req: F274 c
        tid = self.seed()
        self.err_tail(tid, self.clock.ms)
        for _ in range(RESUME_BUDGET + 1):  # 首拍布防＋预算内逐档注入
            self.clock.ms += 30 * MIN
            self.health.tick()
        self.assertEqual(len(self.resumes()), RESUME_BUDGET)
        self.clock.ms += 30 * MIN  # 预算耗尽后的到期 tick
        self.health.tick()
        self.assertEqual(len(self.resumes()), RESUME_BUDGET)  # 不再续作
        self.assertNotIn(tid, self.health._resume)  # 续作账销
        self.assertIn(KIND_STALLED, self.esc_kinds(tid))  # 既有升级通道
        self.assertIn(tid, self.health._nudged)  # F160 梯子照常布防
        self.clock.ms += 30 * MIN  # 同错误尾不再重臂新 episode（闩）
        self.health.tick()
        self.assertEqual(len(self.resumes()), RESUME_BUDGET)

    def test_d_managed_period_no_fail_no_redispatch(self):  # Req: F274 d
        tid = self.seed()
        self.err_tail(tid, self.clock.ms)
        for _ in range(3):  # 三个退避窗的管理期内
            self.clock.ms += 10 * MIN
            self.health.tick()
        self.assertEqual(self.store.get_task(tid).fail_streak, 0)
        self.assertEqual(self.events(tid, "auto_redispatch"), [])
        self.assertNotIn(KIND_STALLED, self.esc_kinds(tid))  # 不拍僵不抢道

    def test_e_clean_idle_zero_inject(self):  # Req: F274 e
        tid = self.seed()
        self.oc.sessions[WORKER] = {"time": {"created": 0, "updated": 5,
                                             "idle": 5}}
        self.oc.msgs[WORKER] = [asst_ok(5), user_msg(1)]
        for _ in range(3):
            self.clock.ms += 30 * MIN
            self.touch(tid)  # 保活：隔离判僵面，本单只锚续作零注入
            self.health.tick()
        self.assertEqual(self.resumes(), [])
        self.assertEqual(self.events(tid, "turn_resume"), [])

    def test_f_busy_and_dead_unchanged(self):  # Req: F274 f
        tid = self.seed()
        base = self.clock.ms
        self.err_tail(tid, base)
        self.oc.sessions[WORKER]["time"] = {"created": 0, "updated": base + 20,
                                            "idle": base + 5}  # busy 回合中
        self.clock.ms += 30 * MIN
        self.health.tick()
        self.clock.ms += 30 * MIN
        self.health.tick()
        self.assertEqual(self.resumes(), [])  # 忙碌零注入
        self.assertEqual(self.esc_kinds(tid), [])
        # 死会话：既有 reinject-fail 升级口径（recover=None→False；其后
        # stalled 拍僵＝现状同 tick 双拍，非本面引入）
        self.oc.sessions[WORKER] = None
        self.health.tick()
        self.assertEqual(self.esc_kinds(tid)[0], KIND_REINJECT)
        self.assertEqual(self.resumes(), [])
        self.assertEqual(self.events(tid, "turn_resume"), [])

    def test_g_activity_resets_backoff(self):  # Req: F274 g
        tid = self.seed()
        t0 = self.clock.ms
        self.err_tail(tid, t0)
        self.health.tick()  # 布防：next=t0+2m
        self.clock.ms += MIN
        self.store.put_msg(tid, self.clock.ms)  # 正常活动：任务链新消息
        self.clock.ms += RESUME_GAP0_MS  # t0+3m：原布防窗已尽
        self.health.tick()
        self.assertEqual(self.resumes(), [])  # 活动重置退避：不注入
        self.clock.ms += RESUME_GAP0_MS  # 重置窗（自 t0+3m 起首档）
        self.health.tick()
        self.assertEqual(len(self.resumes()), 1)  # 重置窗尽才注入

    def test_h_error_idle_then_clean_idle_still_interrupts(self):
        # Req: F274 派发方补充证据（2026-12-10）：带 error 的 idle 后 6ms
        # 再落一条干净 idle——尾条不带 error 仍判打断并续作
        tid = self.seed()
        t = self.clock.ms
        self.oc.sessions[WORKER] = {"time": {"created": 0, "updated": t,
                                             "idle": t + 20}}
        self.oc.msgs[WORKER] = [idle_ok(t + 16), idle_err(t + 10),
                                asst_err(t)]
        self.health.tick()
        self.clock.ms += RESUME_GAP0_MS
        self.health.tick()
        self.assertEqual(len(self.resumes()), 1)

    def test_i_recovered_after_error_no_resume(self):
        # Req: F274 不误伤对偶：错误后有 assistant 产出（自愈/被续上）
        # ＝非中断态，零注入
        tid = self.seed()
        t = self.clock.ms
        self.oc.sessions[WORKER] = {"time": {"created": 0, "updated": t + 30,
                                             "idle": t + 31}}
        self.oc.msgs[WORKER] = [idle_ok(t + 30), asst_ok(t + 20),
                                idle_err(t + 10), asst_err(t)]
        for _ in range(3):
            self.clock.ms += 30 * MIN
            self.health.tick()
        self.assertEqual(self.resumes(), [])
        self.assertEqual(self.events(tid, "turn_resume"), [])

    def test_j_zombie_ladder_defers_while_managed(self):
        # Req: F274 终闸 W1：先拍僵布防（F160）后被打断——管理期内
        # zombie 梯让道（不销账不重派不计连败），预算耗尽前 fail_streak 不动
        tid = self.seed()
        self.oc.sessions[WORKER] = {"time": {"created": 0, "updated": 0,
                                             "idle": 0}}
        self.clock.ms += 30 * MIN
        self.health.tick()  # 现状：僵态拍人＋nudge＋F160 布防
        self.assertIn(tid, self.health._nudged)
        self.err_tail(tid, self.clock.ms)  # worker 自检回合被限流打断
        self.health.tick()
        self.assertIn(tid, self.health._resume)  # 续作接管
        self.clock.ms += 30 * MIN  # 越过 F160 布防窗（首档 20min）
        self.health.tick()
        self.assertEqual(self.events(tid, "auto_redispatch"), [])
        self.assertEqual(self.store.get_task(tid).fail_streak, 0)
        self.assertIn(tid, self.health._nudged)  # 布防保留顺延，未销账

    def test_k_inject_failure_burns_budget_no_leak(self):
        # Req: F274 终闸 W2：注入面持续失败——尝试制预算照烧，账销＋闩
        # ＋落回既有通道，豁免不永久、失败不静默（审计带 injected=False）
        tid = self.seed()
        self.err_tail(tid, self.clock.ms)
        self.oc.inject_fails = True
        for _ in range(RESUME_BUDGET + 2):
            self.clock.ms += 30 * MIN
            self.health.tick()
        self.assertNotIn(tid, self.health._resume)
        self.assertTrue(self.health._resume_spent)  # 闩在案
        self.assertIn(KIND_STALLED, self.esc_kinds(tid))  # 既有升级通道
        evs = [e for e in self.store.events_for_task(tid)
               if e.event == "turn_resume"]
        self.assertEqual(len(evs), RESUME_BUDGET)  # 尝试全留痕
        self.assertTrue(all(not e.detail.get("injected") for e in evs))


class TestRejectedAfterWake(_Base):  # Req: F280 唤醒后即被拒面
    def reject(self, at):
        """Req: F280 唤醒即被拒：续作回合刚起就被供应商拒绝（新错误尾，
        自注入起无成功产出）；会话仍空闲（updated==idle）。"""
        self.oc.sessions[WORKER]["time"] = {"created": 0, "updated": at + 16,
                                            "idle": at + 16}
        self.oc.msgs[WORKER] = [idle_ok(at + 16), idle_err(at + 10),
                                asst_err(at)] + self.oc.msgs[WORKER]

    def test_a_rejected_burns_budget_with_backoff(self):  # Req: F280 a
        tid = self.seed()
        t0 = self.clock.ms
        self.err_tail(tid, t0)
        self.health.tick()  # 布防：首档自当下起算
        fires = []
        for _ in range(120):  # 2h 以 1min 步进回放（派发方证据场景一）
            self.clock.ms += MIN
            self.health.tick()
            if len(self.resumes()) > len(fires):
                fires.append(self.clock.ms)
                self.reject(self.clock.ms + 30_000)  # 唤醒 30s 即被拒
        self.assertEqual(len(fires), RESUME_BUDGET)  # 注入停在预算值
        self.assertEqual(fires[0] - t0, 2 * MIN)  # 首档布防窗
        self.assertEqual([b - a for a, b in zip(fires, fires[1:])],
                         [8 * MIN, 30 * MIN, 30 * MIN])  # 退避递增封顶
        evs = [e.detail["count"] for e in self.store.events_for_task(tid)
               if e.event == "turn_resume"]  # Req: F280 f 尝试序号
        self.assertEqual(evs, [1, 2, 3, RESUME_BUDGET])
        self.assertNotIn(tid, self.health._resume)  # 耗尽销账
        self.assertTrue(self.health._resume_spent)  # 耗尽闩落

    def test_b_stale_resumes_after_exhaustion(self):  # Req: F280 b
        tid = self.seed()
        self.err_tail(tid, self.clock.ms)
        fired = 0
        for _ in range(120):
            self.clock.ms += MIN
            self.health.tick()
            if len(self.resumes()) > fired:
                fired = len(self.resumes())
                self.reject(self.clock.ms + 30_000)
        self.assertEqual(fired, RESUME_BUDGET)  # 2h 内耗尽（非无限续作）
        self.assertNotIn(tid, self.health._resume)  # 管理期豁免解除
        self.assertIn(KIND_STALLED, self.esc_kinds(tid))  # 判僵照常拍
        self.assertIn(tid, self.health._nudged)  # F160 梯子布防
        for _ in range(30):  # 耗尽后持续被拒：不重臂新 episode
            self.clock.ms += MIN
            self.health.tick()
            self.reject(self.clock.ms + 30_000)
        self.assertEqual(len(self.resumes()), RESUME_BUDGET)

    def test_c_progress_resets_budget_and_backoff(self):  # Req: F280 c
        tid = self.seed()
        t0 = self.clock.ms
        self.err_tail(tid, t0)
        self.health.tick()  # 布防
        self.clock.ms += 2 * MIN
        self.health.tick()  # 注入 #1
        self.assertEqual(len(self.resumes()), 1)
        mid = self.clock.ms + MIN  # 唤醒后有成功产出，随后再被打断
        self.oc.sessions[WORKER]["time"] = {"created": 0, "updated": mid + 40,
                                            "idle": mid + 40}
        self.oc.msgs[WORKER] = [idle_err(mid + 40), asst_err(mid + 30),
                                asst_ok(mid)]
        self.clock.ms += 3 * MIN
        self.health.tick()  # 扫到新错误尾：有进展＝新一轮（重置）
        self.clock.ms += 2 * MIN
        self.health.tick()
        self.assertEqual(len(self.resumes()), 2)  # 重置后首档到期即注入
        t2 = self.clock.ms
        self.reject(t2 + 30_000)  # #2 后再被拒（自注入起无产出）
        for _ in range(7):
            self.clock.ms += MIN
            self.health.tick()
        self.assertEqual(len(self.resumes()), 2)  # 被拒不重置：2min 窗不注入
        self.clock.ms += MIN  # ×4 退避到期
        self.health.tick()
        self.assertEqual(len(self.resumes()), 3)
