"""agorad.access.model_rule — 「用哪个模型」规则（Req: F432）。

$AGORA_HOME/.agora/model-rule.json：操作者的规则文件，daemon 只读、
启动装载一次（改文件后重启 daemon 生效）。两块：
- selection〔用哪个〕按宿主分项——opencode 宿主的缺省与复杂两档、
  dsh/pi 容器 worker 各自缺省（容器面本单只定义不消费：适配器
  _DEFAULT_MODEL 兜底不变，消费归 containerrule 兄弟单）。
- providers〔供应商是谁〕每家一张名片——协议、地址、钥匙取自哪个
  环境变量、型号及参数（本单只定义不消费；钥匙仍只经进程环境变量进
  容器，名片记键名不记值）。

缺文件＝全按代码现值（DEFAULT_RULE 深拷贝）工作（A2）；坏文件装载即
raise ValueError（坏 JSON/形状）、OSError 族（权限/目录位）照抛——组装
根 fail-fast，同 AGORA_GATE_MAX_CONCURRENT 旋钮口径（main.py 两族都收
口 rc=2 干净报因）——静默回落会让操作者改了不生效还不自知。resolve()＝
落定共享小函数（dispatch/recovery 两参数工厂共用，A1）：任务显式带
model 原样透传；未带且宿主为 opencode（缺省宿主）＝规则缺省档；容器
宿主与未装配（rule None）零改动＝现值行为。规则全录
docs/reqs/entries/F432.md。
"""
import copy
import json
import os
import re

__all__ = ["DEFAULT_RULE", "load", "resolve", "rule_path"]

RULE_REL = os.path.join(".agora", "model-rule.json")

DEFAULT_RULE = {
    "selection": {
        "opencode": {"default": "zai-coding-plan/glm-5.3-flash",
                     "complex": "zai-coding-plan/glm-5.3"},
        "dsh": {"default": "glm-gptload/glm-5.3"},
        "pi": {"default": "glm-gptload/glm-5.3"},
    },
    "providers": {
        # 宿主 opencode 自配 provider：协议/地址/钥匙面归 opencode 配置，
        # 名片只记型号清单（换供应商＝改 selection＋本表，勿改代码）
        "zai-coding-plan": {
            "protocol": "opencode",
            "base_url": "",
            "key_env": "",
            "models": ["zai-coding-plan/glm-5.3-flash",
                       "zai-coding-plan/glm-5.3"],
        },
        # 容器 worker 名片（现值＝cordis.worker.yml / pi models.json 同源；
        # 本单不消费——containerrule 承接）
        "glm-gptload": {
            "protocol": "openai-completions",
            "base_url": "http://127.0.0.1:13579/proxy/zai-glm/api/coding/paas/v4",
            "key_env": "GLM_API_KEY",
            "models": ["glm-gptload/glm-5.3"],
            "params": {"contextWindow": 200000, "maxTokens": 32768},
        },
    },
}


def rule_path(home) -> str:
    """规则文件路径：$AGORA_HOME/.agora/model-rule.json。"""
    return os.path.join(os.fspath(home), RULE_REL)


_MODEL_SHAPE = re.compile(r"[^/]+/[^/]+")


def _validate(data):
    """形状闸：两块在位、opencode 档必在（default＋complex）、各缺省档
    呈 provider/model 形（消费端 resolve/oc._prompt_body 的不变量在装载
    期兑现——F-1 评审轮）。坏形 ValueError（OSError 族照抛：main.py
    rc=2 收口两族）。"""
    if not isinstance(data, dict):
        raise ValueError("model-rule.json 顶层须为 JSON 对象")  # noqa: TRY004
    sel = data.get("selection")
    if not isinstance(sel, dict) or not sel:
        raise ValueError("model-rule.json 缺 selection〔用哪个〕块")
    if not isinstance(sel.get("opencode"), dict):
        raise ValueError(  # noqa: TRY004
            "model-rule.json selection.opencode 缺失（resolve 消费不变量）")
    for host, item in sel.items():
        keys = ("default", "complex") if host == "opencode" else ("default",)
        for key in keys:
            value = item.get(key) if isinstance(item, dict) else None
            if not isinstance(value, str) or not _MODEL_SHAPE.fullmatch(value):
                raise ValueError(
                    f"model-rule.json selection.{host}.{key} 须非空"
                    f" provider/model 形 str（收到 {value!r}）")
    prov = data.get("providers")
    if not isinstance(prov, dict):
        raise ValueError("model-rule.json 缺 providers〔供应商名片〕块")  # noqa: TRY004
    for name, card in prov.items():
        if not isinstance(card, dict):
            raise ValueError(f"model-rule.json providers.{name} 须为对象名片")  # noqa: TRY004
    return data


def load(home) -> dict:
    """装载规则：缺文件＝现值深拷贝；坏文件 ValueError（组装根 fail-fast）。"""
    try:
        with open(rule_path(home), encoding="utf-8") as f:
            raw = f.read()
    except FileNotFoundError:
        return copy.deepcopy(DEFAULT_RULE)
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"model-rule.json 非法 JSON: {e}") from None
    return _validate(data)


def resolve(task_model, harness, rule):
    """落定共享小函数（A1）：显式 model 原样透传；未带且宿主为 opencode
    （缺省宿主）＝规则缺省档；容器宿主（dsh/pi）与未装配（rule None）
    回 None＝适配器兜底、现值行为不变。"""
    if task_model is not None:
        return task_model
    if rule is None or (harness or "opencode") != "opencode":
        return None
    return rule["selection"]["opencode"]["default"]
