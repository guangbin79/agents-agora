"""agorad.serverv4 — v4 生产传输装配面（Req: F380）。

make_server_v4(app, port=0)：ThreadingHTTPServer 复用 transport 生产
Handler（http_v4._V4Handler——统一信封/catalog GET/POST 路由，禁在
serverv4 重刻第二份）；绑定 127.0.0.1 后写 service.json 恰七键
{backend:"v4",api_version:4,url,port,pid,version,started_at_ms}（无 v3
started/oc_version/storage_version；tmp+replace 0600）。serve_forever_v4
(stack, port=0, health_interval=300, timer_interval=30)：stack.start()
（root bootstrap，幂等）→root.json 恰五键（引用既有 0600 credential.
token，descriptor/stdout 零 token，禁平移 v3 AGORA_ROOT_TOKEN 牌行）→
make_server_v4（service.json 落盘）→health/timer 两 daemon 线程同调
stack.health_tick→ready 行 agorad-v4 ready port=<p> api=4 恰在
service.json 落盘后打→serve_forever；finally server.server_close()＋
stack.store.close()（SIGTERM 经 main 信号 handler SystemExit 穿出）。
lifecycle_log 沿 ag-2c7555 只追加格式（started/dead 行，v3 同款共享断
言）。_VERSION 本地定格（import main 会环——v3 serverv3 同注）。
"""
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

from agorad.transport.http_v4 import _V4Handler  # 生产 Handler 复用缝

__all__ = ["lifecycle_log", "make_server_v4", "serve_forever_v4",
           "write_root_json", "write_service_json"]

_VERSION = "1.0.0"  # 对齐 pyproject/main（import 会环——本地定格）


def _atomic_0600(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)  # tmp+replace：读者不见半行


def write_service_json(home, port):
    port = int(port)
    data = json.dumps({
        "backend": "v4", "api_version": 4,
        "url": f"http://127.0.0.1:{port}", "port": port,
        "pid": os.getpid(), "version": _VERSION,
        "started_at_ms": int(time.time() * 1000)},  # 恰七键
        ensure_ascii=False)
    _atomic_0600(Path(home) / ".agora" / "service.json", data + "\n")


def write_root_json(home, view):
    """root descriptor 恰五键（零 token 明文——token 只在既有 0600
    credential.token）。"""
    data = json.dumps({
        "version": 1, "principal_id": view.principal_id,
        "session_id": None, "role": "root",
        "token_file": view.token_file}, ensure_ascii=False)
    _atomic_0600(Path(home) / ".agora" / "root.json", data + "\n")


def make_server_v4(app, port=0):
    """生产 HTTP 服务器：绑定回环＋service.json 先于 ready 行落盘。"""
    home = getattr(app, "_home", None)  # transport 私有 home 槽（生产缝）
    if not home:
        raise ValueError("app 缺 _home（service.json 落点不可解）")

    class Handler(_V4Handler):
        pass

    Handler.app = app
    server = http.server.ThreadingHTTPServer(("127.0.0.1", int(port)),
                                             Handler)
    server.daemon_threads = True
    write_service_json(home, server.server_address[1])
    return server


def lifecycle_log(home, event):
    """agorad 生命周期只追加记录（ag-2c7555 同格式：append-only 永不截
    断；OSError 静默——盘满/权限不拦启动/关停；SIGKILL 无 dead 行属预
    期）。"""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        path = Path(home) / ".agora" / "lifecycle.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts} | pid={os.getpid()} | {event}\n")
    except OSError:
        pass


def serve_forever_v4(stack, port=0, health_interval=300, timer_interval=30):
    """进程主循环：root bootstrap→root.json→service.json→两 tick 线程→
    ready 行→serve；finally 收净（测试直用 make_server_v4 自驱）。"""
    view = stack.start()  # 幂等 root bootstrap——先于 ready 行
    write_root_json(stack.home, view)
    server = make_server_v4(stack.http_app, port)
    stop = threading.Event()

    def _tick_loop(interval):
        while not stop.wait(max(float(interval), 0.05)):
            try:
                stack.health_tick()
            except Exception as e:  # noqa: BLE001 ——整轮病不炸线程
                print(f"agorad-v4 health_tick error: {e}", file=sys.stderr,
                      flush=True)

    threads = [
        threading.Thread(target=_tick_loop, args=(health_interval,),
                         daemon=True),
        threading.Thread(target=_tick_loop, args=(timer_interval,),
                         daemon=True),
    ]
    for t in threads:
        t.start()
    bound = server.server_address[1]
    print(f"agorad-v4 ready port={bound} api=4", flush=True)  # stdout 恒
    try:  # 此一行（service.json 已落盘；零 token）
        lifecycle_log(stack.home, f"port={bound} | started")
        server.serve_forever()
        lifecycle_log(stack.home, "dead reason=exit")  # 信号路径由 main 记因防双写
    finally:
        stop.set()
        server.server_close()
        stack.store.close()
    return 0
