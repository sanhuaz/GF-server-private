#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_gasha_draw.py — 采购抽奖（Dorm/gasha_draw）修复只读验收器。

用法（工作区根 D:/claude/gf/gfserver）：
    python -X utf8 -I tools/verify_gasha_draw.py

口径：
  * 只读：导入 server/handlers.py 之前先把 state.save / state.mutate /
    state.log_note 打成仅内存操作；每项测试用独立内存档（绝不写真实
    server/content/player/l1.json），运行前后对 l1.json 做 SHA256 比对。
  * 每项打印 PASS / FAIL；任一 FAIL → 退出码 1。
  * 不发起任何网络请求（仅本机文件/STC 表读取）。
"""
import ast
import copy
import hashlib
import inspect
import json
import os
import random
import sys
import textwrap
import traceback
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
GF_DIR = TOOLS_DIR.parent                      # .../gfserver
SERVER_DIR = GF_DIR / "server"
L1_FILE = SERVER_DIR / "content" / "player" / "l1.json"
SKIN_OK_FILE = SERVER_DIR / "data" / "gasha_skin_ok.json"

H = None          # handlers 模块（main 中赋值）
STATE = None      # state 模块（main 中赋值）
_NOTES = []       # state.log_note 打桩后的记录
_MEM = {"d": None}

GASHA_PRICE_KEYS = {
    "id", "item_id", "item_type", "pool", "exchange_cost", "is_exchange",
    "blackcard_exchange_cost", "is_blackcard_exchange",
}
SUCCESS_KEYS = {
    "furniture", "cosmetic", "cosmetic_item", "decompose",
    "decompose_list", "gift_id", "num", "exchange_tickets",
    "purchase_coin",
}
FAILURE_KEYS = SUCCESS_KEYS - {"purchase_coin"}


class CheckFailure(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise CheckFailure(msg)


# ---------------------------------------------------------------- 只读基础设施
def sha256(path):
    path = Path(path)
    if not path.exists():
        return "<missing>"
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_handlers():
    """导入 handlers，并把所有落盘入口打桩（只读）。"""
    global H, STATE
    for key in ("GF_GASHA_LOWSTAR", "GF_CLIENT_NOW", "GF_BP_NOW"):
        os.environ.pop(key, None)
    if str(SERVER_DIR) not in sys.path:
        sys.path.insert(0, str(SERVER_DIR))
    import state as state_mod

    state_mod.save = lambda d, note="": None

    def _mutate(fn, note=""):
        payload = copy.deepcopy(state_mod.load())
        return fn(payload)

    state_mod.mutate = _mutate
    state_mod.log_note = lambda note="": _NOTES.append(str(note))
    import handlers as handlers_mod

    handlers_mod._save_battle_state = lambda: None
    handlers_mod._clear_battle_l1 = lambda mid: None
    handlers_mod._finish_battle = lambda mid: None
    STATE = state_mod
    H = handlers_mod
    return handlers_mod


# ---------------------------------------------------------------- 内存档
def _load_mem():
    return _MEM["d"]


def _mutate_mem(fn, note=""):
    payload = copy.deepcopy(_MEM["d"])
    result = fn(payload)
    _MEM["d"] = payload
    return result


def with_memory(d, fn):
    """把 state.load / state.mutate 换成仅内存实现，结束后 finally 还原。"""
    old_load, old_mutate = STATE.load, STATE.mutate
    _MEM["d"] = copy.deepcopy(d)
    STATE.load = _load_mem
    STATE.mutate = _mutate_mem
    try:
        return fn(_MEM)
    finally:
        STATE.load, STATE.mutate = old_load, old_mutate
        _MEM["d"] = None


def with_choices(fake, fn):
    """临时替换 random.choices，结束后 finally 还原。"""
    old = random.choices
    random.choices = fake
    try:
        return fn()
    finally:
        random.choices = old


# ---------------------------------------------------------------- 小工具
def new_player(coins=1000, tickets=0, furniture=None, skins=None,
               gifts=None, seq=100):
    items = [{"id": "9000001", "item_id": "41", "number": str(coins),
              "last_recover_time": "0"},
             {"id": "9000002", "item_id": "42", "number": str(tickets),
              "last_recover_time": "0"}]
    return {
        "user_info": {"id": "u-verify"},
        "item_with_user_info": items,
        "furniture_with_user_info": list(furniture or []),
        "skin_with_user_info": dict(skins or {}),
        "gift_with_user_info": list(gifts or []),
        "furniture_id_seq": seq,
        "quest_progress": {},
    }


def item_num(d, iid):
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == str(iid):
            return int(it.get("number") or 0)
    return 0


def pool_years_and_prizes():
    pools, prizes = H._gasha_pools()
    newest = max(int(p["id"]) for p in pools)
    return newest, prizes


def native_skins_by_year():
    """按 _gasha_pools 的口径独立重算每个年份自身的皮肤 id 集合。"""
    classes = H.stc("furniture_classes")
    class_year = {}
    for c in classes:
        if int(c.get("is_showed") or 0) != 1:
            continue
        y = int(c.get("years") or 0)
        if y:
            class_year[int(c["id"])] = y
    out = {}
    for s in H.stc("skin"):
        if int(s.get("is_hidden") or 0) == 1:
            continue
        y = class_year.get(int(s.get("class_id") or 0))
        if y:
            out.setdefault(y, set()).add(int(s["id"]))
    return out


def native_skin_prize():
    newest, prizes = pool_years_and_prizes()
    native = native_skins_by_year().get(newest, set())
    for p in prizes:
        if (str(p["pool"]) == str(newest) and int(p["item_type"]) == 2
                and int(p["item_id"]) in native):
            return newest, prizes, native, p
    raise CheckFailure("最新池 %s 没有年份自身皮肤奖品行" % newest)


def return_dict_keys(fn):
    """函数源码里所有 `return {…}` 的直接字典键集合。"""
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            out.append({
                k.value for k in node.value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            })
    return out


# ---------------------------------------------------------------- 断言项
def test_ten_draw():
    newest = pool_years_and_prizes()[0]
    calls = {"n": 0}

    def fake(seq, weights=None, k=1):
        calls["n"] += 1
        return [seq[0]]

    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 10})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=1000, tickets=0),
                lambda mem: with_choices(fake, lambda: run(mem)))
    res, d = out["res"], out["d"]
    check(len(res["furniture"]) == 11,
          "十连 furtiture 行数=%d" % len(res["furniture"]))
    check(res["num"] == 11, "十连 num=%r" % (res["num"],))
    check(set(res.keys()) == SUCCESS_KEYS,
          "十连响应键=%r" % (sorted(res.keys()),))
    check(item_num(d, 41) == 900, "十连后采购币=%d" % item_num(d, 41))
    check(item_num(d, 42) == 11, "十连后兑换券=%d" % item_num(d, 42))
    check(res["exchange_tickets"] == 11,
          "十连 exchange_tickets=%r" % (res["exchange_tickets"],))
    check(res.get("purchase_coin") == 900,
          "十连 purchase_coin=%r" % (res.get("purchase_coin"),))
    ids = [r["dorm_with_user_id"] for r in res["furniture"]]
    check(len(set(ids)) == 11,
          "十连 dorm_with_user_id 重复: %r" % (ids,))
    check(calls["n"] == 11, "十连抽取次数=%d" % calls["n"])
    note = _NOTES[-1] if _NOTES else ""
    check("抽 11" in note and "新皮肤" in note and "重复皮肤" in note,
          "log_note 未记录抽数/新皮肤/重复皮肤: %r" % (note,))
    return "11 行 / 扣 100 / 券 +11 / 9 键 / num=11"


def test_single_draw():
    newest = pool_years_and_prizes()[0]
    calls = {"n": 0}

    def fake(seq, weights=None, k=1):
        calls["n"] += 1
        return [seq[0]]

    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 1})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=1000, tickets=0),
                lambda mem: with_choices(fake, lambda: run(mem)))
    res, d = out["res"], out["d"]
    check(len(res["furniture"]) == 1,
          "单抽 furtiture 行数=%d" % len(res["furniture"]))
    check(res["num"] == 1, "单抽 num=%r" % (res["num"],))
    check(set(res.keys()) == SUCCESS_KEYS,
          "单抽响应键=%r" % (sorted(res.keys()),))
    check(item_num(d, 41) == 990, "单抽后采购币=%d" % item_num(d, 41))
    check(item_num(d, 42) == 1, "单抽后兑换券=%d" % item_num(d, 42))
    check(res["exchange_tickets"] == 1,
          "单抽 exchange_tickets=%r" % (res["exchange_tickets"],))
    check(calls["n"] == 1, "单抽抽取次数=%d" % calls["n"])
    return "1 行 / 扣 10 / 券 +1 / num=1"


def test_candidate():
    newest, prizes = pool_years_and_prizes()
    native = native_skins_by_year().get(newest, set())
    check(native, "最新池 %s 无年份自身皮肤" % newest)
    with open(SKIN_OK_FILE, encoding="utf-8") as f:
        ok_skins = {int(x) for x in json.load(f)}
    capture = {}

    def fake(seq, weights=None, k=1):
        capture["cand"] = list(seq)
        capture["weights"] = list(weights or [])
        return [seq[0]]

    def run(mem):
        H.dorm_gasha_draw(0, {"gasha_id": str(newest), "draw_type": 1})

    with_memory(new_player(),
                lambda mem: with_choices(fake, lambda: run(mem)))
    cand = capture["cand"]
    weights = capture["weights"]
    skin_rows = [p for p in cand if int(p["item_type"]) == 2]
    check(len(skin_rows) >= 1, "最新池 %s 抽奖候选无皮肤行" % newest)
    check(any(int(p["item_id"]) in native for p in skin_rows),
          "候选皮肤不含任何本池年份自身皮肤")
    bad_native = [p["item_id"] for p in skin_rows
                  if int(p["item_id"]) not in native]
    check(not bad_native, "候选混入非本池年份皮肤: %r" % (bad_native[:5],))
    extra_hits = [p["item_id"] for p in skin_rows
                  if int(p["item_id"]) in ok_skins
                  and int(p["item_id"]) not in native]
    check(not extra_hits,
          "候选混入 gasha_skin_ok 非本池皮肤: %r" % (extra_hits[:5],))
    check(all(str(p["pool"]) == str(newest) for p in cand),
          "候选混入非本池行（含黑卡）")
    check(all(int(p["item_type"]) in (1, 2) for p in cand),
          "候选出现非法 item_type")
    check(len(weights) == len(cand),
          "权重长度=%d 候选=%d" % (len(weights), len(cand)))
    check(all(w > 0 for w in weights), "出现 <=0 权重: %r" % (weights,))
    check(H.GASHA_SKIN_WEIGHT_OK > H.GASHA_SKIN_WEIGHT_RISK > 0,
          "可展示名单内外权重分档异常: ok=%r risk=%r"
          % (H.GASHA_SKIN_WEIGHT_OK, H.GASHA_SKIN_WEIGHT_RISK))
    for p, w in zip(cand, weights):
        if int(p["item_type"]) == 2:
            want = (H.GASHA_SKIN_WEIGHT_OK
                    if int(p["item_id"]) in ok_skins
                    else H.GASHA_SKIN_WEIGHT_RISK)
            check(w == want, "皮肤 %s 权重=%r（应 %r）"
                  % (p["item_id"], w, want))
        else:
            want = max(1, 6 - H._furniture_rank(p["item_id"]))
            check(w == want, "家具 %s 权重=%r（应 %r）"
                  % (p["item_id"], w, want))
    black = [p for p in prizes if str(p["pool"]) == "1"]
    check(black, "数据里找不到黑卡行（异常）")
    check(not any(str(p["pool"]) == "1" for p in cand), "候选混入黑卡行")
    all_skins = [p for p in prizes
                 if str(p["pool"]) == str(newest)
                 and int(p["item_type"]) == 2]
    check(len(all_skins) > len(skin_rows),
          "reward_list 的额外兑换皮肤被误删（全部=%d 候选=%d）"
          % (len(all_skins), len(skin_rows)))
    fur_all = [p for p in prizes
               if str(p["pool"]) == str(newest) and int(p["item_type"]) == 1]
    check(len(fur_all) == 596, "最新池家具行=%d（应 596）" % len(fur_all))
    return ("最新池 %s 候选 %d 行（原生皮肤 %d 只）；排除 extra 皮肤 %d 只；"
            "家具 %d 行；皮肤权重按可展示名单分档且 <= %.3f"
            % (newest, len(cand), len(skin_rows),
               len(ok_skins - native), len(fur_all),
               H.GASHA_SKIN_WEIGHT_OK))


def test_skin_new():
    newest, prizes, native, skin_p = native_skin_prize()
    sid = int(skin_p["item_id"])
    pid = skin_p["id"]

    def fake(seq, weights=None, k=1):
        hit = [p for p in seq
               if int(p["item_type"]) == 2 and int(p["item_id"]) == sid]
        check(hit, "候选池中找不到皮肤奖品行 %s" % sid)
        return [hit[0]]

    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 1})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=1000, tickets=0),
                lambda mem: with_choices(fake, lambda: run(mem)))
    res, d = out["res"], out["d"]
    check(set(res.keys()) == SUCCESS_KEYS,
          "未拥有皮肤响应键=%r" % (sorted(res.keys()),))
    check(len(res["furniture"]) == 1,
          "未拥有皮肤 furtiture 行数=%d" % len(res["furniture"]))
    row = res["furniture"][0]
    check(row["id"] == pid,
          "furniture 行 id=%r（应为奖品 id %r）" % (row["id"], pid))
    check(row["num"] == 1 and row["decompose"] == 0
          and row["decompose_list"] == [], "皮肤奖品行字段=%r" % (row,))
    check("dorm_with_user_id" in row, "皮肤奖品行缺 dorm_with_user_id")
    check(res["cosmetic"] == [],
          "cosmetic 必须为空（客户端把 cosmetic 逐项 GameData::AddItem 当 item id，"
          "皮肤 id 会 ArgumentOutOfRangeException）: %r" % (res["cosmetic"],))
    check(str(sid) in (d.get("skin_with_user_info") or {}),
          "skin_with_user_info 未新增 %s" % sid)
    sk = d["skin_with_user_info"][str(sid)]
    check(sk.get("skin_id") == str(sid) and sk.get("user_id") == "u-verify"
          and sk.get("is_read") == "0", "皮肤入库记录=%r" % (sk,))
    check(not (d.get("furniture_with_user_info") or []),
          "皮肤被误写进 furniture_with_user_info")
    check(d.get("furniture_id_seq") == row["dorm_with_user_id"],
          "furniture_id_seq=%r 未随皮肤占号持久化"
          % (d.get("furniture_id_seq"),))
    check(res["decompose"] == [] and res["cosmetic_item"] == []
          and res["decompose_list"] == [] and res["gift_id"] == 0,
          "未拥有皮肤的分解键应全空: %r"
          % ([res["decompose"], res["cosmetic_item"],
              res["decompose_list"], res["gift_id"]],))
    check(item_num(d, 41) == 990 and item_num(d, 42) == 1,
          "扣费/券异常: 采购币=%d 券=%d"
          % (item_num(d, 41), item_num(d, 42)))
    note = _NOTES[-1] if _NOTES else ""
    check("1 新皮肤" in note and "0 重复皮肤" in note,
          "log_note 未记录新得皮肤数: %r" % (note,))
    return "皮肤 %s 入皮肤库、占一行奖品 id=%s、无家具实例" % (sid, pid)


def test_skin_dup():
    newest, prizes, native, skin_p = native_skin_prize()
    sid = int(skin_p["item_id"])
    pid = skin_p["id"]

    def fake(seq, weights=None, k=1):
        hit = [p for p in seq
               if int(p["item_type"]) == 2 and int(p["item_id"]) == sid]
        check(hit, "候选池中找不到皮肤奖品行 %s" % sid)
        return [hit[0]]

    wins = []
    # None：gift_with_user_info 无该 gift → 新建 number="1"
    # "2" ：已有该 gift number="2" → +1 成 "3"
    for old_num in (None, "2"):
        old_skins = {str(sid): {"skin_id": str(sid), "user_id": "u-verify",
                                "is_read": "1"}}
        gifts = [] if old_num is None else [
            {"item_id": str(sid), "number": old_num}]
        out = {}

        def run(mem):
            res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                        "draw_type": 1})
            out["res"], out["d"] = res, mem["d"]

        with_memory(new_player(coins=1000, tickets=0, skins=old_skins,
                               gifts=gifts),
                    lambda mem: with_choices(fake, lambda: run(mem)))
        res, d = out["res"], out["d"]
        check(res["decompose"] == res["cosmetic_item"] == res["decompose_list"] == [],
              "重复皮肤不能再向头像回调发送皮肤 ID")
        check(res["cosmetic"] == [],
              "重复皮肤不应进 cosmetic: %r" % (res["cosmetic"],))
        check(len(res["furniture"]) == 1,
              "重复皮肤 furtiture 行数=%d" % len(res["furniture"]))
        row = res["furniture"][0]
        check(row["id"] == pid and row["decompose"] == 1
              and row["decompose_list"] == [],
              "重复皮肤奖品行=%r" % (row,))
        check("dorm_with_user_id" in row,
              "重复皮肤奖品行缺 dorm_with_user_id")
        sk = d.get("skin_with_user_info") or {}
        check(sk == old_skins,
              "重复皮肤改动了 skin_with_user_info: %r" % (sk,))
        check(not (d.get("furniture_with_user_info") or []),
              "重复皮肤误写 furniture_with_user_info")
        grows = [r for r in (d.get("gift_with_user_info") or [])
                 if str(r.get("item_id")) == str(sid)]
        want_num = "1" if old_num is None else str(int(old_num) + 1)
        check(len(grows) == 1 and grows[0].get("number") == want_num,
              "gift_with_user_info 补偿=%r（应 number=%s）"
              % (grows, want_num))
        check(item_num(d, 41) == 990 and item_num(d, 42) == 1,
              "扣费/券异常: 采购币=%d 券=%d"
              % (item_num(d, 41), item_num(d, 42)))
        note = _NOTES[-1] if _NOTES else ""
        check("0 新皮肤" in note and "1 重复皮肤" in note,
              "log_note 未记录重复皮肤数: %r" % (note,))
        wins.append(grows[0].get("number"))
    return "重复皮肤 %s：decompose 正确、gift +1（number=%s）、皮肤库不变" % (
        sid, "/".join(wins))


def test_ten_with_skin():
    newest, prizes, native, skin_p = native_skin_prize()
    sid = int(skin_p["item_id"])
    pid = skin_p["id"]
    calls = {"i": 0}

    def fake(seq, weights=None, k=1):
        idx = calls["i"]
        calls["i"] += 1
        if idx == 3:
            hit = [p for p in seq
                   if int(p["item_type"]) == 2
                   and int(p["item_id"]) == sid]
            check(hit, "候选池中找不到皮肤奖品行 %s" % sid)
            return [hit[0]]
        fur = [p for p in seq if int(p["item_type"]) == 1]
        check(fur, "候选池中没有家具行")
        return [fur[0]]

    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 10})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=1000, tickets=0),
                lambda mem: with_choices(fake, lambda: run(mem)))
    res, d = out["res"], out["d"]
    check(calls["i"] == 11, "十连抽取次数=%d" % calls["i"])
    check(len(res["furniture"]) == 11,
          "十连含皮肤 furtiture 行数=%d" % len(res["furniture"]))
    check(res["num"] == 11, "十连含皮肤 num=%r" % (res["num"],))
    check(set(res.keys()) == SUCCESS_KEYS,
          "十连含皮肤响应键=%r" % (sorted(res.keys()),))
    check(item_num(d, 41) == 900,
          "十连含皮肤采购币=%d" % item_num(d, 41))
    check(item_num(d, 42) == 11,
          "十连含皮肤兑换券=%d" % item_num(d, 42))
    check(res["exchange_tickets"] == 11,
          "十连含皮肤 exchange_tickets=%r" % (res["exchange_tickets"],))
    check(res["cosmetic"] == [],
          "十连含皮肤 cosmetic 必须为空（客户端按 item id AddItem）: %r"
          % (res["cosmetic"],))
    check(str(sid) in (d.get("skin_with_user_info") or {}),
          "十连含皮肤未入 skin_with_user_info")
    skin_rows = [r for r in res["furniture"] if r["id"] == pid]
    check(len(skin_rows) == 1 and skin_rows[0]["decompose"] == 0,
          "十连皮肤奖品行=%r" % (skin_rows,))
    check(len(d.get("furniture_with_user_info") or []) == 1,
          "十连家具实例数=%d（应 1）"
          % len(d.get("furniture_with_user_info") or []))
    ids = [r["dorm_with_user_id"] for r in res["furniture"]]
    check(len(set(ids)) == 11,
          "十连含皮肤 dorm_with_user_id 重复: %r" % (ids,))
    return "11 行（含皮肤奖品行 id=%s）、券 +11、扣 100" % pid


def test_reward_rows():
    newest, prizes = pool_years_and_prizes()
    bad = [(p.get("id"), sorted(p.keys())) for p in prizes
           if set(p.keys()) != GASHA_PRICE_KEYS]
    check(not bad,
          "reward_list 行键集不符 GashaPrize 8 键: %r" % (bad[:5],))
    und = [(p.get("id"),
            sorted(k for k in p.keys() if str(k).startswith("_")))
           for p in prizes
           if any(str(k).startswith("_") for k in p.keys())]
    check(not und, "reward_list 出现下划线私有键: %r" % (und[:5],))
    out = {}

    def run(mem):
        out["res"] = H.dorm_gasha(0, {})
        out["d"] = mem["d"]

    with_memory(new_player(), lambda mem: run(mem))
    rows = out["res"].get("reward_list") or []
    check(rows, "Dorm/gasha reward_list 为空")
    bad2 = [(p.get("id"), sorted(p.keys())) for p in rows
            if set(p.keys()) != GASHA_PRICE_KEYS]
    check(not bad2,
          "Dorm/gasha reward_list 行键集不符 8 键: %r" % (bad2[:5],))
    und2 = [(p.get("id"),
             sorted(k for k in p.keys() if str(k).startswith("_")))
            for p in rows
            if any(str(k).startswith("_") for k in p.keys())]
    check(not und2,
          "Dorm/gasha reward_list 出现下划线私有键: %r" % (und2[:5],))
    return "reward_list %d 行均恰为 GashaPrize 8 键、无下划线私有键" % len(rows)


def test_static():
    src = inspect.getsource(H.dorm_gasha_draw)
    check("tickets = draw + (1 if draw == 10 else 0)" in src,
          "dorm_gasha_draw 缺固定赠送券公式 tickets = draw + "
          "(1 if draw == 10 else 0)")
    keysets = return_dict_keys(H.dorm_gasha_draw)
    check(SUCCESS_KEYS in keysets,
          "成功分支响应键集不符: %r" % (keysets,))
    check(FAILURE_KEYS in keysets,
          "失败分支响应键集不符: %r" % (keysets,))
    for word in ("movie", "play_video", "animation"):
        check(word not in src, "源码出现伪过场键 %s" % word)
    check(H.ITEM_EXCHANGE_COIN == 42,
          "ITEM_EXCHANGE_COIN=%r" % (H.ITEM_EXCHANGE_COIN,))
    check("cosmetic.append" not in src,
          "dorm_gasha_draw 仍向 cosmetic 塞 id（客户端逐项 AddItem）")
    check('"cosmetic": []' in src,
          "成功分支 cosmetic 应为空数组（皮肤演出走 furniture 奖品行）")
    return ("源码含 tickets = draw + (1 if draw == 10 else 0)；"
            "成功 9 键 / 失败 8 键不变；cosmetic 恒空")


def test_insufficient():
    newest = pool_years_and_prizes()[0]
    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 10})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=5, tickets=0), lambda mem: run(mem))
    res, d = out["res"], out["d"]
    check(set(res.keys()) == FAILURE_KEYS,
          "币不足响应键=%r" % (sorted(res.keys()),))
    check(res["num"] == 0 and res["exchange_tickets"] == 0
          and res["furniture"] == [] and res["cosmetic"] == []
          and res["decompose"] == [] and res["decompose_list"] == [],
          "币不足响应=%r" % (res,))
    check(item_num(d, 41) == 5 and item_num(d, 42) == 0,
          "币不足仍扣费: 采购币=%d 券=%d"
          % (item_num(d, 41), item_num(d, 42)))
    return "币不足回原 8 键、不扣费不入券"


def test_all_pools_share():
    """review 复核：每个池的有效单抽出皮率 <= 1%；名单外皮肤降权且不为 0。"""
    with open(SKIN_OK_FILE, encoding="utf-8") as f:
        ok_skins = {int(x) for x in json.load(f)}
    pools, prizes = H._gasha_pools()
    years = sorted(int(p["id"]) for p in pools)
    native = native_skins_by_year()
    top = ("", 0.0)
    for y in years:
        capture = {}

        def fake(seq, weights=None, k=1):
            capture["cand"] = list(seq)
            capture["weights"] = list(weights or [])
            return [seq[0]]

        def run(mem):
            H.dorm_gasha_draw(0, {"gasha_id": str(y), "draw_type": 1})

        with_memory(new_player(coins=1000, tickets=0),
                    lambda mem: with_choices(fake, lambda: run(mem)))
        cand = capture["cand"]
        weights = capture["weights"]
        check(len(weights) == len(cand), "池 %s 权重长度不符" % y)
        skin_rows = [(p, w) for p, w in zip(cand, weights)
                     if int(p["item_type"]) == 2]
        nok = native.get(y, set())
        check(skin_rows, "池 %s 候选无皮肤" % y)
        bad = [p["item_id"] for p, _ in skin_rows
               if int(p["item_id"]) not in nok]
        check(not bad, "池 %s 混入非本池年份皮肤: %r" % (y, bad[:5]))
        check(all(str(p["pool"]) == str(y) for p in cand),
              "池 %s 候选混入非本池行" % y)
        check(all(w > 0 for _, w in skin_rows),
              "池 %s 出现 <=0 皮肤权重" % y)
        for p, w in skin_rows:
            want = (H.GASHA_SKIN_WEIGHT_OK
                    if int(p["item_id"]) in ok_skins
                    else H.GASHA_SKIN_WEIGHT_RISK)
            check(w == want, "池 %s 皮肤 %s 权重=%r（应 %r）"
                  % (y, p["item_id"], w, want))
        okw = [w for p, w in skin_rows if int(p["item_id"]) in ok_skins]
        rkw = [w for p, w in skin_rows if int(p["item_id"]) not in ok_skins]
        if okw and rkw:
            check(min(okw) > max(rkw),
                  "池 %s 名单外皮肤未按可展示名单降权" % y)
        fur_w = [(p, w) for p, w in zip(cand, weights)
                 if int(p["item_type"]) == 1]
        for p, w in fur_w:
            want = max(1, 6 - H._furniture_rank(p["item_id"]))
            check(w == want, "池 %s 家具 %s 权重=%r（应 %r）"
                  % (y, p["item_id"], w, want))
        total_w = sum(weights)
        skin_w = sum(w for _, w in skin_rows)
        share = skin_w / total_w
        check(share <= 0.01,
              "池 %s 单抽出皮率 %.4f%% 超过 1%% (skin_w=%.5f total=%.5f)"
              % (y, share * 100, skin_w, total_w))
        if share > top[1]:
            top = (str(y), share)
    return ("%d 个池单抽出皮率均 <=1%%（最高 %s=%.2f%%）；名单内皮肤权重 %.3f、"
            "名单外 %.3f（降权 1/4，均 >0）"
            % (len(years), top[0], top[1] * 100,
               H.GASHA_SKIN_WEIGHT_OK, H.GASHA_SKIN_WEIGHT_RISK))


def test_facade_cache():
    """review 复核：handlers facade 上的 _POOL_NATIVE_SKINS 不能是空表。"""
    pools, prizes = H._gasha_pools()
    native = native_skins_by_year()
    check(H._POOL_NATIVE_SKINS,
          "handlers._POOL_NATIVE_SKINS 为空（facade 陈旧引用）")
    for y, sids in native.items():
        got = set(H._POOL_NATIVE_SKINS.get(y, set()))
        check(got == set(sids),
              "facade _POOL_NATIVE_SKINS[%s]=%r（应 %r）"
              % (y, sorted(got)[:6], sorted(sids)[:6]))
    newest = max(int(p["id"]) for p in pools)
    check(newest in H._POOL_NATIVE_SKINS,
          "facade _POOL_NATIVE_SKINS 缺最新池 %s" % newest)
    return ("handlers._POOL_NATIVE_SKINS 与 %d 个年份自身皮肤集合一致（最新池 %s）"
            % (len(native), newest))


def test_lowstar_rearm():
    """review 复核：重置 handlerse._GASHA_LOWSTAR_LOGGED 后低星日志能重打。"""
    old_flag = H._GASHA_LOWSTAR_LOGGED
    try:
        for i in (1, 2):
            H._GASHA_LOWSTAR_LOGGED = False
            _NOTES.clear()
            H._gasha_pools()
            note = next((n for n in _NOTES if "低星补充" in n), "")
            check(bool(note) and "year=" in note and "rank=" in note,
                  "第 %d 次重置 _GASHA_LOWSTAR_LOGGED 后未重打低星日志: %r"
                  % (i, list(_NOTES)))
    finally:
        H._GASHA_LOWSTAR_LOGGED = old_flag
    return "连续两次重置 _GASHA_LOWSTAR_LOGGED 均重新打低星日志"


def client_decompose_counts(decompose):
    """按 RequestDrawRewardHandle 反汇编模拟客户端 decompose 汇总。

    内层 gift 循环的上界是 len(decompose)（0x349921c-0x34993e8 的
    get_Count(x21)，x21=decompose），不是 decompose_list 的长度；
    元素越界在真实客户端就是 LitJson.JsonData.get_Item(Int32) 抛异常。"""
    d = len(decompose)
    counts = {}
    for i in range(d):
        row = decompose[i]
        check("cosmetic_item" in row and "decompose_list" in row,
              "decompose[%d] 缺键: %r" % (i, row))
        lst = row["decompose_list"]
        for j in range(d):
            check(j < len(lst),
                  "decompose[%d].decompose_list 长度 %d < 客户端上界 %d"
                  % (i, len(lst), d))
            e = lst[j]
            gid = int(e["gift_id"])
            num = int(e["num"])
            counts[gid] = counts.get(gid, 0) + num
    return counts


def test_multi_dup_decompose():
    """多只重复皮肤只走奖品行，客户端与服务端赠礼一致。"""
    newest = pool_years_and_prizes()[0]
    native = native_skins_by_year().get(newest, set())
    pools, prizes = H._gasha_pools()
    skin_prizes = [p for p in prizes
                   if str(p["pool"]) == str(newest)
                   and int(p["item_type"]) == 2
                   and int(p["item_id"]) in native]
    check(len(skin_prizes) >= 2, "最新池不足 2 只原生皮肤")
    a, b = skin_prizes[0], skin_prizes[1]
    sid_a, sid_b = int(a["item_id"]), int(b["item_id"])
    check(sid_a != sid_b, "取到同一只皮肤")
    # 先验证模拟器能识别旧故障形态（D 行、每行只 1 条 gift → j=1 越界）。
    bad_shape = [{"cosmetic_item": sid_a,
                  "decompose_list": [{"gift_id": sid_a, "num": 1}]}
                 for _ in range(2)]
    try:
        client_decompose_counts(bad_shape)
    except CheckFailure:
        pass
    else:
        raise CheckFailure("客户端模拟未识别旧 1 条/行形态的越界")
    old_skins = {
        str(sid_a): {"skin_id": str(sid_a), "user_id": "u-verify",
                     "is_read": "1"},
        str(sid_b): {"skin_id": str(sid_b), "user_id": "u-verify",
                     "is_read": "1"},
    }
    gifts = [{"item_id": str(sid_a), "number": "5"}]
    plan = [a, b, a]                    # A×2 + B×1 共 3 次重复
    calls = {"i": 0}

    def fake(seq, weights=None, k=1):
        i = calls["i"]
        calls["i"] += 1
        if i < len(plan):
            want = int(plan[i]["id"])
            hit = [x for x in seq if int(x["id"]) == want]
            check(hit, "候选池缺奖品行 %r" % (want,))
            return [hit[0]]
        fur = [x for x in seq if int(x["item_type"]) == 1]
        check(fur, "候选池没有家具行")
        return [fur[0]]

    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 10})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=1000, tickets=0, skins=old_skins,
                           gifts=gifts),
                lambda mem: with_choices(fake, lambda: run(mem)))
    res, d = out["res"], out["d"]
    check(calls["i"] == 11, "十连抽取次数=%d" % calls["i"])
    check(len(res["furniture"]) == 11,
          "十连 furtiture 行数=%d" % len(res["furniture"]))
    check(res["cosmetic"] == [],
          "cosmetic 必须为空: %r" % (res["cosmetic"],))
    # GetReward 按奖品行各发一次礼物，不能再通过头像回调重复发放。
    check(res["decompose"] == res["cosmetic_item"] == res["decompose_list"] == [],
          "重复皮肤不应触发头像回调")
    counts = client_decompose_counts(res["decompose"])
    by_id = {p["id"]: p["item_id"] for p in skin_prizes}
    for row in res["furniture"]:
        if row["id"] in by_id:
            check(row["decompose"] == 1 and row["decompose_list"] == [], "重复标记异常")
            sid = int(by_id[row["id"]])
            counts[sid] = counts.get(sid, 0) + 1
    check(counts == {sid_a: 2, sid_b: 1},
          "客户端模拟礼物计数=%r（应 %r）"
          % (counts, {sid_a: 2, sid_b: 1}))
    grows = {str(r.get("item_id")): r.get("number")
             for r in (d.get("gift_with_user_info") or [])}
    check(grows.get(str(sid_a)) == "7",
          "gift A 记录=%r（5+2→7）" % (grows.get(str(sid_a)),))
    check(grows.get(str(sid_b)) == "1",
          "gift B 记录=%r（应 1）" % (grows.get(str(sid_b)),))
    check((d.get("skin_with_user_info") or {}) == old_skins,
          "重复皮肤改动了 skin_with_user_info")
    check(item_num(d, 41) == 900 and item_num(d, 42) == 11,
          "扣费/券异常: 采购币=%d 券=%d"
          % (item_num(d, 41), item_num(d, 42)))
    return ("3 次重复皮肤（A×2 / B×1），无头像回调，"
            "客户端与服务端赠礼一致")


def test_eleven_dup_decompose():
    """十连全重复，每只只发一件礼物。"""
    newest = pool_years_and_prizes()[0]
    native = native_skins_by_year().get(newest, set())
    pools, prizes = H._gasha_pools()
    skin_p = next(p for p in prizes
                  if str(p["pool"]) == str(newest)
                  and int(p["item_type"]) == 2
                  and int(p["item_id"]) in native)
    sid = int(skin_p["item_id"])
    old_skins = {str(sid): {"skin_id": str(sid), "user_id": "u-verify",
                            "is_read": "1"}}
    calls = {"i": 0}

    def fake(seq, weights=None, k=1):
        calls["i"] += 1
        hit = [x for x in seq
               if int(x["id"]) == int(skin_p["id"])]
        check(hit, "候选池缺皮肤奖品行 %r" % (skin_p["id"],))
        return [hit[0]]

    out = {}

    def run(mem):
        res = H.dorm_gasha_draw(0, {"gasha_id": str(newest),
                                    "draw_type": 10})
        out["res"], out["d"] = res, mem["d"]

    with_memory(new_player(coins=1000, tickets=0, skins=old_skins),
                lambda mem: with_choices(fake, lambda: run(mem)))
    res, d = out["res"], out["d"]
    check(calls["i"] == 11, "十连抽取次数=%d" % calls["i"])
    check(len(res["furniture"]) == 11,
          "furtiture 行数=%d" % len(res["furniture"]))
    check(res["decompose"] == res["cosmetic_item"] == res["decompose_list"] == [],
          "重复皮肤不应触发头像回调")
    check(all(r["id"] == skin_p["id"] and r["decompose"] == 1 and r["decompose_list"] == []
              for r in res["furniture"]), "11 行皮肤奖品应各分解一次")
    grows = {str(r.get("item_id")): r.get("number")
             for r in (d.get("gift_with_user_info") or [])}
    check(grows.get(str(sid)) == "11",
          "gift 记录=%r（应 11）" % (grows.get(str(sid)),))
    check(res["cosmetic"] == [],
          "cosmetic 必须为空: %r" % (res["cosmetic"],))
    check((d.get("skin_with_user_info") or {}) == old_skins,
          "重复皮肤改动了 skin_with_user_info")
    check(item_num(d, 41) == 900 and item_num(d, 42) == 11,
          "扣费/券异常: 采购币=%d 券=%d"
          % (item_num(d, 41), item_num(d, 42)))
    return "11 次重复同一皮肤，奖品逐行分解，gift×11"


TESTS = (
    ("1 十连 11 份（扣 100 / 券 +11 / 9 键 / num=11）", test_ten_draw),
    ("2 单抽 1 份（扣 10 / 券 +1 / num=1）", test_single_draw),
    ("3 最新池候选含年份自身皮肤、不含 extra 历史皮肤与黑卡",
     test_candidate),
    ("4a 强制命中未拥有皮肤", test_skin_new),
    ("4b 强制命中已拥有皮肤（重复分解）", test_skin_dup),
    ("5 十连中同时抽到皮肤", test_ten_with_skin),
    ("6 reward_list 行仅 GashaPrize 8 键（无下划线内部标记）",
     test_reward_rows),
    ("7 源码保留兑换券公式与响应键集", test_static),
    ("8 币不足失败分支仍为原 8 键（不扣费）", test_insufficient),
    ("9 全池单抽出皮率 <=1%、名单外皮肤降权、候选仅年份自身皮肤",
     test_all_pools_share),
    ("10 handlerse._POOL_NATIVE_SKINS 非空且与年份自身皮肤一致",
     test_facade_cache),
    ("11 重置 _GASHA_LOWSTAR_LOGGED 后低星日志重臂", test_lowstar_rearm),
    ("12 多只重复皮肤按奖品行分解，无头像回调",
     test_multi_dup_decompose),
    ("13 11 次重复同一皮肤，赠礼 11 件",
     test_eleven_dup_decompose),
)


def main(argv=None):
    before = sha256(L1_FILE)
    try:
        load_handlers()
    except Exception:
        traceback.print_exc()
        print("[FAIL] 0 导入 handlers/state 失败")
        print("SHA256_BEFORE l1.json %s" % before)
        return 1
    pass_n = fail_n = 0
    for label, fn in TESTS:
        try:
            detail = fn()
            pass_n += 1
            print("[PASS] %s — %s" % (label, detail))
        except Exception as e:
            fail_n += 1
            print("[FAIL] %s — %s" % (label, e))
    after = sha256(L1_FILE)
    unchangeed = before == after
    print("L1_UNCHANGED=%s" % unchangeed)
    print("SHA256_BEFORE l1.json %s" % before)
    print("SHA256_AFTER  l1.json %s" % after)
    if not unchangeed:
        fail_n += 1
        print("[FAIL] l1.json 哈希在测试前后不一致（真实档被改写）")
    print("TOTAL=%d PASS=%d FAIL=%d" % (pass_n + fail_n, pass_n, fail_n))
    return 1 if fail_n else 0


if __name__ == "__main__":
    sys.exit(main())
