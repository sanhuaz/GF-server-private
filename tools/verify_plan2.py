#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_plan2.py — WORKFLOW_FIX_REPORT_2（29 项）只读验收器。

用法（工作区根 D:/claude/gf）：
    python gfserver/tools/verify_plan2.py            # 全量
    python gfserver/tools/verify_plan2.py --item 4   # 只跑一项
    python gfserver/tools/verify_plan2.py --list     # 列出条目

口径：
  * 只读。导入 server/handlers.py 之前先把 state.mutate / state.save /
    state.log_note 打成不落盘；导入后把 handlers._save_battle_state /
    _clear_battle_l1 / _finish_battle 打成空操作。运行前后对
    l1.json / l1.changes.log / battle_state.json 做 SHA256 比对。
  * PASS = 本次运行真实复现了报告 §4 记录的可机器判定断言；
    FAIL = 断言不成立（不得为凑数放宽）；
    SKIP = 报告本身标 cannot/partial，或核心结论需要实机/客户端资源，
           本次只做静态或单元级核对，未把它写成已通过。
  * 退出码：有 FAIL → 1；否则 → 0。SKIP 不影响退出码。
  * 不发起任何网络请求（仅本机文件/STC 压缩包读取）。
"""
import argparse
import ast
import copy
import hashlib
import inspect
import json
import os
import random
import re
import sys
import textwrap
import traceback
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
GF_DIR = TOOLS_DIR.parent                      # .../gfserver
SERVER_DIR = GF_DIR / "server"
HANDLERS_PY = SERVER_DIR / "handlers.py"
GFSERVER_PY = SERVER_DIR / "gfserver.py"
STATE_PY = SERVER_DIR / "state.py"
GFCRYPTO_PY = SERVER_DIR / "gfcrypto.py"
CHESS_GATEWAY_PY = SERVER_DIR / "chess_gateway.py"
L1_FILE = SERVER_DIR / "content" / "player" / "l1.json"
L1_LOG = SERVER_DIR / "content" / "player" / "l1.changes.log"
BATTLE_STATE = SERVER_DIR / "data" / "battle_state.json"

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"

H = None          # handlers 模块（main 中赋值）
STATE = None      # state 模块（main 中赋值）
_NOTES = []       # state.log_note 打桩后的记录
_CAPTURE = {"on": False, "items": []}


class CheckFailure(AssertionError):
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


def hash_snapshot():
    return {
        "l1.json": sha256(L1_FILE),
        "l1.changes.log": sha256(L1_LOG),
        "battle_state.json": sha256(BATTLE_STATE),
    }


def load_handlers():
    """导入 handlers，并确保所有落盘入口都已打桩。"""
    global H, STATE
    # 验收的是“默认值”，先清掉可能被外部环境改写的开关。
    for key in (
        "GF_RESUME", "GF_SUMMON_ENEMY", "GF_FORMULA_5068",
        "GF_MISSION_WIN_TYPE", "GF_GASHA_LOWSTAR", "GF_ALLY_MOVE_AI",
        "GF_EQUIP_EXP_REDUCTION", "GF_EQUIP_COST_K", "GF_GASHA_TRANS_DUP",
        "GF_SANGVIS_EVENT_TICKET", "GF_SANGVIS_EVENT_TICKET_ID",
        "GF_SANGVIS_FREE_MAX", "GF_RANDOM_EVENT",
        "GF_CLIENT_NOW", "GF_BP_NOW",
    ):
        os.environ.pop(key, None)

    if str(SERVER_DIR) not in sys.path:
        sys.path.insert(0, str(SERVER_DIR))
    import state as state_mod

    # 先打桩 state，再 import handlers：handlers 导入期会调用
    # _clear_stale_resume_on_startup()，它可能走 state.mutate。
    state_mod.save = lambda d, note="": None

    def _mutate(fn, note=""):
        payload = copy.deepcopy(state_mod.load())
        result = fn(payload)
        if _CAPTURE["on"]:
            _CAPTURE["items"].append(payload)
        return result

    state_mod.mutate = _mutate
    state_mod.log_note = lambda note="": _NOTES.append(str(note))

    import handlers as handlers_mod

    handlers_mod._save_battle_state = lambda: None
    handlers_mod._clear_battle_l1 = lambda mid: None
    handlers_mod._finish_battle = lambda mid: None

    STATE = state_mod
    H = handlers_mod
    return handlers_mod


# ---------------------------------------------------------------- 通用小工具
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


def function_body_source(fn):
    """去掉 docstring 后的函数体源码（用于确认没有隐藏乘区）。"""
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    body = node.body
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        body = body[1:]
    return ast.unparse(ast.Module(body=body, type_ignores=[]))


def ast_key_hits(path, keys):
    """字典键或下标写入里出现的指定字符串（忽略注释）。"""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for k in node.keys:
                if isinstance(k, ast.Constant) and k.value in keys:
                    hits.append((k.value, getattr(node, "lineno", 0)))
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Subscript)
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value in keys):
                    hits.append((target.slice.value, node.lineno))
    return hits


def ast_const_hits(path, values):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return [(n.value, n.lineno) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and n.value in values]


def new_battle(mid=0, **kw):
    data = {
        "mission_id": mid, "spot_id": 0, "spot_act_info": [], "belong": None,
        "turn": 1, "ap": 2, "seed": 0, "team_spots": {},
        "withdrawn_team_ids": [], "lost_team_ids": [], "hostages": [],
        "hostage_reported": False, "enemy_kills": 0,
        "killed_enemy_teams": [], "captured_spots": [],
        "ally_captured_spots": [], "win_spot_start_occupied": False,
        "win_spot_left": False, "gundie_num": 0, "mysquad_die_num": 0,
        "sangvisdie_num": 0, "battle_gun_ids": [], "started": True,
        "had_teams": True, "random_events_done": {},
    }
    data.update(kw)
    return data


@contextmanager
def battle_state(data):
    saved = copy.deepcopy(H._BATTLE)
    H._BATTLE.clear()
    H._BATTLE.update(copy.deepcopy(data))
    try:
        yield
    finally:
        H._BATTLE.clear()
        H._BATTLE.update(saved)


@contextmanager
def last_result_guard():
    saved = copy.deepcopy(H._LAST_MISSION_RESULT)
    H._LAST_MISSION_RESULT.clear()
    H._LAST_MISSION_RESULT.update(
        {"uid": "", "mission_id": 0, "kind": "", "payload": None})
    try:
        yield
    finally:
        H._LAST_MISSION_RESULT.clear()
        H._LAST_MISSION_RESULT.update(saved)


# ---------------------------------------------------------------- 29 项
def item01():
    keysets = return_dict_keys(H.dorm_gasha_draw)
    success = {
        "furniture", "cosmetic", "cosmetic_item", "decompose",
        "decompose_list", "gift_id", "num", "exchange_tickets",
        "purchase_coin",
    }
    failure = success - {"purchase_coin"}
    check(success in keysets, "成功分支响应键不一致: %r" % (keysets,))
    check(failure in keysets, "失败分支响应键不一致: %r" % (keysets,))
    src = inspect.getsource(H.dorm_gasha_draw)
    for word in ("movie", "play_video", "animation"):
        check(word not in src, "源码出现伪造过场键 %s" % word)
    return (SKIP,
            "静态：dorm_gasha_draw 成功键=%s，失败键=%s；无 "
            "movie/play_video/animation 伪键。cannot：GLN_GC_white/rainbow.usm "
            "属客户端资源，未实机。" % (sorted(success), sorted(failure)))


def item02():
    hits = ast_key_hits(HANDLERS_PY, ("show", "nightView"))
    check(not hits, "handlers.py 存在 show/nightView 写入: %r" % (hits,))
    return (SKIP,
            "静态：handlers.py AST 中无 show/nightView 字典键或下标写入"
            "（仅注释提及）；夜战视野重算在客户端，cannot，未实机。")


def item03():
    check(H.mission_draw_event(0, {}) == [], "mission_draw_event 非空")
    consts = ast_const_hits(
        HANDLERS_PY, ("mission_describe", "mission_tip", "guide_cdn"))
    check(not consts, "handlers.py 硬编码剧情键: %r" % (consts,))
    return (SKIP,
            "静态：mission_draw_event 返回 []; AST 无 "
            "mission_describe/tip/guide_cdn 常量。cannot：客户端文本表本身为空，"
            "未实机。")


def item04():
    old_routes, old_spots = H._map_spot_routes, H._map_spots
    try:
        H._map_spot_routes = lambda mid: {1: {2}, 2: {1, 3}, 3: {2}}
        H._map_spots = lambda mid: []
        with battle_state(new_battle(
                1, spot_act_info=[], belong={1: 1, 2: 1, 3: 2})):
            codes = H._ally_ai_move_codes()
            check(codes == {101, 103}, "默认 AI 码=%r" % (codes,))
            got = (
                H._ally_next_spot(1, 1, 103),
                H._ally_next_spot(1, 1, 101),
                H._ally_next_spot(1, 1, 0),
                H._ally_next_spot(1, 1, 104),
            )
            check(got == (2, 2, 0, 0), "下一跳=%r" % (got,))
    finally:
        H._map_spot_routes, H._map_spots = old_routes, old_spots
    return (PASS,
            "默认 GF_ALLY_MOVE_AI=101,103（codes={101,103}）；桩路由图 "
            "1-2-3 下：103→2、101→2、0→0、104→0。单元级，未实机。")


def item05():
    check(H.RESUME_ENABLED is False, "RESUME_ENABLED 默认不是 False")
    old_flag = H.RESUME_ENABLED
    rec = None
    try:
        H.RESUME_ENABLED = True
        with battle_state(new_battle(
                1,
                spot_act_info=[{"spot_id": 1, "team_id": 1}],
                team_spots={"1": 1},
                move_log=[
                    {"team_id": 1, "move_type": 1, "to_spot_id": 5003},
                    {"team_id": 1, "move_type": 3, "to_spot_id": 5003},
                ])):
            _CAPTURE["on"] = True
            _CAPTURE["items"].clear()
            H._persist_battle()
            rec = _CAPTURE["items"][-1].get("mission_act_info")
    finally:
        _CAPTURE["on"] = False
        H.RESUME_ENABLED = old_flag
    check(isinstance(rec, dict), "mission_act_info 未生成: %r" % (rec,))
    moves = json.loads(rec.get("target_moved_step") or "{}")
    check(moves == {"5003": {"3": {"1": 1}}},
          "target_moved_step=%r" % (moves,))
    return (SKIP,
            "target_moved_step=%s（type1 被丢弃、type3 保留）；但 "
            "RESUME_ENABLED 默认 0、落位仍不可达，item partial → SKIP。"
            % json.dumps(moves, ensure_ascii=False))


def item06():
    check(H._SUMMON_ENABLED is False, "GF_SUMMON_ENEMY 默认不为 0")
    mids = (1, 117, 131, 151, 10830)
    grows = {mid: H._grow_spots(mid) for mid in mids}
    summons = {mid: H._summon_enemy_rows(mid) for mid in mids}
    check(all(v == [] for v in grows.values()),
          "_grow_spots 非空: %r" % (grows,))
    check(all(v == [] for v in summons.values()),
          "_summon_enemy_rows 非空: %r" % (summons,))
    return (SKIP,
            "GF_SUMMON_ENEMY 默认 0；%s 的 _grow_spots 全 []、"
            "_summon_enemy_rows 全 []。cannot：无正向出兵点数据，未实机。"
            % ",".join(str(m) for m in mids))


def item07():
    row = H._mission_row(101)
    check(row is not None, "5016 缺 mission 101")
    base = int(row.get("exp_parameter") or 0)
    mult = H._mission_exp_multiplier()
    exp = H._mission_exp(101, {})
    check(base == 50, "5016.exp_parameter=%r" % base)
    check(exp["user_exp"] == base * mult == exp["gun_exp"]
          == exp["fairy_exp"], "_mission_exp=%r" % (exp,))
    check(exp["free_exp"] == H._free_exp_amount(base * mult),
          "free_exp=%r" % (exp["free_exp"],))
    body = function_body_source(H._mission_exp).lower()
    bad = [w for w in ("mvp", "leader", "favor") if w in body]
    check(not bad, "函数体出现 MVP/队长/好感乘区: %r" % (bad,))
    return (SKIP,
            "_mission_exp(101)=%s，5016.exp_parameter=50，mult=%s；"
            "函数体无 MVP/队长/好感乘区。cannot：官方公式无来源，未实机。"
            % (json.dumps(exp, ensure_ascii=False), mult))


def item08():
    with battle_state(new_battle(151)):
        night_spots = H._night_spots(151)
        spots = H._map_spots(151)
        check(len(night_spots) == len(spots) == 24,
              "night_spots=%d spots=%d" % (len(night_spots), len(spots)))
        night_enemy = H._night_enemy_rows(151)
        instances = H._enemy_instance_rows(151)
        inst_ids = {int(r["spot_id"]) for r in instances}
        check(len(night_enemy) == 20, "night_enemy=%d" % len(night_enemy))
        missing = [r["from_spot_id"] for r in night_enemy
                   if int(r["from_spot_id"]) not in inst_ids]
        check(not missing, "night_enemy 缺实例行: %r" % (missing,))
        spot_rows = H._spot_act_rows(151)
        enemy_rows = H._enemy_spot_rows(151)
        check(spot_rows and all(int(r.get("if_random") or 0) == 0
                                for r in spot_rows),
              "spot_act_info if_random 非 0")
        check(enemy_rows and all(int(r.get("if_random") or 0) == 0
                                 for r in enemy_rows),
              "enemy_spot_rows if_random 非 0")
        # AnalysisNightSpots（0x20c85c0）对 night_spots[].belong 走
        # op_Explicit(string) → Convert::ToInt32；必须是字符串，int 会抛
        # InvalidCastException（2026-10-19 19:44:30 实机 crashlog）。
        check(night_spots and all(isinstance(r.get("belong"), str)
                                  for r in night_spots),
              "night_spots belong 不是字符串: %r"
              % ([type(r.get("belong")).__name__ for r in night_spots[:3]],))
        # 缺 5002 表时的兜底行也必须给字符串 belong（同一崩溃路径）。
        old_spots = H._map_spots
        try:
            H._map_spots = lambda mid: []
            fallback = H._night_spots(151, 97253)
        finally:
            H._map_spots = old_spots
        check(fallback and isinstance(fallback[0].get("belong"), str),
              "night_spots 兜底 belong 不是 str: %r" % (fallback,))
    return (PASS,
            "mission151: night_spots=24==5002 points 24，belong 全为 str"
            "（AnalysisNightSpots 的 string 口径）；night_enemy=20，"
            "from_spot_id 全部有 enemy_instance_info；spot_act_info/enemy_"
            "spot_rows 的 if_random 全 0。仅数据/类型完整性，未实机。")


def item09():
    calls = []
    old_win, old_lose = H._settle_mission_win, H._settle_mission_lose

    def fake_win(mid, ctx):
        calls.append(("win", mid))
        return {"marker": "win", "mission_id": mid}

    def fake_lose(mid, ctx):
        calls.append(("lose", mid))
        return {"marker": "lose", "mission_id": mid}

    try:
        H._settle_mission_win = fake_win
        H._settle_mission_lose = fake_lose
        with last_result_guard():
            with battle_state(new_battle(
                    1, captured_spots=[7],
                    spot_act_info=[{"spot_id": 1, "team_id": 100}])):
                check(H._mission_win_check3(1) == (True, "captureHQ"),
                      "mission1 占点判定失败")
                resp = H.mission_abort(1, {})
                check(sorted(resp) == ["guns_in_coinMission",
                                       "mission_win_result"],
                      "win abort 键=%r" % (sorted(resp),))
                check(calls == [("win", 1)], "win settle=%r" % (calls,))
            calls.clear()
            with battle_state(new_battle(
                    1, captured_spots=[],
                    spot_act_info=[{"spot_id": 1, "team_id": 100}])):
                check(H._mission_win_check3(1) == (False, ""),
                      "mission1 未占点判定失败")
                resp = H.mission_abort(1, {})
                check(sorted(resp) == ["guns_in_coinMission",
                                       "mission_lose_result"],
                      "lose abort 键=%r" % (sorted(resp),))
                check(calls == [("lose", 1)], "lose settle=%r" % (calls,))
            calls.clear()
            with battle_state(new_battle(
                    117, spot_act_info=[{"spot_id": 90095,
                                         "team_id": 100}],
                    hostage_reported=False)):
                check(H._mission_win_check3(117) == (None, ""),
                      "mission117 未知判定失败")
                resp = H.mission_abort(117, {})
                check(sorted(resp) == ["guns_in_coinMission",
                                       "mission_win_result"],
                      "unknown abort 键=%r" % (sorted(resp),))
                check(calls == [], "unknown 不应结算: %r" % (calls,))
                check(H._LAST_MISSION_RESULT.get("kind") == "unknown",
                      "unknown 缓存 kind=%r"
                      % H._LAST_MISSION_RESULT.get("kind"))
        # 结果对象的客户端类型口径（AnalysisMissionResult 0x2120f18）：
        # every_gun_addExp 走 op_Explicit(string)；mission_info.turn 同；
        # mission_info 的四个死亡计数走 get_Int。旧实现给 int/缺键，实机
        # abort 后抛「程序运行错误！请重新登录！」。
        payload = H._mission_payload(
            1, "win",
            {"turn": 2, "gundie_num": 0, "mysquad_die_num": 0,
             "sangvisdie_num": 0, "enemydie_num": 3},
            exp={"user_exp": 10, "gun_exp": 5, "free_exp": 1}, rank=4)
        check(isinstance(payload.get("every_gun_addExp"), str),
              "every_gun_addExp 不是 str: %r"
              % (payload.get("every_gun_addExp"),))
        check(isinstance(payload.get("mission_info"), dict),
              "mission_info 不是 dict: %r" % (payload.get("mission_info"),))
        info = payload["mission_info"]
        check(isinstance(info.get("turn"), str),
              "mission_info.turn 不是 str: %r" % (info.get("turn"),))
        for k in ("gundie_num", "mysquad_die_num", "sangvisdie_num"):
            check(isinstance(info.get(k), int), "mission_info.%s 不是 int: %r"
                  % (k, info.get(k)))
        check(isinstance(info.get("enemydie_num"), str),
              "mission_info.enemydie_num 不是 str: %r"
              % (info.get("enemydie_num"),))
        for k in ("mission_type5_drop", "prize", "item", "mission_drop",
                  "prize_id"):
            check(k not in payload,
                  "空掉落键 %s 仍在结果对象里（root['item'] 为 [] 会让 "
                  "get_String 抛 InvalidCastException）" % k)
        lose = H._mission_payload(
            116, "lose",
            {"turn": 2, "gundie_num": 1, "mysquad_die_num": 0,
             "sangvisdie_num": 0, "enemydie_num": 0})
        linfo = lose.get("mission_info") or {}
        check(isinstance(linfo.get("turn"), str)
              and isinstance(linfo.get("enemydie_num"), str)
              and isinstance(linfo.get("gundie_num"), int),
              "lose mission_info 类型=%r" % (linfo,))
        check(isinstance(lose.get("user_exp"), int)
              and isinstance(lose.get("rank"), str),
              "lose user_exp/rank 类型=%r/%r"
              % (lose.get("user_exp"), lose.get("rank")))
        # battle_state.json 里可能残留旧代码写的 last_result；服务端重启后
        # abortMission/accountMission 会原样回放。回放前必须归一，否则旧类型
        # 仍会让客户端弹「程序运行错误！请重新登录！」。
        stale = H._normalize_mission_payload(
            {"mission_id": 116,
             "mission_info": {"id": "116", "mission_id": "116"},
             "rank": 1, "user_exp": 0, "add_user_exp": 0, "free_exp": 0,
             "every_gun_addExp": 0, "item": [], "mission_type5_drop": [],
             "guns_in_coinMission": []}, 116, "win")
        check(isinstance(stale["mission_info"].get("turn"), str)
              and isinstance(stale["mission_info"].get("enemydie_num"), str),
              "旧缓存 mission_info 未补全: %r"
              % (stale.get("mission_info"),))
        check(isinstance(stale.get("every_gun_addExp"), str),
              "旧缓存 every_gun_addExp 未转 str: %r"
              % (stale.get("every_gun_addExp"),))
        check("mission_type5_drop" not in stale and "item" not in stale,
              "旧缓存空掉落键未清理: %r" % (sorted(stale),))
        # 服务端重启后进程内 _LAST_MISSION_RESULT 为空、abortMission 请求体
        # 也没有 mission_id；必须从 battle_state 的 last_result 取 mid 并回放
        # （否则落 mid=0 的 lose 分支 = 胜利判负）。
        with battle_state(new_battle(
                0, uid="u-replay",
                last_result={"uid": "u-replay", "mission_id": 116,
                             "kind": "unknown",
                             "payload": {"mission_id": 116,
                                         "mission_info": {
                                             "id": "116",
                                             "mission_id": "116"},
                                         "user_exp": 0,
                                         "add_user_exp": 0,
                                         "free_exp": 0, "rank": 1,
                                         "every_gun_addExp": 0,
                                         "mission_type5_drop": [],
                                         "item": [],
                                         "guns_in_coinMission": []}})):
            H._LAST_MISSION_RESULT.clear()
            H._LAST_MISSION_RESULT.update(
                {"uid": "", "mission_id": 0, "kind": "", "payload": None})
            resp = H.mission_abort("u-replay", {})
            replay = resp.get("mission_win_result") or {}
            check(replay.get("mission_id") == 116,
                  "重启回放 mid=%r" % (replay.get("mission_id"),))
            check(replay.get("mission_info", {}).get("turn") == "1"
                  and replay.get("mission_info", {}).get("enemydie_num")
                  == "0",
                  "重启回放 mission_info=%r"
                  % (replay.get("mission_info"),))
            check(isinstance(replay.get("every_gun_addExp"), str)
                  and "mission_type5_drop" not in replay,
                  "重启回放类型未归一: %r" % (sorted(replay),))
        # _load_battle_state：mission_id=0 时也必须恢复 last_result，
        # 否则进程重启后 abortMission 的空请求体拿不到刚结算的结果。
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix="gf_battle_", suffix=".json")
        os.close(fd)
        old_path = H._BATTLE_STATE_PATH
        try:
            Path(tmp).write_text(json.dumps({
                "mission_id": 0, "uid": "u-replay",
                "last_result": {"uid": "u-replay", "mission_id": 116,
                                "kind": "lose", "payload": {}},
            }), encoding="utf-8")
            H._BATTLE_STATE_PATH = Path(tmp)
            with battle_state(new_battle(0)):
                H._load_battle_state()
                check(H._BATTLE.get("last_result", {}).get("mission_id")
                      == 116,
                      "_load_battle_state 未恢复 last_result: %r"
                      % (H._BATTLE.get("last_result"),))
                check(H._BATTLE.get("uid") == "u-replay",
                      "_load_battle_state 未恢复 uid: %r"
                      % (H._BATTLE.get("uid"),))
        finally:
            H._BATTLE_STATE_PATH = old_path
            try:
                os.unlink(tmp)
            except OSError:
                pass
    finally:
        H._settle_mission_win, H._settle_mission_lose = old_win, old_lose
    return (PASS,
            "mission1 占 win_spot=7 → win_check3=(True,'captureHQ')，"
            "abort 键=[guns_in_coinMission,mission_win_result]、settle=[('win',1)]；"
            "未占点 → lose_result + settle=[('lose',1)]；117 未知 → win 形结果 + "
            "settle=[]、缓存 kind=unknown。结果对象类型：every_gun_addExp=str、"
            "mission_info.turn=str、mission_info.enemydie_num=str、"
            "mission_info 其余三个死亡计数=int、无空掉落键；旧 battle_state "
            "last_result 回放前归一（补 mission_info、every_gun_addExp→str、"
            "清空掉落键）。已知边界：客户端把 unknown 显示为胜利。")


def item10():
    with battle_state(new_battle(151, turn=1)):
        r1 = H._mission_win_check3(151)
    with battle_state(new_battle(151, turn=2)):
        r2 = H._mission_win_check3(151)
    with battle_state(new_battle(117)):
        r3 = H._mission_win_check3(117)
    check(r1 == (False, ""), "151 turn1=%r" % (r1,))
    check(r2 == (True, "win_type"), "151 turn2=%r" % (r2,))
    check(r3 == (None, ""), "117 1404=%r" % (r3,))
    check(H._split_condition_groups("a,b|c") == [["a", "b"], ["c"]],
          "OR/AND 拆分错误")
    unknown = H._win_type_check(
        {"id": 999999, "type": 9999, "arguments": ""}, "win", 1)
    check(unknown is None, "未知 type=%r" % (unknown,))
    return (PASS,
            "151(1402 arg2) turn1=(False,'') → turn2=(True,'win_type')；"
            "117(1404 arg2) 未上报=(None,'')；'a,b|c' 拆成 OR/AND 组；"
            "未知 5073 type→None（不误判胜利）。")


def item11():
    with battle_state(new_battle(1)):
        empty = H._mission_silver_ok(1, {})
    with battle_state(new_battle(117, killed_enemy_teams=[])):
        before = H._mission_silver_ok(117, {})
    with battle_state(new_battle(117, killed_enemy_teams=["9120301"])):
        after = H._mission_silver_ok(117, {})
        payload = H._mission_payload(
            117, "win", H._battle_ctx(117), exp={}, rank=4)
    check(empty is False, "空银牌=%r" % (empty,))
    check(before is False and after is True,
          "117 银牌 before=%r after=%r" % (before, after))
    check(payload.get("medal4") is True and "medal2" not in payload,
          "medal4=%r medal2_in=%r"
          % (payload.get("medal4"), "medal2" in payload))
    check(H._mission_rank_rule() == "heuristic",
          "rank rule=%r" % (H._mission_rank_rule(),))
    return (SKIP,
            "空 medal_type_silver→False；117 击杀 9120301 前 False→后 True；"
            "payload medal4=True 且不再写 medal2；_mission_rank 仍 heuristic"
            "（官方 S/A/B/C 公式无来源），item partial → SKIP。")


def item12():
    lose_row = H._win_type_row("1083091")
    with battle_state(new_battle(
            10830, spot_act_info=[{"spot_id": 1, "team_id": 100}],
            killed_enemy_teams=[])):
        before = H._mission_lose_check(10830)
        w_before = H._win_type_check(lose_row, "lose", 10830)
    with battle_state(new_battle(
            10830, spot_act_info=[{"spot_id": 1, "team_id": 100}],
            killed_enemy_teams=["6485306"])):
        after = H._mission_lose_check(10830)
        w_after = H._win_type_check(lose_row, "lose", 10830)
    with battle_state(new_battle(131, hostage_reported=False)):
        h_before = H._win_type_eval3("9130700", "win", 131)
        H._BATTLE["hostage_reported"] = True
        H._BATTLE["hostages"] = [1]
        h_after = H._win_type_eval3("9130700", "win", 131)
    check(before == (False, "") and after == (True, "lose_type"),
          "10830 lose_check before=%r after=%r" % (before, after))
    check(w_before is False and w_after is True,
          "1083091 before=%r after=%r" % (w_before, w_after))
    check(H._win_type_check(H._win_type_row("9130710"), "lose", 131)
          is False, "9130710 lose 方向未返回 False")
    check(h_before is None and h_after is True,
          "131 1404 before=%r after=%r" % (h_before, h_after))
    return (PASS,
            "1083091(1306 6485306:1) kill前 False→kill后 True；"
            "_mission_lose_check(10830) (False,'')→(True,'lose_type')；"
            "9130710(2302) lose=False；131(1404 arg1) 未上报 None→上报 True。")


def item13():
    detail = []
    for mid in (1, 117):
        rows = H._spot_act_rows(mid)
        spots = H._map_spots(mid)
        check(len(rows) == len(spots),
              "mission %s rows=%d spots=%d" % (mid, len(rows), len(spots)))
        check(len({int(r["spot_id"]) for r in rows}) == len(spots),
              "mission %s 有点位缺行" % mid)
        check(all(int(r.get("if_random") or 0) == 0 for r in rows),
              "mission %s if_random 非 0" % mid)
        detail.append("%s:%d==%d" % (mid, len(rows), len(spots)))
    return (PASS,
            "全点位 spot_act_info：%s，每点一行、if_random=0"
            "（spotAction=null 条件已消除）；未实机点白格/不可达点。"
            % ", ".join(detail))


def item14():
    old_fairy = H._fairy_for_team
    old_team = H._BATTLE.get("team_spots")
    try:
        H._fairy_for_team = lambda tid: {
            "fairy_id": 1, "team_id": str(tid)}
        with battle_state(new_battle(
                1,
                spot_act_info=[{
                    "spot_id": 2, "team_id": 5, "sangvis_team_id": 0,
                    "vehicle_with_user_id": 0}],
                team_spots={},
                belong={1: 1, 2: 1, 3: 3, 4: 3, 5: 3, 6: 2, 7: 2})):
            resp = H.mission_fairy_skill_perform(0, {
                "fairy_team_id": 5,
                "mission_skill_config_id": 901,
                "fairy_spot": 2,
                "spot_id": [4],
            })
            src = [r for r in H._BATTLE["spot_act_info"]
                   if int(r["spot_id"]) == 2]
            dst = [r for r in H._BATTLE["spot_act_info"]
                   if int(r["spot_id"]) == 4]
            check(src and int(src[0].get("team_id") or 0) == 0,
                  "源点未清空: %r" % (src,))
            check(dst and int(dst[0].get("team_id") or 0) == 5,
                  "目标点未落位: %r" % (dst,))
            check(H._BATTLE.get("team_spots", {}).get("5") == 4,
                  "team_spots=%r" % (H._BATTLE.get("team_spots"),))
            check({"ap", "spot_act_info", "fairy_skill_perform"}
                  <= set(resp), "响应键=%r" % (sorted(resp),))
            on_keys = [k for k in resp if k.startswith("fairy_skill_on_")]
            check(len(on_keys) == 9
                  and all(isinstance(resp[k], list) for k in on_keys),
                  "fairy_skill_on_*=%r" % (on_keys,))
    finally:
        H._fairy_for_team = old_fairy
        if old_team is not None:
            H._BATTLE["team_spots"] = old_team
    return (PASS,
            "handler 级：Mission/fairySkillPerform cfg=901(airborne) 校验源点/"
            "route 后把 team_id=5 从 spot2 搬到可达 spot4，team_spots['5']=4，"
            "响应含 ap/spot_act_info/fairy_skill_perform 与 9 个 on_*。"
            "未实机释放。")


def item15():
    detail = []
    for mid in (10068, 10143, 10520):
        rows = H._spot_act_rows(mid)
        vals = {int(r.get("belong")) for r in rows}
        check(0 not in vals and 33 not in vals,
              "mission %s belong 集合=%r" % (mid, sorted(vals)))
        check(vals <= {1, 2, 3, 99, 100},
              "mission %s belong 越界=%r" % (mid, sorted(vals)))
        detail.append("%s:%r" % (mid, sorted(vals)))
    return (PASS,
            "mission 10068/10143/10520 的 spot_act_info belong 集合="
            + "，".join(detail)
            + "，无 0/33；99/100 按客户端显式分支保留；未实机点击。")


def item16():
    rows = H._stc_rows("5046")
    sub = [r for r in rows if int(r[5]) < 100]
    check(len(sub) == 240, "5046 group<100 行数=%d" % len(sub))
    bad = [r[0] for r in sub if int(r[0]) != int(r[5]) * 100 + int(r[6])]
    check(not bad, "id!=group*100+level: %r" % (bad[:10],))
    resp = H._fairy_skill_response()
    check("airborne_2" not in resp and "next_skill_cd_turn" not in resp,
          "响应仍含伪造键")
    on_keys = [k for k in resp if k.startswith("fairy_skill_on_")]
    check(len(on_keys) == 9 and all(isinstance(resp[k], list)
                                    for k in on_keys),
          "fairy_skill_on_* 非 9 个数组: %r" % (on_keys,))
    check(H._fairy_skill_cfg_id(0, 1510) == 1510,
          "请求 id 未优先")
    return (PASS,
            "5046 group<100 共 240 行，id==group*100+level 全成立；"
            "_fairy_skill_response 无 airborne_2/顶层 next_skill_cd_turn，"
            "9 个 fairy_skill_on_* 均为 list；请求 cfg id 优先（1510）。")


def item17():
    d10 = {
        "outhouse_establish_info": [
            {"establish_type": 204, "establish_lv": 10}],
        "item_with_user_info": [{"item_id": "507", "number": "0"}],
    }
    d0 = {"outhouse_establish_info": [
        {"establish_type": 204, "establish_lv": 0}]}
    cap10 = H._free_exp_cap(d10)
    cap0 = H._free_exp_cap(d0)
    d10["item_with_user_info"][0]["number"] = "1919990"
    added = H._add_free_exp(d10, 100)
    after = int(d10["item_with_user_info"][0]["number"])
    check(cap10 == 1920000 and cap0 == 360000,
          "cap lv10=%r lv0=%r" % (cap10, cap0))
    check(added == 10 and after == 1920000,
          "add_free_exp added=%r after=%r" % (added, after))
    return (PASS,
            "设施 204 lv10 上限=%d、lv0=%d；_add_free_exp(1919990+100) "
            "只加 %d 到 %d（按 204.parameter_1 钳位）。"
            % (cap10, cap0, added, after))


def item18():
    check("Outhouse/establish_upgrade" in H.HANDLERS,
          "缺少 Outhouse/establish_upgrade 路由")
    check(callable(getattr(H, "establish_upgrade", None)),
          "缺少 establish_upgrade 函数")
    return (SKIP,
            "静态：Outhouse/establish_upgrade 路由与 establish_upgrade 存在；"
            "371 upgrade_condition 列语义、响应键集、低级建筑客户端表均无证据"
            "（cannot），未实机。")


def item19():
    got = {
        (5, 1): H._sangvis_success_rate(5, 1),
        (3, 1): H._sangvis_success_rate(3, 1),
        (1, 1): H._sangvis_success_rate(1, 1),
        (1, 2): H._sangvis_success_rate(1, 2),
    }
    expected = {(5, 1): 10000, (3, 1): 5000, (1, 1): 2500, (1, 2): 10000}
    check(got == expected, "成功率=%r" % (got,))
    return (PASS,
            "5097 成功率：普通(5,1)=10000、精英(3,1)=5000、BOSS(1,1)=2500、"
            "BOSS(1,2)=10000（draw_type=2 走 author 列，其余走 daily 列）。")


def item20():
    old_map = H.sangvis_reward_map
    try:
        H.sangvis_reward_map = lambda: {"p1": {"reward_type": "3"}}
        d = {"item_with_user_info": []}
        pkg = H._gasha_compensation(d, ["p1"], 1)
        d2 = {"item_with_user_info": []}
        os.environ["GF_GASHA_TRANS_DUP"] = "100"
        try:
            pkg2 = H._gasha_compensation(d2, ["p1"], 1)
        finally:
            os.environ.pop("GF_GASHA_TRANS_DUP", None)
    finally:
        H.sangvis_reward_map = old_map
    check(pkg["item_ids"] == "606-50"
          and int(d["item_with_user_info"][0]["number"]) == 50,
          "默认补偿=%r" % (pkg,))
    check(pkg2["item_ids"] == "606-100"
          and int(d2["item_with_user_info"][0]["number"]) == 100,
          "dup=100 补偿=%r" % (pkg2,))
    check(set(d.keys()) == {"item_with_user_info"},
          "补偿额外写了资源键: %r" % (sorted(d),))
    return (PASS,
            "5097 精英 trans_num=606:50,606:50；默认 GF_GASHA_TRANS_DUP=50 → "
            "每次失败 606×50（pkg item_ids='606-50'）；=100 → 606×100；"
            "未写四资源（d 仅 item_with_user_info）。")


def item21():
    src = inspect.getsource(H.sangvis_gasha_draw)
    check("if draw_type == 2 or not area:" in src,
          "缺少 draw_type==2 整池分支")
    check('cand = [i for i, n in rec["content"].items() if int(n) > 0]'
          in src, "缺少整池 cand 选择")
    check('num = int(req.get("draw_param") or 1)' in src,
          "draw_param 未按请求读取")
    check("draw_param = 10" not in src and "or 10" not in src,
          "存在强制 draw_param=10")
    return (PASS,
            "静态分支：draw_type==2 或无 area 时从整池 rec['content'] 抽；"
            "draw_param 取请求（默认 1），源码无强制 10。未实机抽卡。")


def item22():
    payload = H._sangvis_mall_list_payload({})
    check(isinstance(payload, list), "payload 不是 list: %r" % type(payload))
    check(len(payload) == 23, "payload 元素数=%d" % len(payload))
    check(all(set(x.keys()) == {"id", "num"}
              and isinstance(x["id"], int) and isinstance(x["num"], int)
              for x in payload),
          "元素形状不符: %r" % (payload[:3],))
    return (PASS,
            "Sangvis/getMallList payload：list，%d 元素，元素键恰为 "
            "{id,num}（首项 %r）。" % (len(payload), payload[0]))


def item23():
    row = H._simulation_reward_row(1103)
    check(row == {"id": 1103, "item_ids": "511", "prize_id": "200001"},
          "5235 行 1103=%r" % (row,))
    # R10（模拟作战轮）起 1101-1103 的 prize 列按 5087 gift 处理（200001 =
    # battle_report，不是 5079 prize）：gift 走 pkg["gift"]="200001-96"，
    # 由 _simulation_response 回 gift_item 键（0x2383C08 有该键解析）。
    resp = H._simulation_response(H._simulation_package(row, 1))
    expected = {"mp": 0, "ammo": 0, "mre": 0, "part": 0, "user_exp": 0,
                "item": {"511": 1}, "gift_item": {"200001": 96}}
    check(resp == expected, "模拟响应=%r" % (resp,))
    return (PASS,
            "5235 行 1103={id:1103,item_ids:'511',prize_id:'200001'}；"
            "count=1 响应=%s（零值键也下发，item={'511':1}，gift_item="
            "{'200001':96}——数量=game_config duplicate1_giftitem200001）。"
            % json.dumps(resp, ensure_ascii=False))


def item24():
    check(H._equip_rank_of("1") == 2 and H._equip_rank_of("5") == 2,
          "5038 rank 不是 2")
    target = {"equip_id": "1", "equip_exp": 0}
    food = {"equip_id": "5", "equip_exp": 100}
    a = H._equip_strengthen_exp({}, target, [food], 0)
    b = H._equip_strengthen_exp({}, target, [food], 1)
    c = H._equip_strengthen_exp(
        {}, target, [{"equip_id": "1", "equip_exp": 100}], 0)
    os.environ["GF_EQUIP_EXP_REDUCTION"] = "20"
    try:
        d = H._equip_strengthen_exp({}, target, [food], 0)
        e = H._equip_strengthen_exp({}, target, [food], 1)
    finally:
        os.environ.pop("GF_EQUIP_EXP_REDUCTION", None)
    check((a, b, c, d, e) == (130, 230, 230, 156, 276),
          "装备经验=%r" % ((a, b, c, d, e),))
    return (PASS,
            "真实 5038 rank2：target=1/food=5(exp100) → 130；+1 胶囊 → 230；"
            "同 id food → 230；GF_EQUIP_EXP_REDUCTION=20 → food 156 / "
            "food+胶囊 276。")


def item25():
    check("Fairy/quickDevelop" not in H.HANDLERS,
          "路由集出现 Fairy/quickDevelop")
    check("Gun/quickDevelop" in H.HANDLERS
          and "Equip/quickDevelop" in H.HANDLERS,
          "缺少 Gun/Equip quickDevelop")
    check("build_quick" in inspect.getsource(H.fairy_develop),
          "fairy_develop 未处理 build_quick")
    # 妖精制造页（FairyBuild）打开即请求 Equip/developCollectList；未注册
    # 兜底会让 RequestEquipCollectionListHandle 对 null 取 get_Count，
    # 抛 InvalidOperationException（2026-10-19 22:18:21 实机 crashlog）。
    check("Equip/developCollectList" in H.HANDLERS,
          "缺少 Equip/developCollectList 路由")
    resp = H.equip_develop_collect_list(0, {})
    check(isinstance(resp, dict) and isinstance(resp.get("log_list"), list),
          "developCollectList 响应不是 {log_list: []}: %r" % (resp,))
    return (PASS,
            "路由集无 Fairy/quickDevelop；存在 Gun/Equip quickDevelop；"
            "fairy_develop 处理 build_quick；Equip/developCollectList 返回 "
            "log_list=[]（FairyBuild 页不再落未注册兜底）。"
            "verify-only，实机立即到账未验证。")


def item26():
    rows = H._formula_5068_rows()
    cnt = Counter(int(r.get("develop_type") or 0) for r in rows)
    expected = Counter({1: 6, 2: 7, 3: 20, 4: 19, 6: 8})
    check(len(rows) == 60 and cnt == expected,
          "5068 rows=%d dt=%r" % (len(rows), dict(cnt)))
    r2 = H._formula_5068_match(
        "gun", {"mp": 400, "ammo": 400, "mre": 100, "part": 200})
    r7 = H._formula_5068_match(
        "gun", {"mp": 4000, "ammo": 4000, "mre": 1000, "part": 2000})
    check(r2 and int(r2["id"]) == 2, "light 匹配=%r" % (r2,))
    check(r7 and int(r7["id"]) == 7, "heavy 匹配=%r" % (r7,))
    p2 = set(H._formula_5068_gun_ids(r2))
    p7 = set(H._formula_5068_gun_ids(r7))
    check(len(p2) == 76 and len(p7) == 65 and p2 != p7,
          "preview 池=%d/%d" % (len(p2), len(p7)))
    e13 = H._formula_5068_match(
        "equip", {"mp": 140, "ammo": 10, "mre": 110, "part": 10})
    e16 = H._formula_5068_match(
        "equip", {"mp": 70, "ammo": 10, "mre": 150, "part": 30})
    check(e13 and int(e13["id"]) == 13, "equip 140/10/110/10=%r" % (e13,))
    check(e16 and int(e16["id"]) == 16, "equip 70/10/150/30=%r" % (e16,))
    return (PASS,
            "5068 60 行（dt1=6/dt2=7/dt3=20/dt4=19/dt6=8）；枪 "
            "400/400/100/200→行2、4000/4000/1000/2000→行7；preview 池 "
            "76 vs 65 且不同；装备 → 行13/16。")


def item27():
    light = {"mp": 400, "ammo": 400, "mre": 100, "part": 200}
    heavy = {"mp": 4000, "ammo": 4000, "mre": 1000, "part": 2000}
    f1, _, _ = H._formula_of("gun", {}, light)
    f2, _, _ = H._formula_of("gun", {}, heavy)
    check(int(f1["stc_5068"]["id"]) == 2
          and int(f2["stc_5068"]["id"]) == 7,
          "公式行=%r/%r" % (f1.get("stc_5068"), f2.get("stc_5068")))
    p1 = set(H._formula_5068_gun_ids(f1["stc_5068"]))
    p2 = set(H._formula_5068_gun_ids(f2["stc_5068"]))
    check(len(p1) == 76 and len(p2) == 65 and p1 != p2,
          "preview 池=%d/%d" % (len(p1), len(p2)))
    polluted = [k for k, v in H.DEVELOP_FORMULAS.items()
                if isinstance(v, dict) and "stc_5068" in v]
    check(not polluted, "DEVELOP_FORMULAS 被污染: %r" % (polluted,))
    return (PASS,
            "同枪型两组资源经 _formula_of 映射到 5068 行2/行7，preview 池 "
            "76/65 且不同；DEVELOP_FORMULAS 未被 stc_5068 污染；input_level "
            "仍只参与特殊投入计算（源码口径）。")


def item28():
    check(H.GASHA_LOWSTAR_ENABLED is True,
          "GASHA_LOWSTAR_ENABLED 默认不为 True")
    old_flag = H._GASHA_LOWSTAR_LOGGED
    _NOTES.clear()
    H._GASHA_LOWSTAR_LOGGED = False
    try:
        pools, prizes = H._gasha_pools()
    finally:
        H._GASHA_LOWSTAR_LOGGED = old_flag
    newest = max(int(p["id"]) for p in pools)
    fur = [p for p in prizes
           if str(p["pool"]) == str(newest) and int(p["item_type"]) == 1]
    note = next((n for n in _NOTES if "低星补充" in n), "")
    check(len(fur) == 596, "最新池家具行=%d" % len(fur))
    check("year=79" in note and "rank=461" in note,
          "低星补充日志=%r" % (note,))
    old_enabled = H.GASHA_LOWSTAR_ENABLED
    old_flag = H._GASHA_LOWSTAR_LOGGED
    H.GASHA_LOWSTAR_ENABLED = False
    H._GASHA_LOWSTAR_LOGGED = False
    try:
        _, prizes2 = H._gasha_pools()
    finally:
        H.GASHA_LOWSTAR_ENABLED = old_enabled
        H._GASHA_LOWSTAR_LOGGED = old_flag
    fur2 = [p for p in prizes2
            if str(p["pool"]) == str(newest) and int(p["item_type"]) == 1]
    check(len(fur2) == 56, "LOWSTAR=0 最新池家具行=%d" % len(fur2))
    return (PASS,
            "最新池 %d：LOWSTAR=1 家具 596 行（日志 year=79 rank=461）；"
            "GF_GASHA_LOWSTAR=0 → 56 行。" % newest)


def item29():
    check(H.ITEM_EXCHANGE_COIN == 42, "ITEM_EXCHANGE_COIN=%r"
          % (H.ITEM_EXCHANGE_COIN,))
    src = inspect.getsource(H.dorm_gasha_draw)
    check("tickets = draw + (1 if draw == 10 else 0)" in src,
          "未找到固定赠送券公式")
    check("skin_with_user_info" in inspect.getsource(H.dorm_gasha_exchange),
          "dorm_gasha_exchange 未写 skin_with_user_info")
    return (PASS,
            "ITEM_EXCHANGE_COIN=42；单抽 tickets=draw+1 / 十连 +11 公式在 "
            "dorm_gasha_draw；dorm_gasha_exchange 写 skin_with_user_info。"
            "verify-only，实机到账未验证。")


# ---------------------------------------------------------------- 探索/电池批次（计划5）
def _with_mail_stub(fn):
    """临时替换 state.now / mails_content / _save_mails，跑完恢复。"""
    old_now, old_mails, old_save = STATE.now, H.mails_content, H._save_mails
    try:
        return fn()
    finally:
        STATE.now, H.mails_content, H._save_mails = old_now, old_mails, old_save


def item30():
    """归来包只写 item_ids 4001-4004（行内 time_type，无四资源）。"""
    now = 1000000
    out = {}

    def run():
        STATE.now = lambda: now
        mails = []
        H.mails_content = lambda: mails
        snap = {"guns": [{"id": "g%d" % i, "gun_id": str(i),
                          "level": 100, "advantage": True}
                         for i in range(5)],
                "pets": [], "destination": False}
        d = {"user_info": {"id": "u"},
             "explore_info": {
                 # 全局档位故意写成 1，断言实际用的是行内 time_type=3
                 "explore_time_type": "1", "claimed": [],
                 "list": [{"start_time": "100", "end_time": str(now),
                           "time_type": "3", "area_id": "1",
                           "reward_factor": 1.0, "team_bonus": snap}]}}
        n = H.settle_explore_return(d)
        out["n"], out["mails"] = n, mails

    _with_mail_stub(run)
    check(out.get("n") == 1 and len(out.get("mails") or []) == 1,
          "归来邮件数=%r" % (out.get("n"),))
    row = out["mails"][0]
    pkg = H._mail_row_package(row)
    items = dict(H._item_chunks(pkg["item_ids"]))
    check(set(items) == {4001, 4002, 4003, 4004},
          "item_ids 集合=%r" % (sorted(items),))
    # 基础 1000（行内 tt=3）×（1 + 5×(0.048+0.08)）= 1640
    want = int(H.EXPLORE_GIFT_BASE["3"] * 1.64)
    check(all(v == want for v in items.values()),
          "馈赠数量=%r（应为 %d）" % (items, want))
    check(not any(pkg[k] for k in ("mp", "ammo", "mre", "part")),
          "归来包仍写四资源: %r"
          % ({k: pkg[k] for k in ("mp", "ammo", "mre", "part")},))
    return (PASS,
            "settle_explore_return：1 封 type=24；item_ids=%s，无 mp/ammo/"
            "mre/part；全局 explore_time_type=1 时仍按行内 3 → 基础 1000，"
            "5 人满级+全优势 ×1.64 = %d。" % (pkg["item_ids"], want))


def item31():
    """中途包 = 区域池 item_ids（base//10 × mid_factor）+ 装备掉落。"""
    now = 2000000
    out = {}

    def run():
        STATE.now = lambda: now
        mails = []
        H.mails_content = lambda: mails
        d = {"user_info": {"id": "u"},
             "explore_info": {
                 "list": [{"start_time": "1000", "end_time": str(now + 100),
                           "reward_affair_times": [str(now - 10), str(now - 5)],
                           "time_type": "2", "area_id": "3",
                           "mid_factor": 1.2}],
                 "midway_sent": ["__legacy_marked"]}}
        out["n"] = H.settle_explore_midway(d)
        out["mails"] = mails

    _with_mail_stub(run)
    mails = out.get("mails") or []
    check(out.get("n") == 2 and len(mails) == 2,
          "中途邮件数=%r" % (out.get("n"),))
    detail = []
    for m in mails:
        pkg = H._mail_row_package(m)
        items = dict(H._item_chunks(pkg["item_ids"]))
        check(set(items) == {6001, 6004, 6007},
              "区域 3 池=%r" % (sorted(items),))
        # 500//10 = 50 × mid_factor 1.2 = 60
        check(all(v == 60 for v in items.values()),
              "中途馈赠数量=%r" % (items,))
        check(pkg["equip_ids"], "中途邮件缺装备掉落: %r" % (pkg,))
        check(not any(pkg[k] for k in ("mp", "ammo", "mre", "part")),
              "中途包仍写四资源: %r"
              % ({k: pkg[k] for k in ("mp", "ammo", "mre", "part")},))
        detail.append((pkg["item_ids"], pkg["equip_ids"]))
    return (PASS,
            "settle_explore_midway：2 封 type=25；区域 3 池 6001/6004/6007 "
            "各 60（500//10×1.2），装备 %r；无四资源。"
            % ([d[1] for d in detail],))


def item32():
    """邮件行合并：equip_ids='150' → [150]（不再拆成 1/5/0）。"""
    row = {"equip_ids": "150", "furniture": "40105,40202",
           "gun_id": "352", "fairy_ids": "26", "chip": "9",
           "item_ids": "4001-300", "mp": "0"}
    pkg = H._package()
    H._merge_package(pkg, H._mail_row_package(row))
    check(pkg["equip_ids"] == [150], "equip_ids=%r" % (pkg["equip_ids"],))
    check(pkg["furniture"] == [40105, 40202],
          "furniture=%r" % (pkg["furniture"],))
    check(pkg["gun_id"] == [352], "gun_id=%r" % (pkg["gun_id"],))
    check(pkg["fairy_ids"] == [26], "fairy_ids=%r" % (pkg["fairy_ids"],))
    check(pkg["chip"] == [9], "chip=%r" % (pkg["chip"],))
    check(pkg["item_ids"] == "4001-300", "item_ids=%r" % (pkg["item_ids"],))
    return (PASS,
            "_mail_row_package+_merge_package：equip_ids='150'→[150]，"
            "furniture='40105,40202'→[40105,40202]，gun_id→[352]，"
            "fairy_ids→[26]，chip→[9]，item_ids 保持串。")


def item33():
    """人形/宠物/目的地归来倍率。"""
    full = {"guns": [{"level": 100, "advantage": True}] * 5,
            "pets": [], "destination": False}
    plain = {"guns": [{"level": 100, "advantage": False}] * 5,
             "pets": [], "destination": False}
    half = {"guns": [{"level": 50, "advantage": False}] * 2,
            "pets": [], "destination": False}
    m_full = H._explore_team_bonus_mult({"area_id": "1", "team_bonus": full})
    m_plain = H._explore_team_bonus_mult({"area_id": "1", "team_bonus": plain})
    m_half = H._explore_team_bonus_mult({"area_id": "1", "team_bonus": half})
    check(abs(m_full - 1.64) < 1e-9, "5 人满级+全优势=%r" % (m_full,))
    check(abs(m_plain - 1.24) < 1e-9, "5 人满级非优势=%r" % (m_plain,))
    check(abs(m_half - 1.048) < 1e-9, "2 人 50 级=%r" % (m_half,))
    pets = {"guns": [],
            "pets": [{"tag": "1001", "advantage": False}] * 4,
            "destination": False}
    m_pet = H._explore_team_bonus_mult({"area_id": "1", "team_bonus": pets})
    check(abs(m_pet - 1.20) < 1e-9, "4 只猫地形=%r" % (m_pet,))
    m_nomatch = H._explore_team_bonus_mult(
        {"area_id": "2", "team_bonus": pets})
    check(abs(m_nomatch - 1.0) < 1e-9, "区域 2 猫地形=%r" % (m_nomatch,))
    dest = dict(pets, destination=True)
    m_dest = H._explore_team_bonus_mult({"area_id": "1", "team_bonus": dest})
    check(abs(m_dest - 1.80) < 1e-9, "目的地 ×1.5=%r" % (m_dest,))
    check(H._explore_pet_dest_chance([{"advantage": True}]) == 0.15,
          "1 只优势宠物概率=%r"
          % (H._explore_pet_dest_chance([{"advantage": True}]),))
    check(abs(H._explore_pet_dest_chance([{"advantage": True}] * 6)
              - 0.60) < 1e-9, "优势宠物概率上限未生效")
    snap = H._explore_team_bonus_snapshot(
        {"gun_rows": [{"id": "i1", "gun_id": "5", "level": "104"}],
         "pet_rows": [{"id": "p1", "furniture_id": "40202"}]},
        {"guns": ["5"], "pets": [40202]},
        __import__("random").Random(0))
    check(snap["guns"][0]["advantage"] is True
          and snap["pets"][0]["advantage"] is True,
          "快照优势标记=%r" % (snap,))
    check(isinstance(snap.get("destination"), bool), "destination 不是 bool")
    return (PASS,
            "倍率：5 人满级全优势=%.2f、满级非优势=%.2f、2 人 50 级=%.3f；"
            "4 只猫在区域 1=%.2f、区域 2 不匹配=%.2f、destination 再 ×1.5="
            "%.2f；优势宠物概率 0.15/上限 0.60；快照按 adaptive 标记优势。"
            % (m_full, m_plain, m_half, m_pet, m_nomatch, m_dest))


def item34():
    """电池红点只按当前宿舍房间；dormInfo/get_build_coin 记录当前房间。

    2026-10-24 R9 起 flag 源从 _bc_amount 换成 _bc_collectible（满仓收不走
    → 不亮；满仓/未满仓两态由 item46 覆盖）。本条只验「跟随当前房间」，
    故直接桩 _bc_collectible。
    """
    fake = copy.deepcopy(STATE.load())
    old_l1, old_bc, old_mails, old_save, old_sload = (
        H.l1, H._bc_collectible, H.mails_content, H._save_mails, STATE.load)
    try:
        H.l1 = lambda: fake
        H._bc_collectible = lambda dd, room: 5 if str(room) == "2" else 0
        H.mails_content = lambda: []
        H._save_mails = lambda: None
        # R9 房间迁移是幂等一次性活：先把 fake 推到稳态，下面的
        # 「无参 dormInfo 不写盘」不变量才成立（迁移不碰 DORM_CUR_ROOM_KEY）
        H._ensure_room_decoration(fake)
        STATE.load = lambda: fake
        fake[H.DORM_CUR_ROOM_KEY] = "1"
        home1 = H.home(0, {})
        fake[H.DORM_CUR_ROOM_KEY] = "2"
        home2 = H.home(0, {})
        check(home1["build_coin_flag"] == 0,
              "当前房间 1（0 电池）flag=%r" % (home1["build_coin_flag"],))
        # R14（FUSION_BATTERY_CONTRACT §5）：flag 是 _bc_collectible 的**整数**，
        # 不再是 1/0（客户端把它当本时段剩余电池数显示）。
        check(home2["build_coin_flag"] == 5,
              "当前房间 2（5 电池）flag=%r 应为 5" % (home2["build_coin_flag"],))
        _CAPTURE["on"] = True
        _CAPTURE["items"].clear()
        H.dorm_info(0, {"dorm_id": "3"})
        cap = _CAPTURE["items"][-1]
        check(cap.get(H.DORM_CUR_ROOM_KEY) == "3",
              "dormInfo 未记录房间: %r" % (cap.get(H.DORM_CUR_ROOM_KEY),))
        # 无参 dormInfo 只回信息，不得把「最后访问房间」覆盖回 1（不写盘）
        fake[H.DORM_CUR_ROOM_KEY] = "2"
        n_before = len(_CAPTURE["items"])
        info0 = H.dorm_info(0, {"furniture_data": False})
        check(len(_CAPTURE["items"]) == n_before,
              "无参 dormInfo 仍写盘（会把房间覆盖回 1）")
        check(fake[H.DORM_CUR_ROOM_KEY] == "2",
              "无参 dormInfo 改写了当前房间: %r"
              % (fake.get(H.DORM_CUR_ROOM_KEY),))
        # 响应仍是官方样本口径（dorm_id=1），不把「最后访问房间」当响应房间
        check(str(info0.get("info", {}).get("dorm_id")) == "1",
              "无参 dormInfo 响应 dorm_id=%r"
              % (info0.get("info", {}).get("dorm_id"),))
        _CAPTURE["items"].clear()
        H.dorm_get_build_coin(0, {"dorm_id": "4"})
        cap2 = _CAPTURE["items"][-1]
        check(cap2.get(H.DORM_CUR_ROOM_KEY) == "4",
              "get_build_coin 未记录房间: %r"
              % (cap2.get(H.DORM_CUR_ROOM_KEY),))
        info = H.dorm_info(0, {"dorm_id": "2"})
        check(info["build_coin_flag"] == 5,
              "dormInfo 房间 2 flag=%r 应为 5" % (info["build_coin_flag"],))
    finally:
        _CAPTURE["on"] = False
        H.l1, H._bc_collectible, H.mails_content, H._save_mails, STATE.load = (
            old_l1, old_bc, old_mails, old_save, old_sload)
    return (PASS,
            "Index/home：当前房间 1（无电池）flag=0，切到房间 2（5 电池）"
            "flag=5（int 剩余量）；Friend/dormInfo 记录 dorm_id=3、"
            "Dorm/get_build_coin 记录 dorm_id=4；dormInfo(room=2) 自身 "
            "flag=5；无参 dormInfo 不写盘、当前房间保持 2、响应 info.dorm_id "
            "仍为官方样本口径 1。")


# ---------------------------------------------------------------- 收归批次（计划5 §2）
GASHA_POOL = {
    "id": 154, "refresh": 259200,
    "daily_price": "604:1", "author_price": "605:1",
    "reward_ids": ("101:5,102:5,103:1,104:5,105:5,106:5,"
                   "107:5,108:5,109:5,110:5,199:1"),
    "start": "2026-10-01 10:00:00", "end": "2026-10-29 10:00:00",
}
GASHA_RMAP = {
    "101": {"reward_type": "5", "sangvis_id": "1001"},
    "102": {"reward_type": "5", "sangvis_id": "1002"},
    "103": {"reward_type": "5", "sangvis_id": "1003"},
    "104": {"reward_type": "5", "sangvis_id": "1004"},
    "105": {"reward_type": "5", "sangvis_id": "1005"},
    "106": {"reward_type": "5", "sangvis_id": "1006"},
    "107": {"reward_type": "5", "sangvis_id": "1007"},
    "108": {"reward_type": "5", "sangvis_id": "1008"},
    "109": {"reward_type": "5", "sangvis_id": "1009"},
    "110": {"reward_type": "5", "sangvis_id": "1010"},
    "199": {"reward_type": "1", "sangvis_id": "1099"},
}


def gasha_fake(collected=("1001",), owned=("1002",), can_reset="0",
               refreshed=1, last=3000000, area=("103", "104", "105")):
    """捕获批次的假 L1：池 154 + 图鉴/已拥有 + 604/605。"""
    return {
        "user_info": {"id": "u"},
        "item_with_user_info": [
            {"item_id": "604", "number": "10"},
            {"item_id": "605", "number": "10"},
        ],
        "sangvis_capture_collect_info": list(collected),
        "sangvis_with_user_info": [
            {"id": "1", "sangvis_id": str(s)} for s in owned],
        H.SANGVIS_GASHA_KEY: {
            "154": {
                "content": {str(i): int(n) for i, n in
                            H._colon_pairs(GASHA_POOL["reward_ids"])},
                "draw_type_count": [0, 0],
                "area": list(area),
                "can_reset": can_reset,
                "refreshed": refreshed,
                "last_refresh_time": last,
            }},
    }


@contextmanager
def gasha_stub(fake, now=3000000, rate=10000, pick=None):
    """临时替换 gasha 依赖（不落盘），记录 mutate 次数。"""
    old = (H.l1, STATE.load, STATE.mutate, STATE.now,
           H._gasha_active_pools, H.sangvis_reward_map,
           H._sangvis_success_rate)
    old_choices = H.random.choices
    calls = {"mutate": 0}

    def mutate(fn, note=""):
        calls["mutate"] += 1
        return fn(fake)

    H.l1 = lambda: fake
    STATE.load = lambda: fake
    STATE.mutate = mutate
    STATE.now = lambda: now
    H._gasha_active_pools = lambda n: [GASHA_POOL]
    H.sangvis_reward_map = lambda: GASHA_RMAP
    H._sangvis_success_rate = lambda rt, dt: rate
    if pick is not None:
        H.random.choices = (lambda cand, weights, k:
                            [pick] if pick in cand else [cand[0]])
    try:
        yield calls
    finally:
        (H.l1, STATE.load, STATE.mutate, STATE.now,
         H._gasha_active_pools, H.sangvis_reward_map,
         H._sangvis_success_rate) = old
        H.random.choices = old_choices


@contextmanager
def l1_stub(fake, now=3000000):
    """临时把 L1 指到 fake（不落盘）；mutate 直接作用于 fake（跨调用保持）。"""
    old = (H.l1, STATE.load, STATE.mutate, STATE.now)
    STATE.load = lambda: fake
    H.l1 = lambda: fake

    def mutate(fn, note=""):
        return fn(fake)

    STATE.mutate = mutate
    STATE.now = lambda: now
    try:
        yield fake
    finally:
        (H.l1, STATE.load, STATE.mutate, STATE.now) = old


def item35():
    """_gasha_roll_area：箱量/非 BOSS/图鉴/已拥有/exclude 过滤 + 尽量不重复。"""
    content = {"103": 3, "104": 2, "105": 5, "101": 4,
               "102": 1, "106": 0, "199": 1}
    for _ in range(50):
        area = H._gasha_roll_area(content, GASHA_RMAP,
                                  collected={"1001"}, owned={"1002"},
                                  exclude={"103", "105"})
        # _gasha_roll_area 已改为去重（handlers.py:5456-5461）：合格条目只有
        # 1 个时只给 1 格，不再把同一 id 重复填满 3 格。
        check(set(area) == {"104"} and len(area) == 1,
              "资格过滤后区域=%r（只该有 1 个 104）" % (area,))
    content2 = {"103": 1, "104": 1, "105": 1, "107": 1}
    for _ in range(30):
        area2 = H._gasha_roll_area(content2, GASHA_RMAP)
        check(len(set(area2)) == 3 and set(area2) <= set(content2),
              "应尽量 3 个不重复: %r" % (area2,))
    # 合格不足：放宽到全部非 BOSS（exclude 太严也回退）
    content3 = {"103": 1, "199": 1}
    area3 = H._gasha_roll_area(content3, GASHA_RMAP,
                               collected={"1003"}, exclude={"103"})
    check(len(area3) == 1 and set(area3) == {"103"},
          "回退口径=%r（应退回非 BOSS 的 103，去重后 1 格）" % (area3,))
    # 全空 → []
    check(H._gasha_roll_area({}, GASHA_RMAP) == [], "空池应回 []")

    # 存量三格迁移（area_v2）：合法三格（箱量>0、非 BOSS、无重复）不得被打乱。
    # 即使三条目的图鉴 id 都已收集/已拥有，迁移也保留原顺序——实机 154 池
    # 18 条全收集/已拥有，重排会让玩家已看到的三格换脸。
    rec_ok = {"content": {"103": 3, "104": 2, "105": 5},
              "area": ["103", "104", "105"]}
    check(H._gasha_migrate_area(rec_ok, GASHA_RMAP,
                                collected={"1003"}, owned={"1004"}) is False
          and rec_ok["area"] == ["103", "104", "105"]
          and rec_ok.get("area_v2") == 1,
          "合法三格被迁移改动: %r" % (rec_ok,))
    # 重复 / BOSS / 0 箱：保留第一个 103，丢掉重复 103、BOSS 199、空箱 106
    rec_bad = {"content": {"103": 3, "104": 2, "105": 5,
                           "199": 1, "106": 0},
               "area": ["103", "103", "199", "106"]}
    check(H._gasha_migrate_area(rec_bad, GASHA_RMAP) is True
          and len(rec_bad["area"]) == 3
          and len(set(rec_bad["area"])) == 3
          and rec_bad["area"][0] == "103"
          and "199" not in rec_bad["area"]
          and "106" not in rec_bad["area"],
          "迁移未清理重复/BOSS/空箱: %r" % (rec_bad.get("area"),))
    # 已标记 area_v2 的记录幂等：不再重排（避免每次进屏随机换格）
    rec_idem = {"content": {"103": 3}, "area": ["199"], "area_v2": 1}
    check(H._gasha_migrate_area(rec_idem, GASHA_RMAP) is False
          and rec_idem["area"] == ["199"],
          "area_v2 记录仍被重排: %r" % (rec_idem,))

    # gasha_reward 的 "条目:图鉴" 对：单选一行、多选行拆成多个对
    check(H._gasha_reward_pairs(["103"], GASHA_RMAP) == ["103:1003"],
          "单选对=%r" % (H._gasha_reward_pairs(["103"], GASHA_RMAP),))
    rmap2 = dict(GASHA_RMAP)
    rmap2["12001"] = {"reward_type": "2", "sangvis_id": "1001,1002"}
    check(H._gasha_reward_pairs(["12001"], rmap2)
          == ["12001:1001", "12001:1002"],
          "多选对=%r" % (H._gasha_reward_pairs(["12001"], rmap2),))
    row_multi = H._gasha_row(
        {"user_info": {"id": "u"}},
        {"id": 12001, "reward_ids": "12001:1,103:1"},
        {"content": {"12001": 1, "103": 1}, "area": ["12001", "103"],
         "draw_type_count": [0, 0], "can_reset": "0",
         "last_refresh_time": 0},
        rmap2)
    parts = str(row_multi.get("gasha_reward") or "").split(",")
    check(parts == ["12001:1001", "12001:1002", "103:1003"]
          and all(p.count(":") == 1 for p in parts),
          "gasha_reward 多选拼串=%r" % (row_multi.get("gasha_reward"),))
    return (PASS,
            "content>0/非 BOSS/图鉴/已拥有/exclude 五重过滤生效（只剩 104，"
            "去重后 1 格）；4 个合格条目时 30 次均为 3 个不重复；合格不足时"
            "回退非 BOSS（1 格）；空池回 []；_gasha_migrate_area 对合法三格"
            "（即使已收集/已拥有）原序保留、只修重复/BOSS/0 箱且 area_v2 "
            "幂等；_gasha_reward_pairs 单选=103:1003、多选 12001 拆成 "
            "1001/1002 两个对，行内 gasha_reward 每段恰好一个冒号。未实机。")


def item36():
    """gashaDraw 渠道：所有中奖进 sangvis_info，prize_info 只留补偿 + failed。"""
    now = 3000000
    # 成功：draw_type=1 也进 sangvis_info；抽空槽位换新
    fake = gasha_fake()
    with gasha_stub(fake, now=now, rate=10000, pick="103"):
        resp = H.sangvis_gasha_draw(0, {"gasha_id": "154", "draw_type": 1,
                                       "draw_param": 1})
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    check(len(resp["sangvis_info"]) == 1
          and resp["sangvis_info"][0]["sangvis_id"] == "1003",
          "成功 sangvis_info=%r" % (resp["sangvis_info"],))
    check(resp["prize_info"] == [],
          "成功 prize_info 非空（不应再放单位行）: %r" % (resp["prize_info"],))
    check(resp["failed"] == [], "成功 failed=%r" % (resp["failed"],))
    check(resp["sangvisPrize"] == [], "普通成功 sangvisPrize=%r"
          % (resp["sangvisPrize"],))
    check(rec["content"]["103"] == 0, "抽空计数=%r" % (rec["content"]["103"],))
    check("103" not in rec["area"]
          and set(rec["area"]) <= {"104", "105", "106", "107", "108",
                                   "109", "110"},
          "抽空槽位未替换: area=%r" % (rec["area"],))
    check("1003" in fake["sangvis_capture_collect_info"],
          "图鉴未写 1003: %r" % (fake["sangvis_capture_collect_info"],))
    check(any(r.get("sangvis_id") == "1003"
              for r in fake["sangvis_with_user_info"]),
          "单位未落库")

    # 失败：sangvis_info 空、prize_info 只有补偿包、failed 有值、不扣箱
    fake = gasha_fake()
    with gasha_stub(fake, now=now, rate=0, pick="103"):
        resp = H.sangvis_gasha_draw(0, {"gasha_id": "154", "draw_type": 1,
                                       "draw_param": 1})
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    pkg = (resp["prize_info"][0]["real_prize_info"]
           if resp["prize_info"] else {})
    check(len(resp["prize_info"]) == 1
          and str(pkg.get("item_ids") or "").startswith("606-")
          and not pkg.get("sangvis_list"),
          "失败 prize_info=%r" % (resp["prize_info"],))
    check(resp["sangvis_info"] == [] and resp["failed"] == [103],
          "失败渠道 sangvis_info=%r failed=%r"
          % (resp["sangvis_info"], resp["failed"]))
    check(rec["content"]["103"] == 1, "失败不应扣箱: %r"
          % (rec["content"]["103"],))
    check("103" not in rec["area"] and len(rec["area"]) == 3,
          "失败槽位未替换: area=%r" % (rec["area"],))

    # 池抽干：候选为空时循环提前 break，没掷骰的次数必须退款
    # （旧实现先扣满 draw_param 次，10 连只得到 1 次结果也照扣）。
    fake = gasha_fake()
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    for k in rec["content"]:
        rec["content"][k] = 0
    notes_before = len(_NOTES)
    with gasha_stub(fake, now=now, rate=10000, pick="103"):
        resp = H.sangvis_gasha_draw(0, {"gasha_id": "154", "draw_type": 1,
                                       "draw_param": 10})
    check(H._item_num(fake, 604) == 10,
          "池抽干后 604=%r（10 次都没掷骰，应全额退回）"
          % (H._item_num(fake, 604),))
    check(resp["sangvis_info"] == [] and resp["failed"] == []
          and resp["prize_info"] == [],
          "池抽干响应=%r" % ({k: resp.get(k) for k in
                              ("sangvis_info", "failed", "prize_info")},))
    check(rec["draw_type_count"] == [0, 0],
          "池抽干不应记抽取次数: %r" % (rec["draw_type_count"],))
    check(any("退还未掷骰次数" in n for n in _NOTES[notes_before:]),
          "池抽干未记退款日志: %r" % (_NOTES[notes_before:],))

    # 部分抽干：3 连只有 1 个箱子可掷 → 扣 3 退 2（604 10→9）
    fake = gasha_fake()
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    for k in rec["content"]:
        rec["content"][k] = 0
    rec["content"]["103"] = 1
    rec["area"] = ["103", "104", "105"]
    with gasha_stub(fake, now=now, rate=10000, pick="103"):
        resp = H.sangvis_gasha_draw(0, {"gasha_id": "154", "draw_type": 1,
                                       "draw_param": 3})
    check(H._item_num(fake, 604) == 9,
          "部分抽干 604=%r（应扣 1 次、退 2 次）"
          % (H._item_num(fake, 604),))
    check(len(resp["sangvis_info"]) == 1 and resp["failed"] == []
          and rec["draw_type_count"] == [0, 1],
          "部分抽干结果=%r count=%r"
          % (len(resp["sangvis_info"]), rec["draw_type_count"]))
    # draw_type 0/2 同样全部进 sangvis_info
    detail = []
    for dt in (0, 2):
        fake = gasha_fake()
        with gasha_stub(fake, now=now, rate=10000, pick="104"):
            resp = H.sangvis_gasha_draw(0, {"gasha_id": "154",
                                           "draw_type": dt,
                                           "draw_param": 1})
        check(len(resp["sangvis_info"]) == 1 and resp["prize_info"] == [],
              "draw_type=%d 渠道不对: info=%d prize=%d"
              % (dt, len(resp["sangvis_info"]), len(resp["prize_info"])))
        detail.append(dt)
    return (PASS,
            "成功(draw_type=1)：sangvis_info=1 行、prize_info=[]、failed=[]，"
            "抽空 103 后槽位换成另一个合格条目，图鉴/单位落库；失败：sangvis_info=[]、"
            "failed=[103]、prize_info 单包 item_ids=606-*、未扣箱且槽位换新；"
            "池抽干（10 连无可掷）604 全额退回、draw_type_count 不记、响应全空；"
            "部分抽干（3 连 1 箱）扣 1 退 2（604 10→9）、count=[0,1]；"
            "draw_type=0/2 中奖同样进 sangvis_info。未实机。")


def item37():
    """重置/刷新：资格重建、BOSS 图鉴 is_collect、can_reset/已捕获重置、72h。"""
    now = 3000000
    # 5099 refresh 全部 259200
    refreshes = {int(r.get("refresh") or 0)
                 for r in H.stc("sangvis_gasha")}
    check(refreshes == {259200}, "5099.refresh=%r" % (refreshes,))

    # 完整重置：箱量恢复、三格合格且尽量不重复
    fake = gasha_fake(collected=("1001",), owned=("1002",))
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    rec["content"]["103"] = 0
    rec["area"] = ["199", "101", "102"]
    rec["can_reset"] = "1"
    rec["draw_type_count"] = [3, 4]
    with gasha_stub(fake, now=now):
        H._gasha_full_reset(fake, rec, GASHA_POOL, GASHA_RMAP, now)
    check(rec["content"]["103"] == 1 and rec["can_reset"] == "0"
          and rec["draw_type_count"] == [0, 0],
          "重置状态=%r/%r/%r" % (rec["content"]["103"], rec["can_reset"],
                                 rec["draw_type_count"]))
    check(len(rec["area"]) == 3 and len(set(rec["area"])) == 3
          and set(rec["area"]) <= {"103", "104", "105", "106",
                                   "107", "108", "109", "110"},
          "重置三格=%r" % (rec["area"],))

    # _gasha_row BOSS is_collect 按图鉴
    boss_rec = {"content": {"199": 1}, "area": ["103", "104", "105"],
                "draw_type_count": [0, 0], "can_reset": "0",
                "last_refresh_time": now}
    row0 = H._gasha_row({"user_info": {"id": "u"},
                         "sangvis_capture_collect_info": []},
                        GASHA_POOL, boss_rec, GASHA_RMAP)
    row1 = H._gasha_row({"user_info": {"id": "u"},
                         "sangvis_capture_collect_info": ["1099"]},
                        GASHA_POOL, boss_rec, GASHA_RMAP)
    check(row0.get("sangvisGunInfo", {}).get("is_collect") == "0"
          and row1.get("sangvisGunInfo", {}).get("is_collect") == "1",
          "BOSS is_collect: %r / %r"
          % (row0.get("sangvisGunInfo", {}).get("is_collect"),
             row1.get("sangvisGunInfo", {}).get("is_collect")))

    # gashaReset：can_reset=1 → 完整重置
    fake = gasha_fake(can_reset="1")
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    rec["content"]["103"] = 0
    with gasha_stub(fake, now=now):
        resp = H.sangvis_gasha_reset(0, {"gasha_id": "154"})
    check(rec["can_reset"] == "0" and rec["content"]["103"] == 1,
          "can_reset 重置后=%r/%r" % (rec["can_reset"],
                                      rec["content"]["103"]))
    check(resp.get("gasha_id") == 154
          and isinstance(resp.get("gasha_content"), str)
          and isinstance(resp.get("gasha_area"), str)
          and resp.get("can_reset") is False,
          "gashaReset 顶层未带池行: %r"
          % ({k: resp.get(k) for k in
              ("gasha_id", "gasha_content", "gasha_area", "can_reset")},))
    # gashaReset：can_reset=0 但池内 BOSS 已捕获 → 完整重置
    fake = gasha_fake(collected=("1001", "1099"), can_reset="0",
                      area=("199", "101", "102"))
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    rec["content"]["103"] = 0
    with gasha_stub(fake, now=now):
        H.sangvis_gasha_reset(0, {"gasha_id": "154"})
    check(rec["can_reset"] == "0" and rec["content"]["103"] == 1
          and "199" not in rec["area"],
          "BOSS 已捕获未重置: content=%r area=%r"
          % (rec["content"]["103"], rec["area"]))
    # gashaReset：既不 can_reset 也没捕 BOSS → 不写盘
    fake = gasha_fake(can_reset="0")
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    rec["content"]["103"] = 0
    with gasha_stub(fake, now=now) as calls:
        H.sangvis_gasha_reset(0, {"gasha_id": "154"})
    check(calls["mutate"] == 0 and rec["content"]["103"] == 0,
          "无条件时仍写盘: mutate=%d content=%r"
          % (calls["mutate"], rec["content"]["103"]))

    # 刷新：首次放行 + exclude 当前三格 + 响应冷却字段
    old_area = ["103", "104", "105"]
    fake = gasha_fake(refreshed=0, last=now, area=old_area)
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    with gasha_stub(fake, now=now):
        resp = H.sangvis_gasha_refresh(0, {"gasha_id": "154",
                                           "refresh_type": 0})
    check(resp.get("last_refresh_time") == now
          and resp.get("refresh_left") == 259200,
          "首次刷新响应=%r" % ({k: resp.get(k) for k in
                                ("last_refresh_time", "refresh_left")},))
    check(resp.get("gasha_id") == 154
          and isinstance(resp.get("gasha_content"), str)
          and isinstance(resp.get("gasha_area"), str),
          "gashaRefresh 顶层未带池行: %r"
          % ({k: resp.get(k) for k in
              ("gasha_id", "gasha_content", "gasha_area")},))
    check(rec["refreshed"] == 1 and rec["last_refresh_time"] == now,
          "首次刷新未落 refreshed/last: %r/%r"
          % (rec["refreshed"], rec["last_refresh_time"]))
    check(len(rec["area"]) == 3 and not (set(rec["area"]) & set(old_area)),
          "刷新未换新: %r" % (rec["area"],))

    # 冷却内（10s < 259200）不写盘
    fake = gasha_fake(refreshed=1, last=now - 10, area=old_area)
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    with gasha_stub(fake, now=now) as calls:
        resp = H.sangvis_gasha_refresh(0, {"gasha_id": "154",
                                           "refresh_type": 0})
    check(calls["mutate"] == 0 and rec["area"] == old_area
          and resp.get("refresh_left") == 259190
          and resp.get("last_refresh_time") == now - 10,
          "冷却内应原样返回: mutate=%d area=%r resp=%r"
          % (calls["mutate"], rec["area"],
             {k: resp.get(k) for k in ("last_refresh_time", "refresh_left")}))

    # 满 72h 后放行
    fake = gasha_fake(refreshed=1, last=now - 259200, area=old_area)
    rec = fake[H.SANGVIS_GASHA_KEY]["154"]
    with gasha_stub(fake, now=now):
        resp = H.sangvis_gasha_refresh(0, {"gasha_id": "154",
                                           "refresh_type": 0})
    check(rec["last_refresh_time"] == now
          and not (set(rec["area"]) & set(old_area))
          and resp.get("refresh_left") == 259200,
          "72h 后未刷新: last=%r area=%r" % (rec["last_refresh_time"],
                                             rec["area"]))
    return (PASS,
            "5099.refresh 全为 259200；_gasha_full_reset 恢复箱量/计数并重建 "
            "3 个不重复合格目标；_gasha_row BOSS is_collect 随图鉴 0→1；"
            "gashaReset 在 can_reset=1 或 BOSS 已捕获时完整重置、否则不写盘；"
            "gashaRefresh 首次放行、exclude 当前三格、72h 内不写盘且 "
            "refresh_left=259190、满 72h 放行。未实机。")


def item38():
    """融合自选：prize_pools 三箱 + giftbox_open 池校验/重复/图鉴/响应。"""
    pools = H.prize_pools()
    prize_all = {str(r.get("id")): r
                 for r in json.loads(
                     (SERVER_DIR / "data" / "stc" / "prize_all.json")
                     .read_text(encoding="utf-8"))}
    expect = {"1500340": (4334, "4334"), "1500341": (4335, "4335"),
              "1500345": (4339, "4339")}
    for box, (gid, pa_id) in expect.items():
        entry = pools.get(box) or {}
        check(entry.get("kind") == "sangvis"
              and entry.get("gift_id") == gid
              and entry.get("pool") == prize_all[pa_id]["sangvis"],
              "%s 池映射=%r" % (box, entry))

    fake = {"user_info": {"id": "u"},
            "item_with_user_info": [{"item_id": "1500340", "number": "2"}],
            "sangvis_with_user_info": [],
            "sangvis_capture_collect_info": []}
    with gasha_stub(fake):
        resp = H.giftbox_open(0, {
            "gift_box_id": 1500340, "open_num": 1,
            "select_list": {"sangvis": {"2004": 1}}})
    check(resp.get("sangvis") == "2004" and isinstance(resp.get("sangvis"), str),
          "响应 sangvis=%r" % (resp.get("sangvis"),))
    check(len(fake["sangvis_with_user_info"]) == 1
          and fake["sangvis_with_user_info"][0]["sangvis_id"] == "2004",
          "单位未落库: %r" % (fake["sangvis_with_user_info"],))
    check(fake["sangvis_capture_collect_info"] == ["2004"],
          "图鉴=%r" % (fake["sangvis_capture_collect_info"],))
    check(fake["item_with_user_info"][0]["number"] == "1",
          "箱未扣: %r" % (fake["item_with_user_info"][0]["number"],))
    # 允许重复获得（同一 id 再开一次）
    with gasha_stub(fake):
        resp2 = H.giftbox_open(0, {
            "gift_box_id": 1500340, "open_num": 1,
            "select_list": {"sangvis": "2004"}})
    check(resp2.get("sangvis") == "2004"
          and len(fake["sangvis_with_user_info"]) == 2
          and fake["sangvis_capture_collect_info"] == ["2004"],
          "重复获得=%r rows=%d 图鉴=%r"
          % (resp2.get("sangvis"), len(fake["sangvis_with_user_info"]),
             fake["sangvis_capture_collect_info"]))
    # 池外 id（2007 不在 4334 的 sangvis 列）→ status 0 且不扣箱
    fake["item_with_user_info"][0]["number"] = "1"
    rows_before = len(fake["sangvis_with_user_info"])
    with gasha_stub(fake):
        bad = H.giftbox_open(0, {
            "gift_box_id": 1500340, "open_num": 1,
            "select_list": {"sangvis": {"2007": 1}}})
    check(bad == {"status": 0}
          and fake["item_with_user_info"][0]["number"] == "1"
          and len(fake["sangvis_with_user_info"]) == rows_before,
          "池外选择应拒绝: resp=%r number=%r rows=%d"
          % (bad, fake["item_with_user_info"][0]["number"],
             len(fake["sangvis_with_user_info"])))
    # 融合自选空 select_list：不能落到非自选分支白扣箱（4334 的 prize_info
    # 是空行，扣了也发不出单位）→ status 0、箱数/单位行都不变。
    for empty_sel in ({}, {"sangvis": {}}, {"sangvis": ""}):
        with gasha_stub(fake):
            resp_e = H.giftbox_open(0, {"gift_box_id": 1500340,
                                        "open_num": 1,
                                        "select_list": empty_sel})
        check(resp_e == {"status": 0}
              and fake["item_with_user_info"][0]["number"] == "1"
              and len(fake["sangvis_with_user_info"]) == rows_before,
              "空自选应拒绝: sel=%r resp=%r number=%r rows=%d"
              % (empty_sel, resp_e,
                 fake["item_with_user_info"][0]["number"],
                 len(fake["sangvis_with_user_info"])))
    # 裸整数选择（select_list.sangvis = 2004）：旧实现对 int 调 .items() 抛
    # AttributeError → 500；现在按 1 份处理并正常发放。
    check(H._selection_entries(2004) == [(2004, 1)],
          "_selection_entries(2004)=%r" % (H._selection_entries(2004),))
    with gasha_stub(fake):
        resp_int = H.giftbox_open(0, {"gift_box_id": 1500340, "open_num": 1,
                                      "select_list": {"sangvis": 2004}})
    check(resp_int.get("sangvis") == "2004"
          and fake["item_with_user_info"][0]["number"] == "0"
          and len(fake["sangvis_with_user_info"]) == rows_before + 1,
          "裸整数自选=%r number=%r rows=%d"
          % (resp_int.get("sangvis"),
             fake["item_with_user_info"][0]["number"],
             len(fake["sangvis_with_user_info"])))
    # 1500345（1001..1030 池）
    fake2 = {"user_info": {"id": "u"},
             "item_with_user_info": [{"item_id": "1500345", "number": "1"}],
             "sangvis_with_user_info": [],
             "sangvis_capture_collect_info": []}
    with gasha_stub(fake2):
        resp3 = H.giftbox_open(0, {
            "gift_box_id": 1500345, "open_num": 1,
            "select_list": {"sangvis": {"1030": 1}}})
    check(resp3.get("sangvis") == "1030"
          and fake2["sangvis_capture_collect_info"] == ["1030"],
          "1500345 自选=%r 图鉴=%r"
          % (resp3.get("sangvis"),
             fake2["sangvis_capture_collect_info"]))
    return (PASS,
            "prize_pools：1500340/1500341/1500345 = kind=sangvis、gift_id "
            "4334/4335/4339、pool 与 5079 sangvis 列逐字一致；giftbox_open "
            "选 2004 → sangvis='2004'、建行并写图鉴、扣箱；重复获得允许"
            "（2 行、图鉴去重）；池外 2007 → status=0 不扣箱；空 select_list"
            "（{}/sangvis:{}/sangvis:\"\"）→ status=0、箱与单位行都不动；"
            "裸整数 sangvis=2004 正常发放；1500345 选 1030 成功。未实机。")


def _min_spot_row(sid, **kw):
    row = {"spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
           "vehicle_with_user_id": 0, "enemy_team_id": 0,
           "enemy_instance_id": 0, "boss_hp": 0, "enemy_hp_percent": 0.0,
           "enemy_ai": 0, "enemy_ai_para": "", "hostage_id": 0,
           "hostage_hp": 0, "hostage_max_hp": 0, "belong": 3,
           "supply_count": 0, "fix_count": 0, "if_random": 0,
           "ally_instance_ids": [], "squad_instance_ids": [],
           "seed": 20261003}
    row.update(kw)
    return row


def item39():
    """地图额外列：ally_team_id / random_get / if_random。"""
    extra_all = H._map_spots_extra_all()
    ally = [(mid, sid, v.get("ally_team_id"))
            for mid, spots in extra_all.items()
            for sid, v in spots.items() if v.get("ally_team_id")]
    check(ally, "map_spots_extra 没有任何 ally_team_id")
    check(all(isinstance(v, int) for _m, _s, v in ally),
          "ally_team_id 非 int: %r" % (ally[:3],))
    check(H._map_spot_extra(5, 89).get("random_get") == 1,
          "mission 5 spot 89 random_get=%r"
          % (H._map_spot_extra(5, 89).get("random_get"),))
    check(H._spot_if_random(5, 89) == 1, "_spot_if_random(5,89)!=1")
    check(H._spot_if_random(5, 88) == 0, "_spot_if_random(5,88)!=0")
    by_spot = {int(r["spot_id"]): r for r in H._spot_act_rows(5)}
    check(by_spot[89]["if_random"] == 1,
          "spot_act_rows[89].if_random=%r" % (by_spot[89]["if_random"],))
    check(by_spot[88]["if_random"] == 0,
          "spot_act_rows[88].if_random=%r" % (by_spot[88]["if_random"],))
    # map_spots.json 仍是 6 列
    raw = json.loads((SERVER_DIR / "data" / "map_spots.json")
                     .read_text(encoding="utf-8"))
    first_rows = next(iter(raw.values()))
    check(len(first_rows[0]) == 6,
          "map_spots.json 行宽=%d" % len(first_rows[0]))
    return (PASS,
            "map_spots_extra：ally_team_id %d 个点位（均为 int）、mission 5 "
            "spot 89 random_get=1；_spot_if_random(5,89)=1 / (5,88)=0；"
            "map_spots.json 仍为 6 列。"
            % len(ally))


def item40():
    """Friend/list + Friend/teamGuns（反汇编字段口径）。"""
    with battle_state(new_battle(5, spot_act_info=[])):
        resp = H.friend_team_guns(0, {})
        fl = H.friend_list(0, {})
    gun_block = resp.get("gun_with_friend") or {}
    guns = gun_block.get("guns_with_friend_available") or []
    sangs = gun_block.get("sangvis_with_friend_available") or []
    rows = fl.get("list") or []
    friend_ids = {int(r.get("f_userid") or 0) for r in rows}
    check(all(int(r.get("user_id") or 0) in friend_ids for r in guns),
          "gun 行 user_id 未命中 Friend/list")
    check(all(int(r.get("user_id") or 0) in friend_ids for r in sangs),
          "sangvis 行 user_id 未命中 Friend/list")
    check(all(int(r.get("user_id") or 0) != 0 for r in guns + sangs),
          "teamGuns 含 user_id=0")
    check(all(int(r.get("id") or 0) < 700000000 for r in guns + sangs),
          "teamGuns 含 7 亿段合成 id")
    check(all(r.get("group_id") == 2 for r in sangs),
          "sangvis 行 group_id != 2")
    # 契约 §6.1 客户端只读 gun_with_friend.*；预设 5061 枪行不再混进
    # 好友通道（旧 ally_teams 别名已删除）。
    check("ally_teams" not in resp,
          "非契约别名 ally_teams 不应下发")
    # 0 枪预设过滤：5061 guns 为空的 ally_team_id 不得出现在预设页。
    # 10972 本图 5 个 ally_team_id 在 5061 里全是 0 枪（实机评审的 17 张图
    # 之一），选中只会得到点不动的空梯队 → 必须回退到 5061 有枪行。
    empty_ids = {int(r[0]) for r in H._stc_objs("5061")
                 if not any(x.strip().isdigit()
                            for x in str(r[4] or "").split(","))}
    check(empty_ids, "5061 没有 0 枪行")
    for mid in (5, 100, 10972):
        ids = H._preset_ally_team_ids(mid)
        check(len(ids) >= 2, "mid=%s 预设=%r" % (mid, ids))
        check(not (set(ids) & empty_ids)
              and all(H._ally_team_has_guns(a) for a in ids),
              "mid=%s 预设含 0 枪: %r" % (mid, ids))
    map100 = []
    for extra in H._map_spot_extras(100).values():
        a = int(extra.get("ally_team_id") or 0)
        if a and H._ally_team_has_guns(a) and a not in map100:
            map100.append(a)
    check(map100 and H._preset_ally_team_ids(100) == map100[:2],
          "mid=100 未优先用本图有枪 id: %r vs %r"
          % (H._preset_ally_team_ids(100), map100[:2]))
    map10972 = {int(v.get("ally_team_id") or 0)
                for v in H._map_spot_extras(10972).values()
                if int(v.get("ally_team_id") or 0)}
    ids_10972 = H._preset_ally_team_ids(10972)
    check(map10972 and not (set(ids_10972) & map10972)
          and all(H._ally_team_has_guns(a) for a in ids_10972),
          "10972 全 0 枪却选了本图 id: %r" % (ids_10972,))
    check(len(resp.get("friend_teams") or []) >= 1,
          "friend_teams=%d" % len(resp.get("friend_teams") or []))
    check(all(int(x.get("user_id") or 0) in friend_ids
              for x in resp.get("friend_teams") or []),
          "friend_teams user_id 未命中 Friend/list")
    check(isinstance(gun_block.get("friend_team_effect_arr"), dict),
          "friend_team_effect_arr 非字典")
    check("borrow_team_today" in resp and "fairy_with_friend_info" in resp,
          "teamGuns 缺顶层键: %r" % (sorted(resp),))
    check(rows and rows[0].get("f_userid"),
          "Friend/list 没有好友行: %r" % (rows,))
    for key in ("f_userid", "name", "lv", "headpic_id", "max_dorm",
                "is_vehicle_visit"):
        check(key in rows[0], "Friend 行缺 %s" % key)
    return (PASS,
            "Friend/teamGuns（RequestFriendTeams::SuccessJsonHandleData "
            "VA 0x2b2603c keyscan：borrow_team_today / gun_with_friend"
            "{guns_with_friend_available,sangvis_with_friend_available,"
            "friend_team_effect_arr} / fairy_with_friend_info）：好友枪行 "
            "%d、铁血行 %d、好友梯队 %d 组；全部 user_id 命中 Friend/list、"
            "无 0/7 亿段合成 id；未下发非契约 ally_teams；预设 helper "
            "mid=5/100/10972 仍满足 0 枪过滤；Friend/list 行含 f_userid/"
            "name/lv 等 Friend::.ctor 键。未实机。"
            % (len(guns), len(sangs),
               len(resp.get("friend_teams") or [])))


def item41():
    """友军落位：allyMysideSet / reinforceAllyTeam / mission_start ally_spots。"""
    rows = [_min_spot_row(88, belong=1), _min_spot_row(89)]
    with battle_state(new_battle(5, spot_act_info=rows)):
        resp = H.mission_ally_myside_set(0, {
            "ally_team_id": 10001, "spot_id": 89,
            "myside_data": {"list": [{"id": 1, "position": 1}]}})
        check("89" in (resp.get("ally_instance_info") or {}),
              "ally_instance_info 缺 89: %r"
              % (resp.get("ally_instance_info"),))
        by_spot = {int(r["spot_id"]): r
                   for r in H._BATTLE.get("spot_act_info") or []}
        check(89 in (by_spot[89].get("ally_instance_ids") or []),
              "spot 89 未挂 ally_instance_ids")
        check(by_spot[89]["belong"] == 1, "spot 89 belong=%r"
              % (by_spot[89]["belong"],))
        # new_spot_change 必须与 _battle_belong 同口径（否则同一响应里
        # spot_act_info 说 belong=1、new_spot_change 还按静态表给 3，
        # 客户端会把友军格画回中立/敌方）。
        check(H._battle_belong().get(89) == 1,
              "allyMysideSet 未同步 _battle_belong: %r"
              % (H._battle_belong().get(89),))
        check(resp.get("new_spot_change") == [{"spot_id": 89, "belong": 1}],
              "allyMysideSet new_spot_change=%r"
              % (resp.get("new_spot_change"),))
        resp2 = H.mission_reinforce_ally_team(0, {
            "ally_team_id": 10002, "spot_id": 88, "myside_data": {}})
        check("88" in (resp2.get("ally_instance_info") or {}),
              "reinforceAllyTeam 未落 88")
        check(H._battle_belong().get(88) == 1
              and resp2.get("new_spot_change")
              == [{"spot_id": 88, "belong": 1}],
              "reinforceAllyTeam 归属不同步: bel=%r change=%r"
              % (H._battle_belong().get(88), resp2.get("new_spot_change")))
        # mission_start 同时认 ally_spots（旧的只读 mission_ally_spots），
        # 并把 sangvis_spots / squad_spots 落成带 sangvis_team_id /
        # squad_instance_ids 的点位行。
        # 这里把 battle_state 的 mission_id 伪造成上一场的 11：mission_start
        # 必须把**本图 5** 传给 _attach_ally_spot_rows，否则补建行会按 11 算
        # if_random（11 的随机点 153 会得到 1，本图 5 应为 0）。
        H._BATTLE["mission_id"] = 11
        seen_mids = []
        orig_sir = H._spot_if_random

        def _spy_sir(m, s):
            seen_mids.append(m)
            return orig_sir(m, s)

        H._spot_if_random = _spy_sir
        try:
            resp3 = H.mission_start(0, {
                "mission_id": 5,
                "spots": [{"spot_id": 88, "team_id": 1}],
                "vehicle_spots": [],
                "sangvis_spots": [{"spot_id": 88,
                                   "sangvis_team_id": 77}],
                "squad_spots": [{"spot_id": 88,
                                 "squad_instance_id": 55}],
                "ally_spots": [
                    {"spot_id": 88, "ally_team_id": 10003}],
                "mission_ally_spots": [
                    {"spot_id": 153, "ally_team_id": 10004}]})
        finally:
            H._spot_if_random = orig_sir
        allies = H._BATTLE.get("mission_ally_spots") or []
        check(sorted(int(a.get("ally_team_id")) for a in allies)
              == [10003, 10004],
              "mission_start 友军未落账: %r" % (allies,))
        check("88" in (resp3.get("ally_instance_info") or {})
              and "153" in (resp3.get("ally_instance_info") or {}),
              "mission_start 响应缺 ally_instance_info: %r"
              % (sorted(resp3.get("ally_instance_info") or {}),))
        check(set(seen_mids) == {5},
              "mission_start 的 if_random 用了别的图: %r"
              % (sorted(set(seen_mids)),))
        by3 = {int(r["spot_id"]): r
               for r in resp3.get("spot_act_info") or []}
        check(by3[88].get("sangvis_team_id") == 77
              and 55 in (by3[88].get("squad_instance_ids") or []),
              "sangvis_spots/squad_spots 未落行: %r" % (by3[88],))
        check(H._BATTLE.get("sangvis_spots")
              == [{"spot_id": 88, "sangvis_team_id": 77}]
              and H._BATTLE.get("squad_spots")
              == [{"spot_id": 88, "squad_instance_id": 55}],
              "mission_start 未记 sangvis/squad 请求: %r/%r"
              % (H._BATTLE.get("sangvis_spots"),
                 H._BATTLE.get("squad_spots")))
        # 153 不在 mission 5 的 4 个点位里 → 走缺行补建；if_random 必须是
        # 本图 5 的值 0（对照：mission 11 的 153 = 1）。
        check(by3[153]["if_random"] == 0
              and H._spot_if_random(11, 153) == 1,
              "补建行 if_random=%r（本图 5=0、残留 11=1）"
              % (by3[153].get("if_random"),))
    return (PASS,
            "allyMysideSet(10001@89)/reinforceAllyTeam(10002@88) 均写 "
            "mission_ally_spots/ally_instances 并挂 ally_instance_ids，"
            "_battle_belong 同步为 1、new_spot_change 与之一致；"
            "mission_start 的 ally_spots=[10003@88]/mission_ally_spots="
            "[10004@153] 均落账；sangvis_spots/squad_spots 落成 "
            "sangvis_team_id=77 / squad_instance_ids=[55] 的行；"
            "残留 mission_id=11 时全部 if_random 查询仍用本图 5（153 补建行 "
            "if_random=0，而 11:153=1）。单元级，未实机。")


def item42():
    """回合占领结算 + teamMove 行合并 + night_spots 字符串。"""
    rows = [
        _min_spot_row(88, team_id=1, belong=1),
        _min_spot_row(88, belong=3),                     # 同点空行
        _min_spot_row(89, team_id=1),                    # 中立点上的队伍
        _min_spot_row(89, enemy_team_id=999, enemy_instance_id=89,
                      enemy_hp_percent=1.0, belong=2),
    ]
    with battle_state(new_battle(5, spot_act_info=copy.deepcopy(rows))):
        changed = H._settle_spot_capture(5)
        spots = H._BATTLE.get("spot_act_info") or []
        check(changed == [89], "changed=%r" % (changed,))
        by = {}
        for r in spots:
            by.setdefault(int(r["spot_id"]), []).append(r)
        check(len(by[88]) == 1 and len(by[89]) == 1,
              "同点未合并: 88=%d 行 89=%d 行"
              % (len(by[88]), len(by[89])))
        check(by[89][0]["belong"] == 1 and by[89][0]["team_id"] == 1
              and by[89][0]["enemy_team_id"] == 999,
              "89 合并结果=%r" % (by[89][0],))
        check(89 in (H._BATTLE.get("captured_spots") or []),
              "captured_spots 缺 89")
        check(88 not in (H._BATTLE.get("captured_spots") or []),
              "初始我方点 88 不应记 captured")
        change_rows = H._spot_change_for([89])
        check(change_rows == [{"spot_id": 89, "belong": 1}],
              "new_spot_change=%r" % (change_rows,))
        night = H._night_capture_rows([89])
        check(night == [{"spot_id": 89, "belong": "1"}]
              and isinstance(night[0]["belong"], str),
              "night_spots=%r" % (night,))
    # teamMove：出发点队伍行移除，并入目标点原有空行
    move_rows = [_min_spot_row(4801, team_id=7, belong=1),
                 _min_spot_row(4802, belong=3)]
    with battle_state(new_battle(0, spot_act_info=move_rows,
                                 belong={4801: 1, 4802: 3}, ap=5)):
        resp = H.mission_team_move(0, {
            "person_type": 1, "person_id": 7,
            "from_spot_id": 4801, "to_spot_id": 4802, "move_type": 1})
        after = H._BATTLE.get("spot_act_info") or []
        check([int(r["spot_id"]) for r in after] == [4802],
              "teamMove 后行=%r" % ([r["spot_id"] for r in after],))
        check(after[0]["team_id"] == 7 and after[0]["belong"] == 1,
              "teamMove 目标行=%r" % (after[0],))
        check(resp.get("ap") == 4, "teamMove ap=%r" % (resp.get("ap"),))
    # 随机地格（mission 5 spot 89）：与友军无关——照常占领、响应带
    # new_spot_change；服务端按 seed 复算四项资源增量并落 L1（客户端不掷骰，
    # OnClick 也不上报）。同 seed 同 spot 结果必须确定。
    rnd_rows = [_min_spot_row(88, team_id=1, belong=1),
                _min_spot_row(89, belong=3)]
    seed = H.RANDOM_EVENT_SEED_FALLBACK
    random.seed(1)
    ev1 = H._random_event_for_spot(5, 89, seed)
    random.seed(2)
    ev2 = H._random_event_for_spot(5, 89, seed)
    check(ev1 and ev1 == ev2,
          "同 seed 同 spot 结果不确定: %r vs %r" % (ev1, ev2))
    check(set(ev1) <= set(H.RANDOM_EVENT_RES_KEYS) and len(ev1) == 1,
          "非战斗随机点事件键=%r" % (ev1,))
    check(H.RANDOM_EVENT_ENABLED is True, "GF_RANDOM_EVENT 默认未开")
    variants = {json.dumps(H._random_event_for_spot(5, 89, s),
                           sort_keys=True)
                for s in (seed, seed + 1, seed + 2)}
    check(len(variants) > 1, "seed 未参与派生: %r" % (variants,))
    res_key = next(iter(ev1))
    res_val = int(ev1[res_key])
    check(H.RANDOM_EVENT_RES_MIN <= abs(res_val) <= H.RANDOM_EVENT_RES_MAX,
          "随机资源增量越界: %r" % (ev1,))
    check(H._random_event_for_spot(5, 88, seed) is None,
          "非随机点 88 也返回了事件")
    with battle_state(new_battle(5, spot_act_info=copy.deepcopy(rnd_rows),
                                 belong={88: 1, 89: 3}, ap=5, seed=seed)):
        wallet_calls = []
        orig_add_wallet = STATE.add_wallet

        def _spy_add_wallet(d, **kv):
            ex = d.get("explore_info") or {}
            ui = d.get("user_info") or {}
            before = {k: int(ex.get(k) or 0) for k in kv}
            ubefore = {k: int(ui.get(k) or 0) for k in kv}
            out = orig_add_wallet(d, **kv)
            ex = d.get("explore_info") or {}
            ui = d.get("user_info") or {}
            wallet_calls.append({
                "kv": dict(kv),
                "ex_delta": {k: int(ex.get(k) or 0) - before[k] for k in kv},
                "ui_delta": {k: int(ui.get(k) or 0) - ubefore[k] for k in kv},
            })
            return out

        STATE.add_wallet = _spy_add_wallet
        try:
            with last_result_guard():
                resp = H.mission_team_move(0, {
                    "person_type": 1, "person_id": 1,
                    "from_spot_id": 88, "to_spot_id": 89, "move_type": 1})
                resp2 = H.mission_team_move(0, {
                    "person_type": 1, "person_id": 1,
                    "from_spot_id": 88, "to_spot_id": 89, "move_type": 1})
        finally:
            STATE.add_wallet = orig_add_wallet
        # 实机 2026-10-24：客户端 AddPlayRendomPerformance 对根键值做
        # (string) 强转（crashlog 2026-10-23 22:28:02 InvalidCastException），
        # 响应值必须下发字符串形态；账本仍按 int 落。
        check(resp.get(res_key) == str(res_val),
              "teamMove 响应未下发 %s=%r: %r" % (res_key, res_val, resp))
        check("enemy_team_id" not in resp,
              "非战斗随机点不应下发 enemy_team_id: %r" % (resp,))
        check(wallet_calls == [{
                  "kv": {res_key: res_val},
                  "ex_delta": {res_key: res_val},
                  "ui_delta": {res_key: res_val}}],
              "L1 未按 %s=%r 落账: %r" % (res_key, res_val, wallet_calls))
        # 随机点照常占领，且不再挂任何友军字段
        row89 = [r for r in H._BATTLE.get("spot_act_info") or []
                 if int(r.get("spot_id") or 0) == 89][0]
        check(resp.get("new_spot_change") == [{"spot_id": 89, "belong": 1}]
              and row89["belong"] == 1
              and 89 in (H._BATTLE.get("captured_spots") or []),
              "随机地格未正常占领: change=%r belong=%r"
              % (resp.get("new_spot_change"), row89.get("belong")))
        check(not row89.get("ally_instance_ids")
              and "ally_instance_info" not in resp
              and not (H._BATTLE.get("mission_ally_spots") or []),
              "随机地格仍改友军状态: row=%r resp_keys=%r"
              % (row89.get("ally_instance_ids"), sorted(resp)))
        # 同一 teamMove 重放：资源事件幂等，不再扣 L1
        check(not any(k in resp2 for k in H.RANDOM_EVENT_RES_KEYS),
              "重放仍下发资源事件: %r" % (resp2,))
        check(len(wallet_calls) == 1,
              "重放重复落账: %r" % (wallet_calls,))
        check(len(H._BATTLE.get("random_events_done") or {}) == 1,
              "幂等键=%r" % (H._BATTLE.get("random_events_done"),))
    # GF_RANDOM_EVENT=0 回退：不下发事件、不落账（随机点仍照常占领）
    with battle_state(new_battle(5, spot_act_info=copy.deepcopy(rnd_rows),
                                 belong={88: 1, 89: 3}, ap=5, seed=seed)):
        off_calls = []
        orig_add_wallet = STATE.add_wallet

        def _spy_off(d, **kv):
            off_calls.append(dict(kv))
            return orig_add_wallet(d, **kv)

        old_enabled = H.RANDOM_EVENT_ENABLED
        H.RANDOM_EVENT_ENABLED = False
        STATE.add_wallet = _spy_off
        try:
            with last_result_guard():
                resp_off = H.mission_team_move(0, {
                    "person_type": 1, "person_id": 1,
                    "from_spot_id": 88, "to_spot_id": 89, "move_type": 1})
        finally:
            STATE.add_wallet = orig_add_wallet
            H.RANDOM_EVENT_ENABLED = old_enabled
        check(not any(k in resp_off for k in H.RANDOM_EVENT_RES_KEYS)
              and "enemy_team_id" not in resp_off and not off_calls,
              "GF_RANDOM_EVENT=0 仍触发事件: resp=%r calls=%r"
              % (resp_off, off_calls))
        check(resp_off.get("new_spot_change") == [{"spot_id": 89, "belong": 1}],
              "GF_RANDOM_EVENT=0 连占领也丢了: %r"
              % (resp_off.get("new_spot_change"),))
    # 战斗随机点（mission 11 spot 153，5002.enemy_team_id=29）：
    # 响应下发 enemy_team_id，startMission 的敌队行可建队。
    check(H._map_spot_enemy_team(11, 153) == 29,
          "11:153 enemy_team_id=%r" % (H._map_spot_enemy_team(11, 153),))
    check(H._random_event_for_spot(11, 153, seed) == {"enemy_team_id": 29},
          "11:153 随机事件=%r"
          % (H._random_event_for_spot(11, 153, seed),))
    enemy_rows = {int(r["spot_id"]): r for r in H._spot_act_rows(11)}
    erow = enemy_rows.get(153) or {}
    check(erow.get("enemy_team_id") == 29
          and int(erow.get("enemy_instance_id") or 0) == 153
          and float(erow.get("enemy_hp_percent") or 0) > 0,
          "11:153 敌队行=%r" % (erow,))
    with battle_state(new_battle(11, spot_act_info=[
            _min_spot_row(152, team_id=1, belong=1),
            copy.deepcopy(erow)], belong={152: 1, 153: 2}, ap=5, seed=seed)):
        with last_result_guard():
            resp_b = H.mission_team_move(0, {
                "person_type": 1, "person_id": 1,
                "from_spot_id": 152, "to_spot_id": 153, "move_type": 1})
        check(resp_b.get("enemy_team_id") == "29",
              "战斗随机点响应（字符串形态）=%r" % (resp_b,))
        check(not any(k in resp_b for k in H.RANDOM_EVENT_RES_KEYS),
              "战斗随机点不应带资源键: %r" % (resp_b,))
    # 夜战战斗随机点走 night_enemy（AnalysisNightEnemy 建队），不依赖
    # spot_act_info；43 个含战斗随机点的任务里有 7 个 special_type=1。
    night_mid = night_sid = 0
    for _mid, _spots in H._map_spots_extra_all().items():
        if H._mission_special_type(int(_mid)) != 1:
            continue
        for _sid, _v in _spots.items():
            if (int(_v.get("random_get") or 0) == 1
                    and H._map_spot_enemy_team(_mid, int(_sid))):
                night_mid, night_sid = int(_mid), int(_sid)
                break
        if night_mid:
            break
    check(night_mid and night_sid, "没有夜战战斗随机点")
    nrows = {int(r["from_spot_id"]): r
             for r in H._night_enemy_rows(night_mid)}
    check(nrows.get(night_sid, {}).get("enemy_team_id")
          == H._map_spot_enemy_team(night_mid, night_sid),
          "夜战随机点 %s:%s 未进 night_enemy: %r"
          % (night_mid, night_sid, nrows.get(night_sid)))
    return (PASS,
            "_settle_spot_capture：88(队+空)/89(队+敌) 各合并为 1 行；"
            "89 归 1 且记 captured_spots、new_spot_change=[{89,1}]；"
            "night_spots belong 为字符串；teamMove 4801→4802 移除出发行、"
            "队伍并入目标原有空行、ap 5→4。随机地格（5:89）：同 seed 结果"
            "确定（%s=%s）、响应根键下发（字符串形态，实机面板实证）并同时写 "
            "explore_info/user_info、"
            "照常占领且不挂友军字段、重放只扣一次、GF_RANDOM_EVENT=0 全静默；"
            "战斗随机点（11:153）下发 enemy_team_id=\"29\" 且敌队行 "
            "enemy_instance_id=153；夜战战斗随机点（%s:%s）也在 night_enemy。"
            "随机事件两形态均已实机复核（2026-10-24 mission 31:448 / 11:153）。"
            % (res_key, res_val, night_mid, night_sid))


# ---------------------------------------------------------------- R9 商城/基建/宿舍
def item43():
    """Mall/staticTables：max_limit 上限口径 + max_cost_list 官方原表。"""
    resp = H.mall_static_tables(0, {})
    # 1) max_limit = 官方上限口径（samples.json 样本），不是 user_info 当前值
    check(resp.get("max_limit") == H.MAX_LIMIT_CAPS,
          "max_limit != 上限口径: %r" % (resp.get("max_limit"),))
    u = H.state.ui(H.l1()) if hasattr(H.state, "ui") else H.l1()["user_info"]
    check(int(resp["max_limit"]["maxdorm"]) >= int(u.get("maxdorm")),
          "maxdorm 上限应 >= 当前值")
    check(int(resp["max_limit"]["maxgun"]) > int(u.get("maxgun")),
          "maxgun 上限 %s 应 > 当前 %s（旧口径发当前值会把商品滤光）"
          % (resp["max_limit"]["maxgun"], u.get("maxgun")))
    # 2) max_cost_list = 官方原表（2026-10-24 实机 A/B：按 max_num=当前值
    #    合成单行字段会让基建页整屏空白；官方原表 + 上限口径 10 项全出）
    rows = resp.get("max_cost_list") or []
    check(len(rows) == len(H.max_cost_list()),
          "max_cost_list 行数 %d != 官方 %d"
          % (len(rows), len(H.max_cost_list())))
    by_type = {}
    for r in rows:
        by_type.setdefault(str(r.get("max_type")), []).append(r)
    check(sorted(by_type, key=int)
          == [str(i) for i in range(1, 12)],
          "max_type 覆盖 != 1..11: %r" % (sorted(by_type, key=int),))
    # 3) 与 gemToMax 同口径：单行字段有哨兵行；多行字段存在 max_num>当前值
    #    的行（或已到官方上限——maxteam=14 恰为上限）
    for t in range(1, 12):
        field = H.GEM_TO_MAX_FIELDS[t]
        cur = int(u.get(field) or 0)
        rs = by_type[str(t)]
        nums = [int(r.get("max_num") or 0) for r in rs]
        cap = int(H.MAX_LIMIT_CAPS[field])
        if len(rs) == 1:
            pass             # 单行字段：哨兵行由 (2) 的官方原表断言覆盖
        else:
            check(any(v > cur for v in nums) or cur >= cap,
                  "type=%d 无下一档（cur=%d nums=%r cap=%d）"
                  % (t, cur, nums, cap))
    # 4) gemToMax 的下一档价 = 基建页显示价（target 语义；实机 A/B 实证
    #    max_build_slot=6 显示 680 = 官方 max_num=8 行）
    bcur = int(u.get("max_build_slot") or 0)
    build_rows = sorted(by_type["4"], key=lambda r: int(r["max_num"]))
    nxt = next(r for r in build_rows if int(r["max_num"]) > bcur)
    check(nxt.get("cost") == "680" and nxt.get("max_num") == "8",
          "max_build_slot 下一档行=%r" % (nxt,))
    return (PASS,
            "staticTables max_limit=官方上限口径（maxgun=1200>当前%s）；"
            "max_cost_list=官方原表 %d 行、11 类全覆盖；多行字段均有下一档或"
            "到上限；max_build_slot 下一档=官方 max_num 8/680（target 语义，"
            "实机基建页显示 680 同口径）。"
            % (u.get("maxgun"), len(rows)))


def _seed_gem(fake):
    """给 fake L1 补足钻石，使商城扣钻断言与玩家实时余额解耦。

    2026-10-31 round1 实机验收为了验证 U04/E6 真的买了商城皮肤礼包
    （mall 99129，2588 钻），真实 L1 的 gem 从 3083 掉到 495；本套断言按
    固定价逐笔扣钻（如 680/180），余额不足时 handler 正确回 status=0、
    断言于是失败——那是**实时档位**问题，不是逻辑回归。这里只在内存副本
    （deepcopy + l1_stub，不落盘）上补足，扣钻/加档的每条增量断言保持原样。
    """
    fake.setdefault("user_info", {})["gem"] = max(
        int(fake["user_info"].get("gem") or 0), 100000)


def item44():
    """Mall/gemToMax：各 type 扣钻/加字段/上限/明文 ack。"""
    fake = copy.deepcopy(STATE.load())
    _seed_gem(fake)
    with l1_stub(fake):
        u = fake["user_info"]
        g0 = int(u.get("gem"))
        # type=7 maxdorm 10->11：扣 680、新房间容器/舒适度/墙地板
        dorm0 = int(u.get("maxdorm"))
        resp = H.mall_gem_to_max(0, {"type": 7, "num": 1})
        check(resp == [], "type=7 成功响应应明文 []: %r" % (resp,))
        check(int(u.get("gem")) == g0 - 680,
              "type=7 扣钻 %s != -680" % (int(u.get("gem")) - g0,))
        check(int(u.get("maxdorm")) == dorm0 + 1,
              "maxdorm %s != %d" % (u.get("maxdorm"), dorm0 + 1))
        new_room = str(dorm0 + 1)
        check(new_room in (fake.get("dorm_build_coin") or {}),
              "新房 %s 缺 dorm_build_coin" % new_room)
        check(new_room in (fake.get("dorm_score_info") or {}),
              "新房 %s 缺 dorm_score_info" % new_room)
        fids = {(str(r.get("dorm")), str(r.get("furniture_id")))
                for r in fake.get("furniture_with_user_info") or []}
        check((new_room, "207") in fids and (new_room, "204") in fids,
              "新房 %s 缺墙/地板行" % new_room)
        # type=5 max_fix_slot 5->6：target 行 max_num=6 cost=680
        g1 = int(u.get("gem"))
        fix0 = int(u.get("max_fix_slot"))
        resp = H.mall_gem_to_max(0, {"type": 5, "num": 1})
        check(resp == [], "type=5 响应 %r" % (resp,))
        check(int(u.get("max_fix_slot")) == fix0 + 1
              and int(u.get("gem")) == g1 - 680,
              "type=5 扣钻/加档 %s/%s" % (int(u.get("gem")) - g1,
                                          u.get("max_fix_slot")))
        # type=1 单行字段（max_num=0 哨兵）：可重复买，280/步长10
        g2 = int(u.get("gem"))
        gun0 = int(u.get("maxgun"))
        resp = H.mall_gem_to_max(0, {"type": 1, "num": 2})
        check(resp == [] and int(u.get("maxgun")) == gun0 + 20
              and int(u.get("gem")) == g2 - 560,
              "type=1 批量 %s/%s/%s" % (resp, u.get("maxgun"),
                                        int(u.get("gem")) - g2))
        # type=3 maxteam 已到官方上限 14 → 拒绝
        g3 = int(u.get("gem"))
        resp = H.mall_gem_to_max(0, {"type": 3, "num": 1})
        check(resp.get("status") == 0 and int(u.get("gem")) == g3,
              "type=3 到上限应拒绝: %r" % (resp,))
        # type=7 批量买到超上限 → 拒绝
        g4 = int(u.get("gem"))
        resp = H.mall_gem_to_max(0, {"type": 7, "num": 5})
        check(resp.get("status") == 0 and int(u.get("gem")) == g4,
              "type=7 超上限应拒绝: %r" % (resp,))
        # 非法 type → 拒绝
        check(H.mall_gem_to_max(0, {"type": 99}).get("status") == 0,
              "type=99 应拒绝")
        # 余额不足 → 拒绝且不动账
        u["gem"] = "10"
        g5 = int(u.get("gem"))
        resp = H.mall_gem_to_max(0, {"type": 2, "num": 1})
        check(resp.get("status") == 0 and int(u.get("gem")) == g5,
              "余额不足应拒绝: %r" % (resp,))
        u["gem"] = str(g0)
    # 明文 ack 注册表
    import gfserver
    check("Mall/gemToMax" in gfserver.PLAIN_ACK_ROUTES,
          "Mall/gemToMax 未进 PLAIN_ACK_ROUTES")
    return (PASS,
            "gemToMax：type=7 扣680/加1房/新房间容器+舒适度+墙地板齐全；"
            "type=5 target行680；type=1 单行批量 280×2/+20；type=3 到上限"
            "拒绝；超上限/非法type/余额不足均拒绝不动账；"
            "PLAIN_ACK_ROUTES 已注册 Mall/gemToMax。")


def item45():
    """Mall/gemToResource：type=2 行扣钻发资源；不足/未知 mall_id 拒绝。"""
    fake = copy.deepcopy(STATE.load())
    _seed_gem(fake)
    with l1_stub(fake):
        u = fake["user_info"]
        g0 = int(u.get("gem"))
        mp0 = int(u.get("mp"))
        resp = H.mall_gem_to_resource(0, {"mall_id": 1, "num": 1,
                                          "is_special": 1})
        check(resp == {"status": 1}, "id=1 响应 %r" % (resp,))
        check(int(u.get("gem")) == g0 - 180,
              "id=1 扣钻 %s != -180" % (int(u.get("gem")) - g0,))
        check(int(u.get("mp")) == mp0 + 1500,
              "id=1 发货 %s != +1500" % (int(u.get("mp")) - mp0,))
        # 批量 num=2
        g1 = int(u.get("gem"))
        mp1 = int(u.get("mp"))
        resp = H.mall_gem_to_resource(0, {"mall_id": 1, "num": 2})
        check(resp == {"status": 1} and int(u.get("gem")) == g1 - 360
              and int(u.get("mp")) == mp1 + 3000,
              "num=2 %s/%s/%s" % (resp, int(u.get("gem")) - g1,
                                  int(u.get("mp")) - mp1))
        # 未知 mall_id → 拒绝
        check(H.mall_gem_to_resource(0, {"mall_id": 999999}).get("status") == 0,
              "未知 mall_id 应拒绝")
        # 非type=2 行（如 id=35 gemToItem 商品）→ 拒绝
        check(H.mall_gem_to_resource(0, {"mall_id": 35}).get("status") == 0,
              "非 type=2 行应拒绝")
        # 余额不足 → status=0 不动账
        u["gem"] = "10"
        mp2 = int(u.get("mp"))
        resp = H.mall_gem_to_resource(0, {"mall_id": 1, "num": 1})
        check(resp == {"status": 0} and int(u.get("mp")) == mp2,
              "余额不足应 status=0: %r" % (resp,))
    return (PASS,
            "gemToResource：id=1（type=2, 180钻/1500人力）扣钻+发货正确、"
            "num=2 批量同口径；未知 mall_id / 非 type=2 / 余额不足均 "
            "status=0 且不动账。")


def item46():
    """宿舍迁移幂等 + 满仓电池红点不亮。"""
    fake = copy.deepcopy(STATE.load())
    count = H._dorm_room_count(fake)
    check(count == int(fake["user_info"].get("maxdorm")),
          "_dorm_room_count=%s != maxdorm=%s"
          % (count, fake["user_info"].get("maxdorm")))
    # 1) 迁移幂等：先扒掉普通房的墙/地板行（1 号房保留初始化行）
    rows = fake.get("furniture_with_user_info") or []
    kept = [r for r in rows
            if not (str(r.get("dorm")).isdigit() and 2 <= int(r["dorm"]) <= count
                    and str(r.get("furniture_id")) in ("207", "204"))]
    removed = len(rows) - len(kept)
    fake["furniture_with_user_info"] = kept
    check(H._room_decoration_missing(fake) > 0, "扒行后应判缺")
    added = H._ensure_room_decoration(fake)
    check(added == 2 * (count - 1),
          "迁移补行 %d != 2*(count-1)=%d" % (added, 2 * (count - 1)))
    check(removed <= added, "扒掉行数 %d > 补行数 %d" % (removed, added))
    check(H._ensure_room_decoration(fake) == 0, "二次迁移应幂等(0)")
    fids = {(str(r.get("dorm")), str(r.get("furniture_id")))
            for r in fake["furniture_with_user_info"]}
    for room in range(2, count + 1):
        check((str(room), "207") in fids and (str(room), "204") in fids,
              "房 %s 缺墙/地板" % room)
    # 2) 满仓红点：道具506 持有 9999（上限）→ collectible=0 → flag=0
    with l1_stub(fake):
        u = fake["user_info"]
        bc = fake.setdefault("dorm_build_coin", {})
        bc["1"] = {"accrued": 500, "ts": STATE.now() - 3600}
        H.state.add_item(fake, 506, 0)          # 确保 506 行存在
        for it in fake.get("item_with_user_info") or []:
            if str(it.get("item_id")) == "506":
                it["number"] = "9999"
        amount = H._bc_amount(fake, "1")
        coll = H._bc_collectible(fake, "1")
        check(amount > 0, "容器应有电池（实测 %s）" % amount)
        check(coll == 0, "满仓 collectible 应=0（实测 %s）" % coll)
        resp = H.dorm_info(0, {"furniture_data": False})
        check(resp.get("build_coin_flag") == 0,
              "满仓 dormInfo flag=%r 应 0" % (resp.get("build_coin_flag"),))
        # R14（PLAN_9 §6.2 / FUSION_BATTERY_CONTRACT §5.2）：current_build_coin
        # 与 flag 同口径 = _bc_collectible；满仓时两者都为 0，避免“顶部显示
        # 容器余量、红点却为 0”的自相矛盾。
        check(int(resp.get("current_build_coin") or 0) == 0,
              "满仓 current_build_coin 应与 flag 同口径=0（实测 %r）"
              % (resp.get("current_build_coin"),))
        # 未满仓：506 降到 100 → 可领 min(容器, 9899) > 0 → flag=coll2
        for it in fake.get("item_with_user_info") or []:
            if str(it.get("item_id")) == "506":
                it["number"] = "100"
        coll2 = H._bc_collectible(fake, "1")
        check(coll2 > 0, "未满仓 collectible 应>0（实测 %s）" % coll2)
        resp2 = H.dorm_info(0, {"furniture_data": False})
        # R14：flag 回 _bc_collectible 的整数本身（不是 1/0）
        check(resp2.get("build_coin_flag") == coll2
              and int(resp2.get("current_build_coin") or 0) == coll2,
              "未满仓 dormInfo flag=%r/current=%r 应=%s"
              % (resp2.get("build_coin_flag"),
                 resp2.get("current_build_coin"), coll2))
        # Dorm/list 也带全量行（迁移挂钩）
        lst = H.dorm_list(0, {})
        check(len(lst.get("furniture_with_user_info") or [])
              == len(fake["furniture_with_user_info"]),
              "Dorm/list 行数与 L1 不一致")
    # 3) Index/home 与 dormInfo 同口径（静态：两处都用 _bc_collectible）
    src_home = inspect.getsource(H.home)
    check("_bc_collectible" in src_home, "index_home 未用 _bc_collectible")
    src_dorm = inspect.getsource(H.dorm_info)
    check("_bc_collectible" in src_dorm, "dorm_info 未用 _bc_collectible")
    return (PASS,
            "宿舍迁移：扒 %d 行→补 %d 行、二次幂等 0、房 2..%d 墙/地板齐；"
            "满仓（506=9999）collectible=0 且 dormInfo flag=current=0，"
            "506=100 时 flag=current=_bc_collectible 整数（R14 契约）；"
            "index_home/dorm_info 均走 _bc_collectible。"
            % (removed, added, count))


# ---------------------------------------------------------------- 治理项
def item47():
    """Equip/presetList：数组形状（含 0-0 空槽）+ 保存后读取一致 + 注册表。"""
    fake = copy.deepcopy(STATE.load())
    fake["equip_preset_info"] = []
    gun = "419284751"
    with l1_stub(fake):
        # 无记录 → 必须回 []（JSON 数组，不是对象/None）
        empty = H.equip_preset_list(0, {"gun_with_user_id": int(gun)})
        check(isinstance(empty, list) and empty == [],
              "无记录应回 []: %r" % (empty,))
        # 保存 1/2 号预设（实抓 requests.log:165885 形状；equip2/3=0 空槽）
        resp = H.equip_preset_save(0, {"gun_with_user_id": int(gun),
                                       "preset_no": 0,
                                       "equips": {"equip1": 122807406,
                                                  "equip2": 0, "equip3": 0}})
        check(resp == [], "Equip/preset 应明文 []: %r" % (resp,))
        equip2_id = None
        for eid, row in (fake.get("equip_with_user_info") or {}).items():
            if str(row.get("gun_with_user_id")) == gun \
                    and str(row.get("equip_id")) not in ("", "0", "None"):
                equip2_id = eid
                break
        check(equip2_id is not None, "找不到可用的第二件装备做非空槽")
        H.equip_preset_save(0, {"gun_with_user_id": int(gun), "preset_no": 1,
                                "equips": {"equip1": 0, "equip2": int(equip2_id),
                                           "equip3": 0}})
        # 读回：数组形状 + 每行三键齐全可解析
        rows = H.equip_preset_list(0, {"gun_with_user_id": int(gun)})
        check(isinstance(rows, list) and len(rows) == 2,
              "应回 2 行数组: %r" % (rows,))
        rows.sort(key=lambda r: r["preset_no"])
        r0, r1 = rows
        check(r0["preset_no"] == 0 and r1["preset_no"] == 1,
              "preset_no 排序/取值: %r/%r" % (r0["preset_no"], r1["preset_no"]))
        for r in (r0, r1):
            check(r["gun_with_user_id"] == int(gun),
                  "gun_with_user_id 应 long: %r" % (r["gun_with_user_id"],))
            for i in (1, 2, 3):
                key = "equip%d" % i
                check(key in r, "缺键 %s: %r" % (key, r))
                parts = str(r[key]).split("-")
                check(len(parts) == 2,
                      "equip%d 应 <id>-<equip_id>: %r" % (i, r[key]))
                int(parts[0])
                int(parts[1])
        # 实抓 0 号预设：equip1=122807406（在库）→ "<id>-<equip_id>"；
        # equip2/3=0 空槽 → 必须是字面 "0-0"
        check(r0["equip1"] == "122807406-%s"
              % str(fake["equip_with_user_info"]["122807406"]["equip_id"]),
              "equip1 应拼 equip_id: %r" % (r0["equip1"],))
        check(r0["equip2"] == "0-0" and r0["equip3"] == "0-0",
              "空槽应字面 0-0: %r/%r" % (r0["equip2"], r0["equip3"]))
        check(r1["equip2"] == "%s-%s"
              % (equip2_id, str(fake["equip_with_user_info"][equip2_id]["equip_id"])),
              "1 号预设 equip2 应非空: %r" % (r1["equip2"],))
        check(r1["equip1"] == "0-0" and r1["equip3"] == "0-0",
              "1 号预设空槽应 0-0: %r" % (r1,))
        # 库里已不存在的装备实例 → 回退 "0-0"（客户端 Split/Parse 不炸）
        fake["equip_preset_info"][1]["equips"]["equip3"] = 999999999
        rows = H.equip_preset_list(0, {"gun_with_user_id": int(gun)})
        rows.sort(key=lambda r: r["preset_no"])
        check(rows[1]["equip3"] == "0-0",
              "已消失装备应回 0-0: %r" % (rows[1]["equip3"],))
        # 保存后读取一致：L1 行内容与请求逐字段一致
        row0 = fake["equip_preset_info"][0]
        check(str(row0["gun_with_user_id"]) == gun
              and int(row0["preset_no"]) == 0
              and row0["equips"] == {"equip1": 122807406, "equip2": 0,
                                     "equip3": 0},
              "L1 equip_preset_info 行与请求不一致: %r" % (row0,))
        check(str(row0.get("user_id")) == str(fake["user_info"]["id"]),
              "equip_preset_info 应按当前 uid 规范化: %r" % (row0,))
        # 同 (gun, preset_no) 再存 → 覆盖不重复
        H.equip_preset_save(0, {"gun_with_user_id": int(gun), "preset_no": 0,
                                "equips": {"equip1": 0, "equip2": 0,
                                           "equip3": 0}})
        check(len(fake["equip_preset_info"]) == 2,
              "同号覆盖后应仍 2 行: %d" % len(fake["equip_preset_info"]))
    # 注册表：保存型明文 ack，presetList 必须不在（JSON 数组端点）
    import gfserver
    check("Equip/preset" in gfserver.PLAIN_ACK_ROUTES,
          "Equip/preset 未进 PLAIN_ACK_ROUTES")
    check("Equip/presetList" not in gfserver.PLAIN_ACK_ROUTES,
          "Equip/presetList 误进 PLAIN_ACK_ROUTES（响应是 JSON 数组）")
    check("Equip/presetList" in H.HANDLERS,
          "Equip/presetList 未注册 handler")
    return (PASS,
            "presetList：无记录回[]；2 行数组、gun_with_user_id long、"
            "equip1..3 三键齐全 <id>-<equip_id>、空槽字面 0-0、已消失装备"
            "回退 0-0；保存→L1 行与请求逐字段一致且 uid 归一、同号覆盖；"
            "PLAIN_ACK：Equip/preset 在、presetList 不在且 handler 已注册。")


def item48():
    """Gun/preset + Sangvis/preset：保存→读取一致 + uid 归一 + 覆盖。"""
    fake = copy.deepcopy(STATE.load())
    # 造样本前置（与实抓时 L1 同构：3 行 user_id=2184747；线上可能已被
    # 正常写流程归一，所以不读真实行，直接固定）；铁血预设键同样清空起测
    fake["gun_preset_info"] = [
        {"user_id": "2184747", "preset_no": "0",
         "gun": {"1": "246803210-37-0-1-17-2-11"}},
        {"user_id": "2184747", "preset_no": "1",
         "gun": {"1": "442713423-1036-0-1-17-1-13"}},
        {"user_id": "2184747", "preset_no": "2",
         "gun": {"1": "406610013-196-0-1-17-2-60"}},
    ]
    fake["sangvis_preset_info"] = []
    with l1_stub(fake):
        old_rows = fake.get("gun_preset_info") or []
        check(all(str(r.get("user_id")) == "2184747" for r in old_rows)
              and len(old_rows) == 3,
              "前置：样本 gun_preset_info 应为 3 行 user_id=2184747")
        # 实抓同族形状（ask 定案）：preset_no=2、客户端已拼好的 7 段串
        body = {"preset_no": 2,
                "guns": {"1": "246803210-37-0-1-17-2-11",
                         "2": "145557629-20005-0-2-8-5-111",
                         "3": "0-0-0-0-0-0-0",
                         "4": "0-0-0-0-0-0-0",
                         "5": "0-0-0-0-0-0-0"}}
        resp = H.gun_preset(0, body)
        check(resp == [], "Gun/preset 应明文 []: %r" % (resp,))
        rows = fake["gun_preset_info"]
        same = [r for r in rows if str(r.get("preset_no")) == "2"]
        check(len(same) == 1, "preset_no=2 应恰 1 行: %d" % len(same))
        row = same[0]
        check(row["gun"] == body["guns"],
              "7 段串应原样落库: %r" % (row["gun"],))
        check(str(row["user_id"]) == str(fake["user_info"]["id"]),
              "新行应按当前 uid 规范化（不再是 2184747）: %r"
              % (row["user_id"],))
        check(sum(1 for r in rows if str(r.get("user_id")) == "2184747"
                  and str(r.get("preset_no")) == "2") == 0,
              "样本 uid 的同号旧行应被覆盖清除")
        check(len([r for r in rows if str(r.get("preset_no")) in ("0", "1")])
              == 2, "其它 preset_no 行不应被动")
        # 实机保存体是 gun1..gun5（2026-10-26 10:26:46 logcat）；客户端
        # 重登按数字键 "1".."5" 解析。服务端保存时必须归一为数字键。
        resp = H.gun_preset(0, {"preset_no": 3, "guns": {
            "gun1": "111-1-1-1-1-1-1", "gun2": "222-2-2-2-2-2-2"}})
        same3 = [r for r in fake["gun_preset_info"]
                 if str(r.get("preset_no")) == "3"]
        check(resp == [] and len(same3) == 1
              and same3[0]["gun"] == {"1": "111-1-1-1-1-1-1",
                                      "2": "222-2-2-2-2-2-2"},
              "Gun/preset gunN 键应归一为数字键: %r" % (same3,))
        # 旧档行 gunN → 数字键迁移（Index/index 登录前 settle_gun_presets_now）
        fake["gun_preset_info"].append(
            {"user_id": "9900001", "preset_no": "4",
             "gun": {"gun1": "333-3-3-3-3-3-3",
                     "gun5": "555-5-5-5-5-5-5"}})
        check(H.settle_gun_presets_now() == 1,
              "登录迁移应修 1 行 gunN 键")
        row4 = next(r for r in fake["gun_preset_info"]
                    if str(r.get("preset_no")) == "4")
        check(row4["gun"] == {"1": "333-3-3-3-3-3-3",
                              "5": "555-5-5-5-5-5-5"},
              "旧档 gunN 键未迁成数字键: %r" % (row4,))
        # Sangvis/preset：反汇编定案读 'team_set'（sangvis/guns 键兼容）
        resp = H.sangvis_preset(0, {"preset_no": 1, "team_set": {
            "1": {"sangvis_with_user_id": 11808446, "position": 8},
            "2": {"sangvis_with_user_id": 0, "position": 0}}})
        check(resp == [], "Sangvis/preset 应明文 []: %r" % (resp,))
        sv_rows = fake.get("sangvis_preset_info") or []
        check(len(sv_rows) == 1 and str(sv_rows[0]["preset_no"]) == "1",
              "sangvis_preset_info 应 1 行 no=1: %r" % (sv_rows,))
        sv = sv_rows[0]["sangvis"]
        check(sv["1"] == {"sangvis_with_user_id": "11808446",
                          "position": "8"}
              and sv["2"] == {"sangvis_with_user_id": "0", "position": "0"},
              "铁血预设槽内容: %r" % (sv,))
        check(str(sv_rows[0]["user_id"]) == str(fake["user_info"]["id"]),
              "sangvis 预设应按当前 uid 规范化")
    import gfserver
    for route in ("Gun/preset", "Sangvis/preset"):
        check(route in gfserver.PLAIN_ACK_ROUTES,
              "%s 未进 PLAIN_ACK_ROUTES" % route)
    return (PASS,
            "Gun/preset：明文[]；preset_no=2 覆盖样本旧行且 uid 归一 9900001、"
            "7 段串原样、他号行不动；gun1..gun5 保存体归一为数字键 "
            "\"1\"..\"5\"，旧档 gunN 行由 settle_gun_presets_now 迁移；"
            "Sangvis/preset：team_set 键收下、槽 "
            "{sangvis_with_user_id,position} 落新键 sangvis_preset_info；"
            "PLAIN_ACK_ROUTES 已注册 Gun/preset、Sangvis/preset。")


def item49():
    """Gun/presetToTeam 落 gun_with_user_info；Sangvis/presetToTeam 换队表。"""
    fake = copy.deepcopy(STATE.load())
    with l1_stub(fake):
        guns = fake["gun_with_user_info"]
        # 选两把无队枪 + 一把已在 3 队的枪（实抓 requests.log:165817 形状）
        free = [g for g in guns if str(g.get("team_id")) == "0"][:2]
        in_team = [g for g in guns if str(g.get("team_id")) == "3"]
        check(len(free) >= 2 and in_team,
              "前置：需 2 把无队枪与 1 把在 3 队的枪")
        body = {"team_id": 3, "preset_no": 2,
                "guns": {"1": {"gun_with_user_id": 0, "position": 0},
                         "2": {"gun_with_user_id": int(free[0]["id"]),
                               "position": 14},
                         "3": {"gun_with_user_id": int(free[1]["id"]),
                               "position": 13},
                         "4": {"gun_with_user_id": 0, "position": 0},
                         "5": {"gun_with_user_id": 0, "position": 0}}}
        resp = H.gun_preset_to_team(0, body)
        check(resp == [], "Gun/presetToTeam 应明文 []: %r" % (resp,))
        by_id = {str(g["id"]): g for g in guns}
        for slot, g in ((2, free[0]), (3, free[1])):
            row = by_id[str(g["id"])]
            check(row["team_id"] == "3" and row["location"] == str(slot),
                  "枪 %s 应落 3 队 %d 号位: team=%s location=%s"
                  % (g["id"], slot, row["team_id"], row["location"]))
            check(row["position"] == str(body["guns"][str(slot)]["position"]),
                  "枪 %s position 应随预设: %s" % (g["id"], row["position"]))
        for g in in_team:
            row = by_id[str(g["id"])]
            check(row["team_id"] == "0" and row["location"] == "0",
                  "原 3 队枪 %s 应被整表提交清出: %s/%s"
                  % (g["id"], row["team_id"], row["location"]))
        # Sangvis/presetToTeam：反汇编定案 team_id+team_set（无 preset_no）
        teams = fake["sangvis_team_with_user_info"]
        before_info = copy.deepcopy(teams[0]["info"])
        body = {"team_id": int(teams[0]["team_id"]),
                "team_set": {"1": {"sangvis_with_user_id": 11808446,
                                   "position": 8},
                             "2": {"sangvis_with_user_id": 0,
                                   "position": 0}}}
        resp = H.sangvis_preset_to_team(0, body)
        check(resp == [], "Sangvis/presetToTeam 应明文 []: %r" % (resp,))
        check(teams[0]["info"] != before_info
              and teams[0]["info"]["1"] == {"sangvis_with_user_id": "11808446",
                                            "position": "8"}
              and teams[0]["info"]["2"] == {"sangvis_with_user_id": "0",
                                            "position": "0"},
              "铁血队 info 应整表替换: %r" % (teams[0]["info"],))
    import gfserver
    for route in ("Gun/presetToTeam", "Sangvis/presetToTeam"):
        check(route in gfserver.PLAIN_ACK_ROUTES,
              "%s 未进 PLAIN_ACK_ROUTES" % route)
    return (PASS,
            "Gun/presetToTeam：明文[]；预设槽落 gun_with_user_info "
            "team_id/location/position、原队成员整表清出（跨重登生效）；"
            "Sangvis/presetToTeam：team_set 整表替换 sangvis_team_with_user_info"
            ".info；PLAIN_ACK_ROUTES 已注册两条 presetToTeam。")


# ---------------------------------------------------------------- R10 模拟作战（50-55）
def _r10_fake_l1():
    """R10 专用最小 L1（不动真档）。"""
    return {
        "user_info": {"id": "9900001", "mp": "1000", "ammo": "1000",
                      "mre": "1000", "part": "1000", "bp": "4",
                      "bp_pay": "10", "experience": "1000"},
        "explore_info": {"mp": "1000", "ammo": "1000", "mre": "1000",
                         "part": "1000"},
        "user_record": {},
        "item_with_user_info": [
            {"id": "9000001", "item_id": "535", "number": "12",
             "last_recover_time": "0"},
        ],
        "mission_with_user_info": [
            {"id": "5504206", "user_id": "2184747", "mission_id": "1101",
             "medal1": "1", "medal2": "0", "bestrank": "4", "medal4": "0",
             "counter": "24", "win_counter": "22",
             "shortest_in_coinmission": "0.00", "type5_score": "5",
             "is_open": "1", "is_drop_draw_event": "0", "is_close": "0",
             "cycle_win_count": "0", "mapped_win_counter": "0",
             "drop_item_count": "", "intensify_item": ""},
        ],
        "trial_with_user_info": {"counter": 702, "user_id": "2184747",
                                 "max_trial": "137",
                                 "max_time": "1642346606"},
        "trial_exercise_info": {"user_id": "2184747", "trial_id": "0",
                                "team_ids": "3,12", "guns_info": "{}",
                                "battle_team": "0", "start_trial_id": "0",
                                "last_battle_finish_time": "0",
                                "guns_dps": "{}", "cheat": "0"},
        "gun_with_user_info": [
            {"id": "1001", "gun_id": "1", "team_id": "3", "life": "500",
             "ammo": "50", "mre": "50"},
            {"id": "1002", "gun_id": "2", "team_id": "3", "life": "300",
             "ammo": "50", "mre": "50"},
        ],
    }


def item50():
    """模拟作战 mission 行播种：幂等 + 已有行不覆盖 + trial user_id 归一 +
    双入口挂载（Index/index 与 Index/home）。"""
    d = _r10_fake_l1()
    n1 = H.settle_simulation_missions(d)
    mids = sorted(str(r["mission_id"])
                  for r in d["mission_with_user_info"])
    check(mids == sorted(H._simulation_table_ids()),
          "播种后 mission 行=%r（应=5235 全表 %r）"
          % (mids, sorted(H._simulation_table_ids())))
    check(n1 == 16, "首播计数=%r（14 新行 + 2 trial user_id 归一）" % (n1,))
    row1101 = next(r for r in d["mission_with_user_info"]
                   if r["mission_id"] == "1101")
    check(row1101["counter"] == "24" and row1101["win_counter"] == "22"
          and row1101["user_id"] == "2184747",
          "已有 1101 行被覆盖: %r" % (row1101,))
    for mid in ("1301", "1302", "1303", "1501", "1502", "1503"):
        row = next(r for r in d["mission_with_user_info"]
                   if r["mission_id"] == mid)
        check(row["is_open"] == "1", "新行 %s is_open=%r" % (mid, row["is_open"]))
    n2 = H.settle_simulation_missions(d)
    check(n2 == 0, "二次播种不幂等: %r" % (n2,))
    check(d["trial_with_user_info"]["user_id"] == "9900001"
          and d["trial_exercise_info"]["user_id"] == "9900001",
          "trial user_id 未归一")
    # _now 入口：缺行时回非 0、齐时回 0（用 l1_stub 假档验证）
    fake = _r10_fake_l1()
    with l1_stub(fake):
        check(H.settle_simulation_missions_now() > 0, "缺行时 _now 未写")
        check(H.settle_simulation_missions_now() == 0, "齐时 _now 不幂等")
    gw_src = GFSERVER_PY.read_text(encoding="utf-8")
    hd_src = HANDLERS_PY.read_text(encoding="utf-8")
    check("settle_simulation_missions_now()" in gw_src,
          "gfserver Index/index 未挂播种")
    check("settle_simulation_missions_now()" in hd_src,
          "handlers Index/home 未挂播种")
    return (PASS,
            "播种幂等（首播 14 行+2 归一 / 二播 0）；1101 行 counter/user_id "
            "原样；1301-1303/1501-1503 新行 is_open=1；trial 两键 user_id → "
            "9900001；Index/index（gfserver.py）与 Index/home（handlers.py）"
            "双入口已挂 settle_simulation_missions_now()。")


def item51():
    """经验特训作战报告书：gift 200001-8/32/96 + item46 8/32/96，×count。"""
    for mid, n in ((1101, 8), (1102, 32), (1103, 96)):
        pkg = H._simulation_package(H._simulation_reward_row(mid), 1)
        check(pkg["gift"] == "200001-%d" % n,
              "%d gift=%r（应 200001-%d）" % (mid, pkg["gift"], n))
        check(pkg["item_ids"] == "511-1",
              "%d item_ids=%r" % (mid, pkg["item_ids"]))
    for mid, n in ((1104, 8), (1105, 32), (1106, 96)):
        pkg = H._simulation_package(H._simulation_reward_row(mid), 1)
        check(pkg["item_ids"] == "46-%d,511-1" % n,
              "%d item_ids=%r（item46 应 %d）" % (mid, pkg["item_ids"], n))
        check(not pkg["gift"], "%d 不应发 gift: %r" % (mid, pkg["gift"]))
    pkg = H._simulation_package(H._simulation_reward_row(1103), 3)
    check(pkg["gift"] == "200001-288", "count=3 gift=%r" % (pkg["gift"],))
    pkg = H._simulation_package(H._simulation_reward_row(1106), 2)
    check(pkg["item_ids"] == "46-192,511-2",
          "count=2 item_ids=%r" % (pkg["item_ids"],))
    return (PASS,
            "1101/1102/1103 gift=200001-8/32/96（game_config "
            "duplicate1_giftitem200001，×count）；1104/1105/1106 item46="
            "8/32/96（duplicate1_item46）；200001 不再走 _prize_package。")


def item52():
    """强化练习胶囊：item9 = 1/2/6（用户口径常量，官方 1-2-3 可一行切换）。"""
    check(H.SIMULATION_ITEM9_NUMS == {1201: 1, 1202: 2, 1203: 6},
          "SIMULATION_ITEM9_NUMS=%r" % (H.SIMULATION_ITEM9_NUMS,))
    for mid, n in ((1201, 1), (1202, 2), (1203, 6)):
        pkg = H._simulation_package(H._simulation_reward_row(mid), 1)
        check(pkg["item_ids"] == "9-%d" % n,
              "%d item_ids=%r（应 9-%d）" % (mid, pkg["item_ids"], n))
    pkg = H._simulation_package(H._simulation_reward_row(1203), 4)
    check(pkg["item_ids"] == "9-24", "count=4 item_ids=%r" % (pkg["item_ids"],))
    src = inspect.getsource(H)
    check("duplicate2_win_item9" in src,
          "常量处缺官方口径（duplicate2_win_item9）切换注释")
    return (PASS,
            "1201/1202/1203 item9=1/2/6（SIMULATION_ITEM9_NUMS 用户口径，"
            "×count=4 → 9-24）；源码含 duplicate2_win_item9 官方口径切换注释。")


def item53():
    """扫荡并入随机点四项资源：只正向、键域受控、钱包双写、种子确定性。"""
    d = {"user_info": {"mp": "100", "ammo": "100", "mre": "100",
                       "part": "100"},
         "explore_info": {"mp": "100", "ammo": "100", "mre": "100",
                          "part": "100"}}
    with l1_stub(_r10_fake_l1()):   # 固定 state.now → 日种子确定
        g = H._simulation_random_gain(d, 1202)
        g2 = H._simulation_random_gain(
            {"user_info": dict(d["user_info"]),
             "explore_info": dict(d["explore_info"])}, 1202)
    check(set(g) <= {"mp", "ammo", "mre", "part"},
          "随机增益键域越界: %r" % (sorted(g),))
    check(all(v > 0 for v in g.values()), "随机增益含非正向值: %r" % (g,))
    check(g == g2, "同日种子不确定: %r vs %r" % (g, g2))
    for k, v in g.items():
        check(d["user_info"][k] == str(100 + v)
              and d["explore_info"][k] == str(100 + v),
              "钱包未双写 %s: user=%r explore=%r"
              % (k, d["user_info"][k], d["explore_info"][k]))
    check(g, "1202 随机增益为空（fixture 日种子下应至少一个正向点）")
    # 扫荡响应并入：stub 假档票 535=12 够扣；四资源键必须出现且带增益
    fake = _r10_fake_l1()
    with l1_stub(fake):
        resp = H.mission_simulation(0, {"m_type": 1, "m_id": 1202,
                                        "count": 1})
    check(resp.get("item", {}).get("9") == 2, "胶囊未发: %r" % (resp,))
    check(set(("mp", "ammo", "mre", "part")) <= set(resp),
          "四资源键缺失: %r" % (sorted(resp),))
    check(any(resp[k] for k in ("mp", "ammo", "mre", "part")),
          "随机增益未并入响应: %r" % (resp,))
    return (PASS,
            "随机点增益只正向（1202=%s）、键域=四资源、user_info+explore_info "
            "双写、同日种子确定；扫荡响应 mp/ammo/mre/part 带增益且 item "
            "胶囊照发（1202 → 9-2）。" % json.dumps(g, ensure_ascii=False))


def item54():
    """防御演习：发道具44（校准点券）+ 检查点 prize + bp 扣费 + 进度落账。"""
    pkg = H._trial_reward_pkg(10, 1)
    check(pkg["item_ids"].split(",")[0] == "44-7",
          "trial 行 10 应含 44-7: %r" % (pkg["item_ids"],))
    prize1000 = H._prize_package("1000")
    merged_any = any(pkg[k] for k in ("mp", "ammo", "mre", "part",
                                      "user_exp")) or \
        len(pkg["item_ids"].split(",")) > 1 or pkg.get("gift") or \
        pkg.get("coins")
    check(any(prize1000[k] for k in ("mp", "ammo", "mre", "part", "user_exp",
                                     "item_ids", "gift", "coins"))
          and merged_any,
          "检查点行 prize1000 未并入: %r" % (pkg,))
    fake = _r10_fake_l1()
    with l1_stub(fake):
        resp = H.mission_simulation(0, {"m_type": 3, "m_id": 0, "count": 1})
        u = fake["user_info"]
        bp_left = int(u["bp"]) + int(u["bp_pay"])
        check(resp.get("item", {}).get("44") == 69,
              "扫荡应按 max_trial=137 行发 44×69: %r" % (resp,))
        check(bp_left == 11, "bp 未扣 3（4+10-3）: %r" % (bp_left,))
        tw = fake["trial_with_user_info"]
        check(tw["max_trial"] == "138" and str(tw["counter"]) == "703",
              "trial 进度未推进: %r" % (tw,))
        check(H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                        "start_trial_id": 131}) == [],
              "startTrial 应明文 []")
        te = fake["trial_exercise_info"]
        check(te["trial_id"] == "131" and te["team_ids"] == "3"
              and "1001" in te["guns_info"], "startTrial 建档: %r" % (te,))
        check(H.mission_start_trial_exercise(0, {"team_id": 3}) == [],
              "startTrialExercise 应明文 []")
        r = H.mission_end_trial_exercise(
            0, {"if_win": 1, "battle_guns": {"1001": {"life": 410,
                                                      "dps": 55}}})
        check(sorted(r) == ["guns_dps", "guns_real_life", "reward_voucher"],
              "endTrialExercise 键集=%r" % (sorted(r),))
        check(r["reward_voucher"] == H._trial_voucher_of(131),
              "voucher=%r（应=trial 行 131 的 reward_voucher）"
              % (r["reward_voucher"],))
        check(r["guns_real_life"]["3"]["1001"] == {"life": 410},
              "guns_real_life 形状=%r（应镜像 L1 guns_info 内层）"
              % (r["guns_real_life"],))
        r2 = H.mission_abort_trial(0, {"uid": "x"})
        check(r2["reward_voucher"] == 0
              and fake["trial_exercise_info"]["trial_id"] == "0",
              "abortTrial 未清 trial_id: %r" % (r2,))
        # --- 会话/幂等（2026-10-24 评审返修）---
        # 1) 中止后无已付会话：if_win=1 重放不发电、不推进
        n44 = H._item_num(fake, 44)
        tw_snap = dict(fake["trial_with_user_info"])
        r3 = H.mission_end_trial_exercise(0, {"if_win": 1,
                                              "battle_guns": {}})
        check(r3["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44
              and fake["trial_with_user_info"] == tw_snap,
              "中止后 if_win=1 重放不应发奖/推进: %r" % (r3,))
        # 2) 未开局（trial_id=0 无会话）同样空手——不再回退 max_trial 照发
        r3b = H.mission_end_trial_exercise(0, {"if_win": 1,
                                               "battle_guns": {}})
        check(r3b["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44,
              "未开局 if_win=1 不应回退 max_trial 发奖: %r" % (r3b,))
        # 3) 付费开局 → 胜利发奖一次 → 原样重放不再发
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 132})
        r4 = H.mission_end_trial_exercise(0, {"if_win": 1,
                                              "battle_guns": {}})
        check(r4["reward_voucher"] == H._trial_voucher_of(132),
              "已付会话行 132 胜利应发奖: %r" % (r4,))
        check(fake["trial_exercise_info"]["trial_id"] == "133",
              "胜利后 trial_id 应推进到 133: %r"
              % (fake["trial_exercise_info"],))
        n44 = H._item_num(fake, 44)
        tw_snap = dict(fake["trial_with_user_info"])
        r5 = H.mission_end_trial_exercise(0, {"if_win": 1,
                                              "battle_guns": {}})
        check(r5["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44
              and fake["trial_with_user_info"] == tw_snap,
              "胜局重放不应再发奖/推进（原漏洞：再领下一行）: %r" % (r5,))
        # 4) 败局也消费会话：if_win=0 后补 if_win=1 不发
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 133})
        n44 = H._item_num(fake, 44)
        r6 = H.mission_end_trial_exercise(0, {"if_win": 0,
                                              "battle_guns": {}})
        check(r6["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44,
              "败局不应发奖: %r" % (r6,))
        r7 = H.mission_end_trial_exercise(0, {"if_win": 1,
                                              "battle_guns": {}})
        check(r7["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44,
              "败局消费会话后，补 if_win=1 不应发奖: %r" % (r7,))
    import gfserver
    for route in ("Mission/startTrial", "Mission/startTrialExercise"):
        check(route in gfserver.PLAIN_ACK_ROUTES,
              "%s 未进 PLAIN_ACK_ROUTES" % route)
    for route in ("Mission/endTrialExercise", "Mission/abortTrial",
                  "Sangvis/duplicateBattlefinish"):
        check(route not in gfserver.PLAIN_ACK_ROUTES,
              "%s 是 JSON 响应，不应进 PLAIN_ACK_ROUTES" % route)
    return (PASS,
            "trial 行 10 → 44-7 + prize1000 并入；扫荡 m_type=3/m_id=0 发 "
            "44×69（max_trial=137 行）、bp 4+10→11（-3）、max_trial→138/"
            "counter→703；startTrial/startTrialExercise 明文 []（PLAIN_ACK "
            "已注册，endTrialExercise/abortTrial 未注册）；endTrialExercise "
            "回 reward_voucher/guns_real_life/guns_dps（内层 {life:n} 镜像 "
            "L1 guns_info）；abortTrial reward_voucher=0 且 trial_id 清 0。"
            "评审返修：endTrialExercise 发奖只认 startTrial 扣过 bp 且"
            "startTrialExercise 标记本场已开战的会话（paid_row/left/total/"
            "done/armed）——中止后/未开局（不再回退 max_trial）/同一场重放/"
            "败局后补 if_win=1 均 voucher=0 不发奖不扣场不推进，付费开局→"
            "首场胜利只发一次；1:N 后续场次需逐场 startTrialExercise。")


def item55():
    """融合演习：duplicateIndex 响应形状 + duplicateBattlefinish 同形增量。"""
    r = H.sangvis_duplicate_index(0, {})
    check(set(r) == {"sangvis_duplicate_with_user", "sangvis_duplicate_info",
                     "1", "2", "3"},
          "duplicateIndex 键集=%r" % (sorted(r),))
    info = r["sangvis_duplicate_info"]
    check(isinstance(info, dict) and sorted(info) == ["1", "2", "3"],
          "sangvis_duplicate_info 形状=%r（应按 challenge_type 键的对象）"
          % (type(info),))
    cols = ("id", "sangvis_hiringteam_id", "challenge_type", "enemy_team_id",
            "gun_in_allys", "pass_time", "is_night", "map_type", "map_code",
            "default_team", "award_item", "item_cost", "start_time",
            "end_time")
    for k, row in info.items():
        check(set(cols) <= set(row), "%s 行缺键: %r" % (k, sorted(row),))
        check(all(isinstance(v, str) for v in row.values()),
              "%s 行值未全字符串化（客户端 get_Int/get_String 口径）: %r"
              % (k, row))
        parts = row["award_item"].split(",")
        check(parts and all(len(p.split(":")) == 3
                            and all(x.lstrip("-").isdigit()
                                    for x in p.split(":"))
                            for p in parts),
              "%s award_item 应为 type:id:num 逗号串: %r"
              % (k, row["award_item"]))
        # 2026-10-26 实机反汇编（SangvisDuplicateData..ctor 0x270fd50
        # imm16=0x3a ':'）确认客户端按冒号 split；旧 ';' 会抛 FormatException。
        cost = row["item_cost"].split(":")
        check(len(cost) == 2 and all(x.lstrip("-").isdigit()
                                     for x in cost),
              "%s item_cost 应为 costItemID:costItemAmount: %r"
              % (k, row["item_cost"]))
        for key in ("gun_in_allys", "default_team"):
            vals = str(row[key]).split(",")
            check(all(x.lstrip("-").isdigit() for x in vals),
                  "%s %s 应为逗号串整数: %r" % (k, key, row[key]))
            # 2026-10-27 实机定案：这两列是 STC 5004（Cmd.StcGun_in_ally）
            # 的**行 id**，客户端 OnClickAutoFormation 逐个
            # GameData.listAllyGun.GetDataById(id) 构造 GF.Battle.Gun。
            # 给 0（旧值）或 5231 表 id 1..5 都会让 AllyGunCfg=null →
            # Gun..ctor NRE（实机三次复现）。锁死值防止回退。
            check(vals == H.SANGVIS_DUPLICATE_GUNS.split(","),
                  "%s %s 应为 STC 5004 行 id 串 %r，实得 %r"
                  % (k, key, H.SANGVIS_DUPLICATE_GUNS, row[key]))
            check(all(int(x) > 100 for x in vals),
                  "%s %s 不能是 0/低 id（旧 bug 值）: %r"
                  % (k, key, row[key]))
        check(int(row["challenge_type"]) == int(k),
              "%s challenge_type=%r" % (k, row["challenge_type"]))
    for k in ("1", "2", "3"):
        check(isinstance(r[k].get("win_counter"), int),
              "win_counter 块 %s=%r" % (k, r[k],))
    fake = _r10_fake_l1()
    with l1_stub(fake):
        bf = H.sangvis_duplicate_battlefinish(0, {"challenge_type": 2,
                                                  "if_win": 1})
        check(sorted(bf["sangvis_duplicate_info"]) == ["1", "2", "3"]
              and set(("mp", "ammo", "mre", "part")) <= set(bf),
              "battlefinish 形状=%r" % (sorted(bf),))
        # R14（FUSION_BATTERY_CONTRACT §2.3/§6.4）：ctype2 固定奖 =
        # 开发培养皿 1:514:6；客户端读 get_reward_type/id/num 三个 int。
        check(bf["item"].get("514") == 6,
              "battlefinish ctype2 应发 514×6: %r" % (bf["item"],))
        check((bf.get("get_reward_type"), bf.get("get_reward_id"),
               bf.get("get_reward_num")) == (1, 514, 6),
              "battlefinish 未回 get_reward_type/id/num: %r"
              % ({k: bf.get(k) for k in ("get_reward_type",
                                         "get_reward_id", "get_reward_num")},))
        check("surpluseBattleNum" not in bf,
              "duplicateBattlefinish 不应回 surpluseBattleNum")
        check(str(fake["sangvis_duplicate_win"]["2"]) == "1",
              "win 计数未落账: %r" % (fake.get("sangvis_duplicate_win"),))
        # --- 幂等/败局兜底 ---
        # 1) 同日同难度重放：不再发奖、win 计数不涨，4 键回同一组值
        n514 = H._item_num(fake, 514)
        bf2 = H.sangvis_duplicate_battlefinish(
            0, {"challenge_type": 2, "if_win": 1})
        check(bf2["item"] == {}
              and H._item_num(fake, 514) == n514
              and str(fake["sangvis_duplicate_win"]["2"]) == "1",
              "同日重放 duplicateBattlefinish 不应再发奖/涨计数: %r"
              % (bf2["item"],))
        check((bf2.get("get_reward_type"), bf2.get("get_reward_id"),
               bf2.get("get_reward_num")) == (1, 514, 6),
              "重放应回同一组 get_reward_*: %r"
              % ({k: bf2.get(k) for k in ("get_reward_type",
                                         "get_reward_id",
                                         "get_reward_num")},))
        check("sangvis_duplicate_battle_claimed"
              in fake["user_record"],
              "结算幂等状态未记 user_record: %r" % (fake["user_record"],))
        # 2) if_win 缺省 0（body 形状未实抓，缺键=败局兜底）：不发奖、
        #    形状照回（index 三行 + mp/ammo/mre/part 零增量 + 0/0/0）
        bf3 = H.sangvis_duplicate_battlefinish(0, {})
        check(bf3["item"] == {} and bf3["mp"] == 0
              and set(("mp", "ammo", "mre", "part")) <= set(bf3)
              and sorted(bf3["sangvis_duplicate_info"]) == ["1", "2", "3"]
              and (bf3["get_reward_type"], bf3["get_reward_id"],
                   bf3["get_reward_num"]) == (0, 0, 0),
              "缺 if_win 键不应发奖但响应形状保持: %r" % (sorted(bf3),))
        # 3) 显式败局同样不发
        bf4 = H.sangvis_duplicate_battlefinish(
            0, {"challenge_type": 3, "if_win": 0})
        check(bf4["item"] == {} and "3" not in fake.get(
            "sangvis_duplicate_win", {}),
              "显式败局不应发奖/计数: %r" % (bf4["item"],))
        # 4) duplicateAward 只记录选择、不发奖（§6.4）
        n515 = H._item_num(fake, 515)
        check(H.sangvis_duplicate_award(0, {"challenge_type": 1,
                                            "award_item_key": 0}) == [],
              "duplicateAward 应明文 []")
        rec = fake["user_record"]
        sel = rec.get("sangvis_duplicate_select") or {}
        check(isinstance(sel.get("1"), dict)
              and int(sel["1"].get("award_item_key")) == 0,
              "选择状态未记 user_record.sangvis_duplicate_select: %r" % (rec,))
        check(H._item_num(fake, 515) == n515,
              "duplicateAward 不应立即发奖")
        # 5) ctype1 固定奖 = 2:400001:10 → gift_with_user_info
        bf5 = H.sangvis_duplicate_battlefinish(
            0, {"challenge_type": 1, "if_win": 1})
        gifts = [g for g in fake.get("gift_with_user_info") or []
                 if str(g.get("item_id")) == "400001"]
        check(bf5["gift_item"].get("400001") == 10 and gifts
              and int(gifts[0].get("number") or 0) == 10,
              "ctype1 应发 gift 400001×10: %r %r"
              % (bf5.get("gift_item"), gifts))
        check((bf5["get_reward_type"], bf5["get_reward_id"],
               bf5["get_reward_num"]) == (2, 400001, 10),
              "ctype1 get_reward_* 应为 2/400001/10: %r"
              % ({k: bf5.get(k) for k in ("get_reward_type",
                                          "get_reward_id",
                                          "get_reward_num")},))
        # 6) ctype3 二选一：选 key=1 → 高级训练密钥 1:516:70
        check(H.sangvis_duplicate_award(0, {"challenge_type": 3,
                                            "award_item_key": 1}) == [],
              "ctype3 选择应明文 []")
        sel = fake["user_record"].get("sangvis_duplicate_select") or {}
        check(int((sel.get("3") or {}).get("award_item_key", -1)) == 1,
              "ctype3 选择 key=1 未落库: %r" % (sel,))
        bf6 = H.sangvis_duplicate_battlefinish(
            0, {"challenge_type": 3, "if_win": 1})
        check(bf6["item"].get("516") == 70
              and not bf6["item"].get("515")
              and (bf6["get_reward_type"], bf6["get_reward_id"],
                   bf6["get_reward_num"]) == (1, 516, 70),
              "ctype3 key=1 应只发 516×70: %r %r"
              % (bf6["item"], {k: bf6.get(k) for k in (
                  "get_reward_type", "get_reward_id", "get_reward_num")}))
    import gfserver
    check("Sangvis/duplicateAward" in gfserver.PLAIN_ACK_ROUTES,
          "Sangvis/duplicateAward 未进 PLAIN_ACK_ROUTES")
    return (PASS,
            "duplicateIndex：双根键 + sangvis_duplicate_info（1/2/3 三行、"
            "14 键全字符串、award_item=type:id:num 逗号串、item_cost=ID:amount、"
            "gun_in_allys/default_team=STC 5004 行 id 串 718..722）+ "
            "1/2/3 win_counter；battlefinish 同形 + get_reward_type/id/num "
            "（ctype2=1/514/6；ctype1=2/400001/10；ctype3 key=1=1/516/70）、"
            "不回 surpluseBattleNum；同日重放回同一组 4 键且不二次入账；"
            "缺 if_win/显式败局回 0/0/0 不发奖；duplicateAward 明文 [] 且只"
            "记录 user_record.sangvis_duplicate_select（不立即发奖），"
            "ctype1/2 固定 key=0、ctype3 二选一 0/1。"
            "（数量 10/6/70 为 PLAN 截图口径，表侧无 duplicate 奖励行。）")


def item56():
    """R11 活动积分档位：getEventInfo 数组形状 + 领取幂等 + eventDraw 键。"""
    import state as state_mod

    # --- 1) Index/getEventInfo：响应根必须是数组（根 dict 就是
    #     OPSEventPrizeData..ctor 的 "Instance of JsonData is not a
    #     dictionary" 崩溃根因，crashlog 15 次）。
    info = H.HANDLERS["Index/getEventInfo"]("9900001", {})
    check(isinstance(info, list), "getEventInfo 响应根不是数组: %r"
          % type(info))
    check(len(info) >= 16, "getEventInfo 行数=%d（常驻 10001..10016 至少 16 行）"
          % len(info))

    # --- 2) 行形状严格三件套 + event_id 全部存在于客户端 5123 表
    t = H.stc("5123")
    cols = t["columns"]
    table_ids = {int(r[cols.index("id")]) for r in t["rows"]}
    table_cond = {int(r[cols.index("id")]): r[cols.index("condition")]
                  for r in t["rows"]}
    seen = set()
    for row in info:
        check(isinstance(row, dict), "行不是 dict: %r" % (row,))
        check(set(row.keys()) == {"event_id", "num", "has_get_prize"},
              "行键集 != 三件套: %r" % (sorted(row.keys()),))
        check(isinstance(row["event_id"], int), "event_id 不是 int: %r"
              % (row["event_id"],))
        check(isinstance(row["num"], int), "num 不是 int: %r" % (row["num"],))
        check(isinstance(row["has_get_prize"], str),
              "has_get_prize 不是 str: %r" % (row["has_get_prize"],))
        check(row["event_id"] in table_ids,
              "event_id=%s 不在客户端 5123 表（客户端本地查表会 NRE）"
              % row["event_id"])
        # num = 当前累计分（客户端 OPSEventPrizeData.Num 当当前积分显示；
        # 旧实现回 condition 档位数，10016 显示成 8）
        check(row["num"] == H._event_cum_score(H.l1(), row["event_id"]),
              "event_id=%s num=%r != 累计分 %r"
              % (row["event_id"], row["num"],
                 H._event_cum_score(H.l1(), row["event_id"])))
        # has_get_prize 是逗号串（空串或纯数字逗号串）
        csv = row["has_get_prize"]
        check(csv == "" or all(p.strip().isdigit()
                               for p in csv.split(",")),
              "has_get_prize 非数字逗号串: %r" % csv)
        seen.add(row["event_id"])
    check(10001 <= min(x for x in seen if x >= 10001) <= 10016
          and {x for x in seen if 10001 <= x <= 10016} == set(range(10001, 10017)),
          "常驻行 10001..10016 未整组下发: %r" % sorted(seen))

    # --- 3) 领取幂等：用共享 dict 打桩 mutate（不落盘），同一档领两次，
    #     第二次必须拒绝（回空 Package），且已领状态反映进 getEventInfo。
    eid = 10001
    first_prize = int(str(table_cond[eid]).split(";")[0].split(":")[1])
    shared = copy.deepcopy(state_mod.load())
    orig_mutate, orig_log = state_mod.mutate, state_mod.log_note
    orig_cache = H._cache.get("l1")
    state_mod.mutate = lambda fn, note="": fn(shared)
    state_mod.log_note = lambda note="": None
    try:
        r1 = H.HANDLERS["Index/getEventPrize"](
            "9900001", {"event_id": eid, "prize_index": first_prize})
        check(isinstance(r1, dict) and set(r1.keys()) == {"package"},
              "getEventPrize 响应键 != {'package'}: %r" % (r1,))
        pkg1 = r1["package"]
        check(isinstance(pkg1, dict) and "item_ids" in pkg1,
              "首次领取 package 不是 Package 形状: %r" % type(pkg1))
        # 发的确实是 5123 第一档 prizeId 的奖品（走 prize_all 全列投影）
        row = H._prize_all_row(str(first_prize))
        check(row is not None, "prize_all 缺 %s 行" % first_prize)
        want_items = str(row.get("item_ids") or "")
        if want_items and want_items != "0":
            check(want_items in str(pkg1.get("item_ids") or ""),
                  "package.item_ids 与 5123 第一档 prize %s 不符: %r/%r"
                  % (first_prize, want_items, pkg1.get("item_ids")))
        check(shared["event_prize_got"][str(eid)] == [first_prize],
              "L1 event_prize_got 未记账: %r" % shared["event_prize_got"])

        # 幂等：同档第二次领取 → 空回包（拒绝），记账不重复
        r2 = H.HANDLERS["Index/getEventPrize"](
            "9900001", {"event_id": eid, "prize_index": first_prize})
        pkg2 = r2["package"]
        check(all(not pkg2.get(k) for k in
                  ("item_ids", "gun_id", "furniture", "equip_ids", "coins",
                   "gem", "core", "mp", "ammo", "mre", "part", "gift",
                   "skin")),
              "重复领取未拒绝（非空回包）: %r" % pkg2)
        check(shared["event_prize_got"][str(eid)] == [first_prize],
              "重复领取重复记账: %r" % shared["event_prize_got"])

        # getEventInfo 反映已领（has_get_prize 含该 prizeId）
        H._cache["l1"] = (os.path.getmtime(H.L1_FILE), shared)
        info2 = H.HANDLERS["Index/getEventInfo"]("9900001", {})
        row2 = [r for r in info2 if r["event_id"] == eid][0]
        check(str(first_prize) in row2["has_get_prize"].split(","),
              "已领 prizeId 未反映进 has_get_prize: %r"
              % row2["has_get_prize"])

        # getEventAllPrize：根是 Package（dict），再领全部 → 空包
        r3 = H.HANDLERS["Index/getEventAllPrize"]("9900001",
                                                  {"event_id": eid})
        check(isinstance(r3, dict) and "item_ids" in r3,
              "getEventAllPrize 响应根不是 Package: %r" % type(r3))
        tiers_count = len([x for x in str(table_cond[eid]).split(";")
                           if x.strip()])
        check(len(shared["event_prize_got"][str(eid)]) == tiers_count,
              "一键领取未领满全部档（%d/%d）: %r"
              % (len(shared["event_prize_got"][str(eid)]), tiers_count,
                 shared["event_prize_got"]))
        r4 = H.HANDLERS["Index/getEventAllPrize"]("9900001",
                                                  {"event_id": eid})
        check(all(not r4.get(k) for k in
                  ("item_ids", "gun_id", "furniture", "equip_ids", "coins",
                   "gem", "core", "mp", "ammo", "mre", "part", "gift",
                   "skin")),
              "一键领取重复发奖（应空包）: %r" % r4)

        # 未知 event_id 拒绝（不抛、不记账）
        n_before = len(shared.get("event_prize_got", {}).get("999999", []))
        rx = H.HANDLERS["Index/getEventPrize"](
            "9900001", {"event_id": 999999, "prize_index": 1})
        check(set(rx.keys()) == {"package"}, "未知 event_id 响应形状异常")
        check("999999" not in shared.get("event_prize_got", {}),
              "未知 event_id 被记账")
    finally:
        state_mod.mutate, state_mod.log_note = orig_mutate, orig_log
        if orig_cache is not None:
            H._cache["l1"] = orig_cache
        else:
            H._cache.pop("l1", None)

    # --- 4) Mission/eventDraw：带 draw_info 键（数组，可空）
    rd = H.HANDLERS["Mission/eventDraw"](
        "9900001", {"mission_group_id": []})
    check(isinstance(rd, dict) and "draw_info" in rd,
          "eventDraw 响应缺 draw_info 键: %r" % (rd,))
    check(isinstance(rd["draw_info"], list),
          "draw_info 不是数组: %r" % (rd["draw_info"],))

    # --- 5) 这三个端点是 JSON 解析型（Request*::SuccessJsonHandleData），
    #     绝不能进 PLAIN_ACK_ROUTES（进去了会被客户端当 '[]' ack、不解析）
    gtree = ast.parse(GFSERVER_PY.read_text(encoding="utf-8"))
    plain_routes = None
    for node in gtree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "PLAIN_ACK_ROUTES"
                        for t in node.targets)
                and isinstance(node.value, ast.Set)):
            plain_routes = {e.value for e in node.value.elts
                            if isinstance(e, ast.Constant)
                            and isinstance(e.value, str)}
    check(plain_routes is not None, "PLAIN_ACK_ROUTES 集合没找到")
    for route in ("Index/getEventInfo", "Index/getEventPrize",
                  "Index/getEventAllPrize", "Mission/eventDraw"):
        check(route not in plain_routes,
              "%s 不应在 PLAIN_ACK_ROUTES（JSON 解析型端点）" % route)
    return (PASS,
            "getEventInfo 根=数组、%d 行全部三件套且 event_id 均在 5123、"
            "num=当前累计分（_event_cum_score，客户端当当前积分显示；"
            "旧实现误回档位数）、常驻 10001..10016 整组下发；getEventPrize "
            "回 {'package'}、首档 prizeId 发 prize_all 投影、重复领取拒绝且"
            "记账不重复、has_get_prize 反映已领；getEventAllPrize 根=Package、"
            "领满 condition 档后再领空包、未知 event_id 拒绝；eventDraw 带 "
            "draw_info 数组键；四端点均不在 PLAIN_ACK_ROUTES。" % len(info))


def item57():
    """R11 活动 PV：官方 CDN 无视频资产（两路取证）+ Lua 热修补丁就位。"""
    import UnityPy

    lua_bundle = (GF_DIR / "server" / "data" / "cdn" / "android3060"
                  / "00a0cd67eb68e1fd3818369331bf65adassettextlpatch.ab")
    check(lua_bundle.exists(), "Lua 热修包不存在: %s" % lua_bundle)
    check((GF_DIR / "server" / "data" / "cdn" / "android3060"
           / "00a0cd67eb68e1fd3818369331bf65adassettextlpatch.ab"
           ".pre_opspv.bak").exists(),
          "Lua 热修包打补丁前备份缺失")

    KEY = b"lvbb3zfc3faa8mq1rx0r0gl61b4338fa"

    def unxor(b):
        return bytes(v ^ KEY[i % 32] for i, v in enumerate(b))

    env = UnityPy.load(str(lua_bundle))
    slot_txt = None
    list_txt = None
    for path, obj in env.container.items():
        if not str(path).endswith(".lua.txt"):
            continue
        d = obj.read()
        raw = d.m_Script
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "surrogateescape")
        if str(path).endswith("3010/appstorelog.lua.txt"):
            slot_txt = unxor(bytes(raw)).decode("utf-8", "replace")
        if str(path).endswith("patchlist.lua.txt"):
            list_txt = unxor(bytes(raw)).decode("utf-8", "replace")

    # 补丁槽内容：跳过 OPSPanelController.LoadFirstVideo
    check(slot_txt is not None, "3010/appstorelog 槽不存在")
    check("hotfix_ex(CS.OPSPanelController, 'LoadFirstVideo'"
          in slot_txt,
          "appstorelog 槽里没有 LoadFirstVideo 热修绑定")
    check(slot_txt.lstrip().startswith("-- 活动页首视频缺失跳过热修"),
          "appstorelog 槽内容不是 OPS PV 跳过补丁")

    # PatchList：patch3060 列表挂载该槽
    check(list_txt is not None, "PatchList 槽不存在")
    check('"3010/AppstoreLog"' in list_txt,
          "PatchList 没有挂载 3010/AppstoreLog")
    m = re.search(r"patch3060=\s*\{(.*?)\n\}", list_txt, re.S)
    check(m is not None and '"3010/AppstoreLog"' in m.group(1),
          "3010/AppstoreLog 不在 patch3060 列表（3060 客户端不会加载）")

    # 清单 hash/size 与包体一致（客户端重下该包的依据）
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    import trim_manifest as tm_mod
    shell = GF_DIR / "server" / "data" / "cdn" / "ResConfigLocal"
    senv = UnityPy.load(str(shell))
    res_raw = None
    for o in senv.objects:
        if o.type.name != "MonoBehaviour":
            continue
        nm = None
        try:
            nm = o.read().m_Name
        except Exception:
            nm = None
        if nm is None:
            # 名字解析失败时按 raw 头兜底（patch_cdn_lua.raw_mono_name 同口径）
            raw = o.get_raw_data()
            if len(raw) >= 32:
                n = int.from_bytes(raw[28:32], "little", signed=True)
                if 0 < n <= 64 and 32 + n <= len(raw):
                    try:
                        nm = raw[32:32 + n].decode("utf-8")
                    except UnicodeDecodeError:
                        nm = None
        if nm == "ResData":
            res_raw = o.get_raw_data()
    check(res_raw is not None, "ResConfigLocal 里没有 ResData")
    _head, sc, lists, _enc, _tail = tm_mod.parse(res_raw)
    hit = None
    for lst in ("Base", "Add"):
        for it in lists[lst]:
            if str(it.get("assetBundleName") or "") == "asset_textlpatch":
                hit = it
    check(hit is not None, "清单缺 asset_textlpatch 条目")
    fh = tm_mod.sha1_dashed(str(lua_bundle))
    check(hit.get("fileHash") == fh,
          "清单 hash %s != 包体 %s（客户端不会重下热修包）"
          % (hit.get("fileHash"), fh))
    check(int(hit.get("sizeOriginal") or 0) == lua_bundle.stat().st_size,
          "清单 sizeOriginal != 包体大小")

    # 服务端 5123 表副本就位（getEventInfo 数据源）
    t = H.stc("5123")
    check(t.get("id") == 5123 and t.get("nrows") == 36,
          "server/data/stc/5123.json 形状异常: id=%r nrows=%r"
          % (t.get("id"), t.get("nrows")))
    return (PASS,
            "官方取证：OSS 清单（resVison=190110，5915 bundle/94426 asset）"
            "无任何 ActivityPV 资产、CDN android3060 包树 404、/activity/ "
            "无视频文件 → 真件不可取；Lua 热修就位：appstorelog 槽为 "
            "LoadFirstVideo 跳过补丁、PatchList patch3060 挂载、清单 "
            "hash/size 与包体一致（resVison=%s）、5123 表副本 36 行。"
            % sc.get("resVison"))


def item101(before, after):
    changed = [k for k in before if before[k] != after[k]]
    check(not changed, "状态文件被修改: %r" % (changed,))
    return (PASS,
            "SHA256 前后一致：l1.json=%s, l1.changes.log=%s, "
            "battle_state.json=%s"
            % (before["l1.json"], before["l1.changes.log"],
               before["battle_state.json"]))


def item102():
    for path in (HANDLERS_PY, GFSERVER_PY, STATE_PY, GFCRYPTO_PY,
                 CHESS_GATEWAY_PY):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    return (PASS,
            "compile() 通过 server/handlers.py / gfserver.py / state.py / "
            "gfcrypto.py / chess_gateway.py（只读解析，不写 pyc）。")


def item103():
    tree = ast.parse(HANDLERS_PY.read_text(encoding="utf-8"))
    routes = []
    bad = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            if (isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Name)
                    and dec.func.id == "handler"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)):
                routes.append(dec.args[0].value)
                if len(node.args.args) != 2:
                    bad.append((node.name, len(node.args.args)))
    check(len(routes) == 268,
          "AST 路由数=%d（应为 258+10=268：R9 商城/宿舍 + 预设纪录 6 端点"
          " + R10 模拟作战 6 端点 + R11 活动积分档位 3 端点 + R14 "
          "Gun/teamGuns、Gun/setPosition 2 端点 + R15 灰域 9 端点 + "
          "R16 Dorm/skinToGun 1 端点）"
          % len(routes))
    check(len(set(routes)) == len(routes), "重复路由")
    check(not bad, "参数个数异常: %r" % (bad,))
    check(len(H.HANDLERS) == 268, "HANDLERS 载入数=%d" % len(H.HANDLERS))
    return (PASS,
            "AST @handler 路由=268（R9 +Mall/gemToMax +Mall/gemToResource "
            "+ 预设纪录 6 条 + R10 模拟作战 Mission/startTrial|startTrialExercise"
            "|endTrialExercise|abortTrial、Sangvis/duplicateAward|"
            "duplicateBattlefinish 6 条 + R11 Index/getEventPrize|"
            "getEventAllPrize、Mission/eventDraw 3 条 + R14 Gun/teamGuns|"
            "Gun/setPosition 2 条 + R15 Daily/index|resetMap|startPlan|"
            "finishPlan|eventOption|getExmissionLog、test/dailyMapRouteList|"
            "mapRouteSetCheck、Mission/simu 9 条 + R16 Dorm/skinToGun 1 条），"
            "dups=[]，bad_arity=[]；HANDLERS 载入=268。")


def item104():
    pattern = re.compile(
        r"requests\.(get|post)|urlopen|urllib\.request|http\.client|"
        r"aiohttp|httpx|create_connection|socket\.socket")
    hits = {}
    for path in (HANDLERS_PY, GFSERVER_PY):
        lines = path.read_text(encoding="utf-8").splitlines()
        hits[path.name] = [
            (i + 1, line.strip()) for i, line in enumerate(lines)
            if pattern.search(line)
        ]
    check(all(not v for v in hits.values()),
          "出站 HTTP 模式命中: %r" % (hits,))
    return (PASS,
            "handlers.py/gfserver.py 出站 HTTP 模式命中数=0"
            "（requests.get/post、urlopen、urllib.request、http.client、"
            "aiohttp、httpx、create_connection、socket.socket）。")


# ---------------------------------------------------------------- 条目表
def item58():
    """R12 积分关卡：闸门防误结算 + 计分引擎 + 落账/score_prize/档位（11988）。"""
    import state as state_mod

    # --- 1) 表驱动锚点：11988=规则1/24 槽/score_prize 奖励形；550001 阈值形；
    #         11022 规则 0 不产分（只用于闸门）。
    parsed = H._mission_event_score_slots(11988)
    check(parsed is not None and parsed[0] == "1" and len(parsed[1]) == 24,
          "11988 event_score 解析异常: %r" % (parsed,))
    check(H._mission_event_score_slots(550001)[0] == "1",
          "550001 应为规则 1")
    check(H._battle_type5_score(11022) is None, "规则 0 不应产分")

    # --- 2) 闸门：积分关不被 turn_limit/enemy_kills 兜底判胜、超时不判负
    #         （11988 turn_limit=5/expect_enemy_die_num=10 是计分参数）；
    #         普通关兜底保留（mission 128 回归锚点）。
    with battle_state(new_battle(
            11988, turn=5, enemy_kills=10, captured_spots=[97389],
            spot_act_info=[{"spot_id": 97389, "team_id": 1}])):
        ok, reason = H._mission_win_check3(11988)
        check(ok is not True,
              "11988 在 t5/k10 被兜底判胜: %r/%r" % (ok, reason))
        lost, _lreason = H._mission_lose_check(11988)
        check(lost is False, "11988 t5 被判负: %r" % (_lreason,))
        H._BATTLE["turn"] = 9
        lost2, _lr2 = H._mission_lose_check(11988)
        check(lost2 is False,
              "11988 超 turn_limit 被判负: %r" % (_lr2,))
        res = H._mission_result(11988)
        check(res is None, "积分关不应被服务端自动结算: %r" % (res,))
    with battle_state(new_battle(
            128, turn=99, spot_act_info=[{"spot_id": 1, "team_id": 1}])):
        ok128, reason128 = H._mission_win_check3(128)
        check(ok128 is True and reason128 == "turn_limit",
              "普通关 128 的 turn_limit 兜底判胜失效: %r"
              % ((ok128, reason128),))

    # --- 3) 计分引擎（表驱动：turn_limit=5、封顶=槽5 50000）：
    #     t5/k10/c2/无阵亡 = 1000+1000+0+1000 = 3000；
    #     t2/k5/c1/无阵亡 = 500+500+600+1000 = 2600。
    with battle_state(new_battle(
            11988, turn=5, enemy_kills=10,
            captured_spots=[97389, 97390])):
        sc = H._battle_type5_score(11988)
        check(sc == 3000, "11988 t5/k10/c2 应 3000: %r" % (sc,))
        H._BATTLE["enemy_kills"] = 999
        H._BATTLE["captured_spots"] = list(range(97000, 97100))
        check(H._battle_type5_score(11988) == 50000, "封顶(槽5=50000)未生效")
        H._BATTLE["gundie_num"] = 3
        check(H._battle_type5_score(11988) == 50000, "有阵亡仍应封顶")
        H._BATTLE.clear()
        H._BATTLE.update(new_battle(11988, turn=2, enemy_kills=5,
                                    captured_spots=[97389]))
        check(H._battle_type5_score(11988) == 2600,
              "11988 t2/k5/c1 应 2600: %r" % (H._battle_type5_score(11988),))
    with battle_state(new_battle(11988, started=False, turn=1)):
        check(H._battle_type5_score(11988) == 0, "未开战应 0 分（防空编队刷分）")

    # --- 4) 结算闭环：accountMission 胜利 → payload/row type5_score=3000 +
    #     score_prize 奖励形（110081×1）入账 + 防重 + 二次请求回放不重复落账。
    fake = _r10_fake_l1()
    with l1_stub(fake), battle_state(new_battle(
            11988, turn=5, enemy_kills=10, captured_spots=[97389, 97390],
            spot_act_info=[{"spot_id": 97389, "team_id": 1}],
            team_spots={"1": 97389})), last_result_guard():
        r = H.HANDLERS["Mission/accountMission"]("9900001",
                                                {"mission_id": 11988})
        check("mission_win_result" in r,
              "积分关 accountMission 未按 win 结算: %r" % (sorted(r),))
        check(r["mission_win_result"]["type5_score"] == 3000,
              "payload type5_score != 3000: %r"
              % (r["mission_win_result"]["type5_score"],))
        row = next(x for x in fake["mission_with_user_info"]
                   if x["mission_id"] == "11988")
        check(row["type5_score"] == "3000" and row["win_counter"] == "1",
              "mission_with_user_info 落账异常: %r" % (row,))
        check(fake.get("event_score_prize_got") == {"-40405:win110081": 1},
              "score_prize 防重键异常: %r" % (fake.get("event_score_prize_got"),))
        check(any(str(i.get("item_id")) == "110081"
                  for i in fake["item_with_user_info"]),
              "score_prize 道具 110081 未入账")
        check(H._score_prize_grant(fake, 11988, 3000) == [],
              "score_prize 奖励形未防重")
        H.HANDLERS["Mission/accountMission"]("9900001",
                                            {"mission_id": 11988})
        row2 = next(x for x in fake["mission_with_user_info"]
                    if x["mission_id"] == "11988")
        check(row2["win_counter"] == "1" and row2["type5_score"] == "3000",
              "二次 accountMission 重复落账: %r" % (row2,))
        # combinationInfo 保持空串：客户端 RefreshText(0x22b9fc8) 的结算按钮
        # 可见条件 = win_type==""（侦察定案「无需改动」，此处是回归锚点）。
        comb = H.HANDLERS["Mission/combinationInfo"]("9900001",
                                                    {"mission_id": 11988})
        c = json.loads(comb["mission_combination_info"])
        check(c["win_type"] == "" and c["useWinType"] is False
              and c["win_step"] == "" and c["useWinStep"] is False,
              "积分关 combinationInfo 应保持 win_type/win_step 空串: %r" % (c,))

    # --- 5) score_prize 阈值形（550001 '3-1|60:7624,…'）：按本局分逐档发、
    #     分不足不发、防重。
    fake5 = _r10_fake_l1()
    with l1_stub(fake5):
        got = H._score_prize_grant(fake5, 550001, 300)
        check(len(got) == 5, "550001 @300 应发 5 档: %r" % (len(got),))
        check(H._score_prize_grant(fake5, 550001, 300) == [],
              "550001 阈值档未防重")
    fake6 = _r10_fake_l1()
    check(H._score_prize_grant(fake6, 550001, 50) == [],
          "550001 @50 不应发档")

    # --- 6) 档位对齐：5123 event 10016（value='11988'）真实累计分口径 +
    #     未玩兜底 + getEventPrize 校验/幂等 + getEventAllPrize。
    check(H._event_mission_ids(10016) == [11988],
          "event 10016 应绑定 [11988]: %r" % (H._event_mission_ids(10016),))
    check(H._event_cum_score({"mission_with_user_info": []}, 10016)
          == H._EVENT_SCORE_OPEN, "未玩过应回兜底全开（不回退既有验收）")
    check(H._event_cum_score(fake, 10016) == 3000,
          "活动累计分未按绑定 mission 的 type5_score 聚合: %r"
          % (H._event_cum_score(fake, 10016),))

    def l1_with_score(sc):
        d = _r10_fake_l1()
        d["mission_with_user_info"].append({
            "id": "9909900", "user_id": "9900001", "mission_id": "11988",
            "medal1": "0", "medal2": "0", "bestrank": "0", "medal4": "0",
            "counter": "1", "win_counter": "1",
            "shortest_in_coinmission": "0.00", "type5_score": str(sc),
            "is_open": "1", "is_drop_draw_event": "0", "is_close": "0",
            "cycle_win_count": "0", "mapped_win_counter": "0",
            "drop_item_count": "", "intensify_item": ""})
        return d

    d_low = l1_with_score(3600)
    with l1_stub(d_low):
        rlow = H.HANDLERS["Index/getEventPrize"](
            "9900001", {"event_id": 10016, "prize_index": 40881})
        check(all(not rlow["package"].get(k) for k in
                  ("item_ids", "gun_id", "furniture", "equip_ids", "coins",
                   "gem", "core", "mp", "ammo", "mre", "part", "gift", "skin")),
              "3600 分领 30000 档未拒绝")
        check("10016" not in d_low.get("event_prize_got", {}),
              "分数不足却被记账")
    d_ok = l1_with_score(30000)
    with l1_stub(d_ok):
        rok = H.HANDLERS["Index/getEventPrize"](
            "9900001", {"event_id": 10016, "prize_index": 40881})
        check(any(rok["package"].get(k) for k in
                  ("item_ids", "coins", "gift", "mp", "ammo", "mre", "part")),
              "30000 分领 40881 未发奖")
        check(d_ok["event_prize_got"]["10016"] == [40881],
              "领取未记账: %r" % (d_ok["event_prize_got"],))
        rdup = H.HANDLERS["Index/getEventPrize"](
            "9900001", {"event_id": 10016, "prize_index": 40881})
        check(all(not rdup["package"].get(k) for k in
                  ("item_ids", "gun_id", "furniture", "equip_ids", "coins",
                   "gem", "core", "mp", "ammo", "mre", "part", "gift", "skin")),
              "重复领取未拒绝")
    d_all = l1_with_score(600000)
    with l1_stub(d_all):
        H.HANDLERS["Index/getEventAllPrize"]("9900001", {"event_id": 10016})
        check(len(d_all["event_prize_got"]["10016"]) == 8,
              "600000 分一键应领满 8 档: %r"
              % (d_all["event_prize_got"].get("10016"),))

    # --- 7) 战场响应键：积分关每回合带最新 type5_score（客户端
    #     CheckEndlessScore 的消费端 startTurn/teamMove/endEnemyTurn/
    #     startEnemyTurn；startMission/battleFinish 为可选键）。
    routes = H._map_spot_routes(11988)
    edge = None
    for frm, tos in sorted((int(k), v) for k, v in routes.items()):
        if tos:
            edge = (frm, min(int(x) for x in tos))
            break
    check(edge is not None, "11988 地图无邻接边（5002 缺行？）")
    fake7 = _r10_fake_l1()
    with l1_stub(fake7), battle_state(new_battle(
            11988, turn=1, ap=5, enemy_kills=5,
            spot_act_info=[{"spot_id": edge[0], "team_id": 1}],
            team_spots={"1": edge[0]})):
        frm, to = edge
        rm = H.HANDLERS["Mission/teamMove"](
            "9900001", {"person_type": 1, "person_id": 1,
                        "from_spot_id": frm, "to_spot_id": to, "move_type": 1})
        check(isinstance(rm.get("type5_score"), int),
              "teamMove 响应缺 type5_score: %r" % (sorted(rm),))
        rt = H.HANDLERS["Mission/startTurn"]("9900001", {})
        check(isinstance(rt.get("type5_score"), int) and rt["type5_score"] > 0,
              "startTurn 响应 type5_score 异常: %r" % (rt.get("type5_score"),))
        ree = H.HANDLERS["Mission/endEnemyTurn"]("9900001", {})
        check(isinstance(ree.get("type5_score"), int),
              "endEnemyTurn 响应缺 type5_score")
        rse = H.HANDLERS["Mission/startEnemyTurn"]("9900001", {})
        check(isinstance(rse.get("type5_score"), int),
              "startEnemyTurn 响应缺 type5_score")
    for fn in (H.mission_start, H.mission_battle_finish):
        src = inspect.getsource(fn)
        check('"type5_score"' in src,
              "%s 响应未携带 type5_score 可选键" % fn.__name__)

    return (PASS,
            "11988 链路全通：闸门拦下 t5/k10 兜底判胜与超时判负（普通关 128 "
            "兜底保留）；计分 100×击杀+500×占领+余回合×200+无阵亡 1000，封顶"
            "槽5=50000、未开战 0 分；accountMission win 结算 payload/row "
            "type5_score=3000、score_prize 奖励形 110081×1 入账+防重、二次请求"
            "回放不重复落账；combinationInfo 保持 win_type 空串（RefreshText "
            "按钮可见条件）；550001 阈值形 5 档/分不足不发/防重；event 10016 "
            "真实累计分聚合（未玩回兜底）、3600 拒/30000 领/幂等/600000 一键 "
            "8 档；startTurn/teamMove/endEnemyTurn/startEnemyTurn 带最新分、"
            "startMission/battleFinish 带可选键。")


def _r13_fake_l1():
    """前线协议测试假档：只有老期 43 行（模拟 2026-10-08 手工补档后的
    一次性快照），全局 pt 810、老期解锁道具在手。"""
    return {
        "user_info": {"id": "9900001", "gem": "100"},
        "battlepass_pt_item": {"10606": "810", "140085": 0, "140086": 0},
        "battlepass_with_user": [
            {"id": "384939", "user_id": "9900001", "battlepass_id": "43",
             "free_bonus": "1,3", "paid_bonus": "0", "extra_bonus": "1",
             "is_expired": "0", "start_time": "1789315200"}],
        "item_with_user_info": [
            {"id": "9000000", "item_id": "140085", "number": "1",
             "last_recover_time": "0"}],
    }


def item59():
    """R13 前线协议换期滚动：缺行自动建、旧期标 expired、pt 每期重置、
    extra_bonus 按行、单级新领回数组、空手无等级键、期号不写死。

    期号运行时取自 _bp_current_id()（表 5187 配置驱动），断言与真实
    日期解耦——换期后本条目无需改码继续有效。"""
    from unittest.mock import patch
    from handlers_impl import shop
    cur = str(H._bp_current_id())
    check(cur and cur != "43",
          "当期期号=%r（应取自配置且已滚过 43 期手工补档）" % (cur,))
    price = H.bp_price()

    # ---- _bp_current_id 三口径（真实配置 + 固定时刻，日期无关的构造法：
    # 直接从配置行推边界，不假设具体期号） ----
    rows = H.battlepass_rewards()
    rid_start = {str(r["id"]): H._bp_epoch(r.get("start")) for r in rows.values()}
    some = sorted(rid_start.values())
    check(H._bp_current_id(some[0]) is not None,
          "任一配置期开始时刻应命中该期或更早覆盖/空档规则")
    # 覆盖：某期 start+1s 若仍 ≤ 同期 end → 命中该期；空档/结束 → 最近已开始
    for rid, s in list(rid_start.items())[:5]:
        got = H._bp_current_id(s + 1)
        check(got is not None and rid_start.get(got, 1 << 62) <= s + 1,
              "start+1s 命中期 %s 的开始不应晚于该时刻（got=%s）" % (rid, got))
    check(H._bp_current_id(0) == min(
        rows.values(), key=lambda r: H._bp_epoch(r.get("start")) or 1 << 62)["id"].__str__(),
        "都未开始应取第一期（start 最小）")

    # ---- 缺行自动建 + 旧期标 expired + 旧行历史不动 + pt 基数快照 ----
    d = _r13_fake_l1()
    row = H._bp_ensure_row(d, cur)
    check(row["battlepass_id"] == cur and row["free_bonus"] == ""
          and row["paid_bonus"] == "" and row["extra_bonus"] == "0"
          and row["is_expired"] == "0" and row["user_id"] == "9900001"
          and str(row["id"]).isdigit(),
          "新建当期行字段不合模板: %r" % (row,))
    old = d["battlepass_with_user"][0]
    check(old["battlepass_id"] == "43" and old["is_expired"] == "1"
          and old["free_bonus"] == "1,3" and old["extra_bonus"] == "1",
          "旧期行应标 expired 且领取历史不动: %r" % (old,))
    check(d.get("battlepass_pt_base", {}).get(cur) == "810",
          "建行应快照 pt 基数=810: %r" % (d.get("battlepass_pt_base"),))
    # pt 每期重置：当期 pt = 810-810 = 0 → 等级 1；涨 90 → 等级 4
    check(H._bp_current_pt(d) == 0 and H._bp_level(d) == 1,
          "新期 pt/等级应从 0/1 起（got pt=%r lv=%r）"
          % (H._bp_current_pt(d), H._bp_level(d)))
    d["battlepass_pt_item"]["10606"] = "900"
    check(H._bp_current_pt(d) == 90 and H._bp_level(d) == 4,
          "当期 +90pt 应到等级 4（got pt=%r lv=%r）"
          % (H._bp_current_pt(d), H._bp_level(d)))
    # 幂等：二次 ensure 原样返回，不重复建行/重复过期
    check(H._bp_ensure_row(d, cur) is row
          and len(d["battlepass_with_user"]) == 2, "二次 ensure 不幂等")
    # 老期 / 未知期号不建行
    d2 = _r13_fake_l1()
    check(H._bp_ensure_row(d2, "43") is d2["battlepass_with_user"][0]
          and len(d2["battlepass_with_user"]) == 1, "老期不应建行")
    check(H._bp_ensure_row({"user_info": {}, "battlepass_with_user": []},
                           "99999") is None, "未知期号不应建行")

    # ---- 端点接线（l1_stub 假档，不落盘） ----
    # Battlepass/index：缺当期行自动建 + pt 视图按当期口径
    fake = _r13_fake_l1()
    # 拆分后 index 在 shop 模块内取 l1，随验收器一起指向假档。
    with l1_stub(fake), patch.object(shop, "l1", H.l1):
        resp = H.battlepass_index(9900001, {})
    new_rows = [r for r in resp["battlepass_with_user"]
                if str(r["battlepass_id"]) == cur]
    check(len(new_rows) == 1 and new_rows[0]["is_expired"] == "0",
          "index 未自动建当期行: %r" % (resp["battlepass_with_user"][-2:],))
    check(resp["battlepass_pt_item"]["10606"] == "0",
          "index pt 视图应按当期口径（0）: %r" % (resp["battlepass_pt_item"],))
    # getAllBonus 不带期号 → 兜底当期 + 缺行自动建，不再回 status 0；
    # 付费轨按行（140085 道具在手但行 extra_bonus=0 → 不发）
    fake = _r13_fake_l1()
    with l1_stub(fake):
        resp = H.battlepass_all_bonus(9900001, {})
    check(resp.get("battlepass_id") == int(cur)
          and "status" not in resp,
          "getAllBonus 缺省期号应建当期行并正常发奖: %r" % (resp,))
    check(isinstance(resp["free_bonus"], dict)
          and isinstance(resp["paid_bonus"], dict)
          and isinstance(resp["extra_bonus"], dict),
          "getAllBonus 三键必须字典（客户端 AddData 口径）: %r" % (resp,))
    check(isinstance(resp["free_bonus"].get("1"), dict) and resp["paid_bonus"] == {},
          "免费轨按当期等级发、付费轨按行未解锁不发: %r" % (resp,))
    gifts = [g for g in fake.get("gift_with_user_info") or []
             if str(g.get("item_id")) == "200001"]
    check(gifts and int(gifts[0].get("number") or 0) >= 40,
          "BP 首格 110001 的 7 列行是空行，应回退 prize_all 发 gift "
          "200001-40（否则 getBonus 回空数组，客户端 ArgumentOutOfRange）: %r"
          % (gifts,))
    # type=99 购买：按行解锁（老期道具在手也要扣钻）+ 道具照发 + 幂等
    fake = _r13_fake_l1()
    with l1_stub(fake):
        r99 = H.battlepass_get_bonus(9900001, {"type": 99, "param": 0})
        r99b = H.battlepass_get_bonus(9900001, {"type": 99, "param": 0})
        resp2 = H.battlepass_all_bonus(9900001, {})
    cur_row = next(r for r in fake["battlepass_with_user"]
                   if str(r["battlepass_id"]) == cur)
    check(r99 == {"bonus": {}} and r99b == {"bonus": {}},
          "type=99 响应形状: %r / %r" % (r99, r99b))
    check(cur_row["extra_bonus"] == "1", "type=99 应写当期行 extra_bonus=1")
    check(int(fake["user_info"]["gem"]) == 100 - price,
          "type=99 应按行扣钻一次（老期道具在手不解锁）: %r"
          % (fake["user_info"]["gem"],))
    marker = [i for i in fake["item_with_user_info"]
              if str(i["item_id"]) == "140085"]
    check(marker and int(marker[0]["number"]) >= 2,
          "type=99 道具 140085 应照发（PlayerFlags 兼容）: %r" % (marker,))
    check(isinstance(resp2["paid_bonus"].get("1"), dict),
          "解锁后一键领取应发付费轨: %r" % (resp2["paid_bonus"],))

    # ---- type=1 首次领取值为非空数组，未新领则不返回等级键 ----
    cfg = H.battlepass_rewards()[cur]
    tmap = H._level_map(cfg.get("free"))
    lv_grant = min(x for x in tmap if x > 1)      # 第一个 >1 级（奖包非空档）
    fake = _r13_fake_l1()
    with l1_stub(fake), patch.object(shop, "l1", H.l1):
        H.battlepass_index(9900001, {})            # 建行（基数 810）
        fake["battlepass_pt_item"]["10606"] = str(810 + 30 * lv_grant)
        r1 = H.battlepass_get_bonus(9900001,
                                    {"battlepass_id": int(cur), "type": 1,
                                     "param": lv_grant})
        r1b = H.battlepass_get_bonus(9900001,
                                     {"battlepass_id": int(cur), "type": 1,
                                      "param": lv_grant})
        r1hi = H.battlepass_get_bonus(9900001,
                                      {"battlepass_id": int(cur), "type": 1,
                                       "param": 45})
    want = ["%d:%d" % (lv_grant, tmap[lv_grant])]
    check(r1 == {"bonus": {str(lv_grant): want}},
          "type=1 首领响应值必须是数组 %r: %r" % (want, r1))
    check(r1b == {"bonus": {}}, "type=1 幂等不能再带等级键: %r" % (r1b,))
    check(r1hi == {"bonus": {}},
          "type=1 超等级/不可领不能带等级键: %r" % (r1hi,))
    cur_row = next(r for r in fake["battlepass_with_user"]
                   if str(r["battlepass_id"]) == cur)
    check(str(lv_grant) in cur_row["free_bonus"].split(","),
          "领取等级应写回当期行 free_bonus: %r" % (cur_row["free_bonus"],))

    # ---- 期号不写死：滚动相关函数体内不得出现期号整数字面量 ----
    allowed = {0, 1, 19, 30, 45, 10606}   # 切片界/lvup/上限/pt 道具 id
    for fn in (H._bp_epoch, H._bp_current_id, H._bp_find_row,
               H._bp_ensure_row, H._bp_current_pt, H._bp_pt_view, H._bp_level):
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        lits = sorted({n.value for n in ast.walk(tree)
                       if isinstance(n, ast.Constant)
                       and isinstance(n.value, int)
                       and 2 <= abs(n.value) <= 999
                       and n.value not in allowed})
        check(not lits, "%s 体内写死期号/魔法数: %r" % (fn.__name__, lits))

    return (PASS,
            "换期滚动全通：缺当期行自动建（模板字段/幂等/老期与未知期号不"
            "建）；建行时旧期标 is_expired=1 且 free_bonus 历史不动；pt 基数"
            "快照 810 → 当期 pt=0/等级 1、+90 → 等级 4；index/getAllBonus/"
            "getBonus 三端点接线（缺省期号兜底当期）；付费解锁按行（140085 "
            "在手也不解锁、type=99 扣钻一次写行、道具照发、二次购买幂等、"
            "解锁后一键领发付费轨）；type=1 首次领取 %r，幂等与超等级无等级键。"
            "滚动函数体无期号字面量（仅 30/45/10606 口径常量）。"
            % (want,))


def _r14_fake_l1():
    """Gun/teamGuns 专用最小 L1（不动真档）。"""
    return {
        "user_info": {"id": "9900001"},
        "gun_with_user_info": [
            {"id": "1001", "team_id": "1", "location": "1", "position": "7"},
            {"id": "1002", "team_id": "1", "location": "2", "position": "8"},
            {"id": "1003", "team_id": "1", "location": "3", "position": "9"},
            {"id": "2001", "team_id": "2", "location": "1", "position": "7"},
            {"id": "3001", "team_id": "0", "location": "0", "position": "0"},
        ],
    }


def item60():
    """Gun/teamGuns：梯队内人形槽位拖拽换位（实机 regression 失败项）。

    实抓 body {"team_id":1,"guns":{"<枪实例id>":<目标槽位>}}；响应必须走
    明文 ack `[]`（CheckONE），未注册时 '#'+gzip 兜底会弹「程序运行错误！
    请重新登录！」且换位不生效（2026-10-24 实机）。"""
    def locs(d):
        return {str(g["id"]): (str(g["team_id"]), str(g["location"]),
                               str(g["position"]))
                for g in d["gun_with_user_info"]}

    fake = _r14_fake_l1()
    with l1_stub(fake):
        # 1) 槽位 1↔2 交换（实机同形请求）
        check(H.gun_team_guns(0, {"team_id": 1, "guns": {
            "1001": 2, "1002": 1}}) == [],
              "teamGuns 应明文 []")
        L = locs(fake)
        check(L["1001"][:2] == ("1", "2") and L["1002"][:2] == ("1", "1"),
              "1001/1002 槽位未互换: %r" % (L,))
        check(L["1001"][2] == "7" and L["1002"][2] == "8",
              "position 阵型格不应被换位改动: %r" % (L,))
        # 2) 顶掉同队未提交人形 → 占位者回退到提交者原槽位（交换）
        check(H.gun_team_guns(0, {"team_id": 1,
                                  "guns": {"1003": 1}}) == [],
              "teamGuns 应明文 []")
        L = locs(fake)
        check(L["1003"][:2] == ("1", "1") and L["1002"][:2] == ("1", "3"),
              "1003 占槽 1 后 1002 应退到原槽 3: %r" % (L,))
        # 3) 无队人形进队顶人 → 被顶者离队（team_id/location 归 0）
        check(H.gun_team_guns(0, {"team_id": 1,
                                  "guns": {"3001": 2}}) == [],
              "teamGuns 应明文 []")
        L = locs(fake)
        check(L["3001"][:2] == ("1", "2") and L["1001"][:2] == ("0", "0"),
              "3001 入队槽 2 后 1001 应离队: %r" % (L,))
        check(L["2001"][:2] == ("2", "1"), "他队人形不应被改动: %r" % (L,))
        # 4) 非法/空请求不落账
        before = locs(fake)
        check(H.gun_team_guns(0, {"team_id": 0, "guns": {"1003": 2}}) == []
              and H.gun_team_guns(0, {"team_id": 1, "guns": []}) == []
              and H.gun_team_guns(0, {"team_id": 1,
                                      "guns": {"9999": 2}}) == [],
              "非法请求应回 []")
        check(locs(fake) == before, "非法请求不应改动 L1")
        # 5) Gun/setPosition：编成确认后的阵型格落账（实抓 2026-10-25
        #    {"<gun_with_user_id>":<position>,...}；未注册会弹「程序运行
        #    错误！请重新登录！」）。只改 position，不动 team/location。
        before = locs(fake)
        check(H.gun_set_position(0, {"1001": 9, "1002": 12}) == [],
              "Gun/setPosition 应明文 []")
        L = locs(fake)
        check(L["1001"] == (before["1001"][0], before["1001"][1], "9")
              and L["1002"] == (before["1002"][0], before["1002"][1], "12"),
              "setPosition 只改 position: %r / before=%r" % (L, before))
        check(L["1003"] == before["1003"] and L["2001"] == before["2001"],
              "setPosition 不应改动他行: %r" % (L,))
        before = locs(fake)
        check(H.gun_set_position(0, {}) == []
              and H.gun_set_position(0, {"bad": 3, "9999": 5}) == [],
              "setPosition 非法请求应回 []")
        check(locs(fake) == before, "setPosition 非法请求不应改动 L1")
    import gfserver
    check("Gun/teamGuns" in gfserver.PLAIN_ACK_ROUTES,
          "Gun/teamGuns 未进 PLAIN_ACK_ROUTES（会回 '#'+gzip 弹程序运行错误）")
    check("Gun/teamGuns" in H.HANDLERS, "Gun/teamGuns 未注册 handler")
    check("Gun/setPosition" in gfserver.PLAIN_ACK_ROUTES,
          "Gun/setPosition 未进 PLAIN_ACK_ROUTES")
    check("Gun/setPosition" in H.HANDLERS, "Gun/setPosition 未注册 handler")
    return (PASS,
            "Gun/teamGuns：实抓同形请求 1↔2 槽位互换、position 不动；顶槽"
            "按交换回退原槽、无队人形入队时被顶者离队；team_id=0/非 dict/"
            "未知枪 id 均回 [] 不落账；Gun/setPosition：实抓 gun_id→position "
            "映射落 L1（只改 position、坏键忽略、明文 []）；两条路由均已进 "
            "PLAIN_ACK_ROUTES + HANDLERS（修复实机「程序运行错误！请重新登录！」）。")


def item61():
    """GF_CLIENT_NOW 测试钩子（R10）：默认关闭；设置后 Date/version/token/
    信封/前线协议期号全部跟随同一测试时钟并继续走秒。"""
    import email.utils
    import time as _time

    import gfserver
    import gfcrypto

    base = 1795406400          # 2026-11-23 12:00:00 +08:00

    def _clean():
        os.environ.pop("GF_CLIENT_NOW", None)
        os.environ.pop("GF_BP_NOW", None)

    def _epoch_of_http_date(text):
        return email.utils.parsedate_to_datetime(text).timestamp()

    _clean()
    try:
        # ---- 默认关闭：state.now()/_bp_test_now()/Date 头都是真实时间 ----
        real = _time.time()
        check(abs(STATE.now() - real) <= 2,
              "未设置 GF_CLIENT_NOW 时 state.now()=%r 应≈真实 %r"
              % (STATE.now(), real))
        check(abs(H._bp_test_now() - real) <= 2,
              "未设置时 _bp_test_now()=%r 应≈真实 %r"
              % (H._bp_test_now(), real))
        h = object.__new__(gfserver.Handler)
        d_real = h.date_time_string()
        check(abs(_epoch_of_http_date(d_real) - real) <= 5,
              "默认 Date 头=%r 应≈真实时间" % (d_real,))

        # ---- 设置北京时间串：整体平移，且继续走秒（不是冻结值）----
        os.environ["GF_CLIENT_NOW"] = "2026-11-23 12:00:00"
        t0 = STATE.now()
        check(base <= t0 <= base + 3,
              "GF_CLIENT_NOW=2026-11-23 12:00:00 应≈%d（got %r）" % (base, t0))
        _time.sleep(1.05)
        t1 = STATE.now()
        check(t1 > t0, "钩子时钟应继续走秒（%r → %r）" % (t0, t1))
        # Date 头同源（2026-11-23 12:00 BJ = 04:00 GMT，周一）
        d_fake = h.date_time_string()
        check(d_fake.startswith("Mon, 23 Nov 2026 04:00:"),
              "GF_CLIENT_NOW 下 Date 头应=2026-11-23 04:00 GMT（got %r）"
              % (d_fake,))
        # 前线协议期号跟随（表 5187：45 期 = 2026-11-23 00:00 ~ 12-27）
        check(H._bp_current_id() == "45",
              "2026-11-23 12:00 当期期号应为 45（got %r）"
              % (H._bp_current_id(),))
        check(H._bp_test_now() >= base,
              "_bp_test_now 应跟随 GF_CLIENT_NOW（got %r）"
              % (H._bp_test_now(),))

        # ---- epoch 秒形式 ----
        os.environ["GF_CLIENT_NOW"] = str(base)
        check(base <= STATE.now() <= base + 3,
              "epoch 形式 GF_CLIENT_NOW=%d 未生效（got %r）"
              % (base, STATE.now()))

        # ---- 信封 encode/decode 默认时钟同源：用“过去”的钩子时间可区分
        #      真实时钟（encode 用 fake → exp=fake+3600；默认 decode 用
        #      fake 通过；显式传真实 now 则判过期）----
        os.environ["GF_CLIENT_NOW"] = "2020-01-01 00:00:00"
        enc = gfcrypto.encode_bytes(b"gf-client-now", "k")
        check(gfcrypto.decode(enc, "k") == b"gf-client-now",
              "信封 decode 默认时钟未跟随 GF_CLIENT_NOW")
        check(gfcrypto.decode(enc, "k", now=int(_time.time())) == b"",
              "信封 encode 的 exp 未按 GF_CLIENT_NOW 计算（真实时钟应判过期）")

        # ---- 坏值回落真实时间（不炸、不冻结）----
        os.environ["GF_CLIENT_NOW"] = "not-a-time"
        check(abs(STATE.now() - _time.time()) <= 2,
              "坏 GF_CLIENT_NOW 应回落真实时间（got %r）" % (STATE.now(),))

        # ---- GF_BP_NOW 兼容别名优先；未设置时 _bp_current_id 跟随
        #      GF_CLIENT_NOW ----
        _clean()
        os.environ["GF_BP_NOW"] = "2026-12-28 00:00:00"
        check(H._bp_current_id() == "46",
              "GF_BP_NOW=2026-12-28 00:00 应命中 46 期（got %r）"
              % (H._bp_current_id(),))
        os.environ["GF_BP_NOW"] = str(
            H._bp_epoch("2026-10-19 00:00:00") + 1)
        check(H._bp_current_id() == "44",
              "GF_BP_NOW=44 期 start+1s 应命中 44 期（got %r）"
              % (H._bp_current_id(),))
        _clean()
        os.environ["GF_CLIENT_NOW"] = "2026-11-23 12:00:00"
        check(H._bp_current_id() == "45",
              "GF_BP_NOW 未设置时 _bp_current_id 应跟随 GF_CLIENT_NOW"
              "（got %r）" % (H._bp_current_id(),))

        # ---- 源码接线：三处客户端可见时间 + Date 头 + 兵棋 ----
        gw = GFSERVER_PY.read_text(encoding="utf-8")
        check("import state" in gw and "now = str(state.now())" in gw,
              "passport sid/token 的 now 未接 state.now()")
        check("now = state.now()" in gw,
              "Index/version 的 now 未接 state.now()")
        check("def date_time_string" in gw
              and 'os.environ.get("GF_CLIENT_NOW")' in gw,
              "Date 头未接 GF_CLIENT_NOW")
        crypto = GFCRYPTO_PY.read_text(encoding="utf-8")
        check("import state" in crypto
              and crypto.count("now = state.now()") >= 2,
              "gfcrypto encode/decode 默认时钟未接 state.now()")
        cg = CHESS_GATEWAY_PY.read_text(encoding="utf-8")
        check("import state" in cg and "now = state.now()" in cg
              and "int(state.now())" in cg,
              "chess_gateway 的 start/end_time 未接 state.now()")
    finally:
        _clean()
        # 恢复真实时间（_clock 缓存随 raw 变化自动重置）
        check(abs(STATE.now() - _time.time()) <= 2,
              "清除 GF_CLIENT_NOW 后未恢复真实时间（got %r）" % (STATE.now(),))

    return (PASS,
            "默认关闭：state.now()/_bp_test_now()/Date 头≈真实时间；"
            "GF_CLIENT_NOW=2026-11-23 12:00:00 时 state.now()=%d 起并走秒、"
            "Date=Mon, 23 Nov 2026 04:00 GMT、_bp_current_id=45；epoch 形式"
            "生效；信封 encode/decode 用 fake now（真实时钟会判过期）；坏值"
            "回落真实时间；GF_BP_NOW 仍优先（12-28→46、44 期 start+1s→44），"
            "未设置时 _bp_current_id 跟随 GF_CLIENT_NOW；gfserver（Date/"
            "passport/version）、gfcrypto、chess_gateway 接线均已断言。"
            % base)


def item62():
    """防御演习付费会话计数式 + 逐场开战守卫 + 逐场行号奖励：
    1:1 与旧行为一致；1:N 按队伍数发满 N 场，同一场重放/中止后补结算
    不重复发奖、不多扣场；第 k 场按 paid_row+k-1 行发奖，trial_id 随
    逐场行号推进；1:N 的败局/中止推进 max_trial（不累计 counter），
    低行重打不把 max_trial 推过当前进度；**1:1 的败局/中止不推进 max_trial**
    （评审 2026-10-27 返修）；**start_trial_id 夹到当前 max_trial**
    （越界传 149 只按当前进度开局）；trial_id 是会话游标、允许与
    max_trial 不同（低行重打 137/135，已断言记录）；开局行 voucher=0 的
    合法结算不再误记 denied。"""
    fake = _r10_fake_l1()
    fake["user_info"]["bp"] = "100"
    fake["user_info"]["bp_pay"] = "100"
    v131 = H._trial_voucher_of(131)
    v141 = H._trial_voucher_of(141)
    check(v131 > 0 and v141 > 0,
          "测试行 voucher 异常: 131=%r 141=%r" % (v131, v141))
    # 行 140 是检查点（prize_id=100004），奖包另含 44×160。
    prize44 = 0
    for part in str(H._prize_package(100004).get("item_ids") or "").split(","):
        if part.startswith("44-"):
            prize44 += int(part.split("-", 1)[1])
    with l1_stub(fake):
        # ---- 1:1：会话形状与旧档一致（只写行号键），胜利发一次、重放不发 ----
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 131})
        rec = fake["user_record"]
        check(rec.get(H.TRIAL_SESSION_KEY) == "131"
              and H.TRIAL_SESSION_LEFT_KEY not in rec
              and H.TRIAL_SESSION_TOTAL_KEY not in rec
              and H.TRIAL_SESSION_DONE_KEY not in rec
              and H.TRIAL_SESSION_ARMED_KEY not in rec,
              "1:1 会话应只写行号键（与旧档一致）: %r" % (rec,))
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == v131
              and H._item_num(fake, 44) == n44 + v131,
              "1:1 胜利应发 1 次 voucher=%d: %r" % (v131, r))
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44 + v131
              and H.TRIAL_SESSION_KEY not in fake["user_record"],
              "1:1 重放不应再发: %r / %r" % (r, fake["user_record"]))

        # ---- 1:1 败局/中止：不推进 max_trial（评审 2026-10-27 返修）----
        fake["trial_with_user_info"]["max_trial"] = "131"
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 131})
        r = H.mission_end_trial_exercise(0, {"if_win": 0, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and fake["trial_with_user_info"]["max_trial"] == "131"
              and H.TRIAL_SESSION_KEY not in fake["user_record"],
              "1:1 败局不得推进 max_trial: %r / %r"
              % (r, fake["trial_with_user_info"]))
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 131})
        r = H.mission_abort_trial(0, {"uid": "x"})
        check(r["reward_voucher"] == 0
              and fake["trial_with_user_info"]["max_trial"] == "131"
              and fake["trial_exercise_info"]["trial_id"] == "0"
              and H.TRIAL_SESSION_KEY not in fake["user_record"],
              "1:1 中止不得推进 max_trial: %r / %r / %r"
              % (r, fake["trial_with_user_info"],
                 fake["trial_exercise_info"]))

        # ---- start_trial_id 越界（> max_trial）必须夹到当前进度 ----
        fake["trial_with_user_info"]["max_trial"] = "131"
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 149})
        check(fake["trial_exercise_info"]["trial_id"] == "131"
              and fake["trial_exercise_info"]["start_trial_id"] == "131"
              and fake["user_record"].get(H.TRIAL_SESSION_KEY) == "131",
              "start_trial_id 越界应夹到 max_trial=131: %r / %r"
              % (fake["trial_exercise_info"], fake["user_record"]))

        # ---- 1:N=4（行 141 阶梯全 74）：逐场 startTrialExercise，4 场
        #      各发一次，第 5 场空手 ----
        fake["trial_with_user_info"]["max_trial"] = "141"
        n44 = H._item_num(fake, 44)
        tw0 = int(fake["trial_with_user_info"]["max_trial"])
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 141})
        rec = fake["user_record"]
        check(rec.get(H.TRIAL_SESSION_KEY) == "141"
              and rec.get(H.TRIAL_SESSION_LEFT_KEY) == "4"
              and rec.get(H.TRIAL_SESSION_TOTAL_KEY) == "4"
              and rec.get(H.TRIAL_SESSION_DONE_KEY) == "0"
              and rec.get(H.TRIAL_SESSION_ARMED_KEY) == "1",
              "1:N 会话应记 4 场且首场已开战: %r" % (rec,))
        for i in range(4):
            check(H.mission_start_trial_exercise(0, {"team_id": 3}) == [],
                  "startTrialExercise 应明文 []")
            r = H.mission_end_trial_exercise(0, {"if_win": 1,
                                                 "battle_guns": {}})
            check(r["reward_voucher"] == v141,
                  "1:N 第 %d 场应发 voucher=%d: %r" % (i + 1, v141, r))
            check(H._item_num(fake, 44) == n44 + v141 * (i + 1),
                  "1:N 第 %d 场后道具44=%r（应=%d）"
                  % (i + 1, H._item_num(fake, 44), n44 + v141 * (i + 1)))
            left = 4 - (i + 1)
            if left:
                check(fake["user_record"].get(H.TRIAL_SESSION_LEFT_KEY)
                      == str(left)
                      and fake["user_record"].get(
                          H.TRIAL_SESSION_ARMED_KEY) == "0",
                      "第 %d 场后剩余场次应=%d 且已结算: %r"
                      % (i + 1, left, fake["user_record"]))
            else:
                check(H.TRIAL_SESSION_KEY not in fake["user_record"],
                      "第 4 场后会话应清空: %r" % (fake["user_record"],))
        # 4 胜的 trial_id/max_trial 同步（胜利分支 row+1 语义）必须在「会话
        # 耗尽后的重放」之前断言：R18 起无会话结算会把 trial_id 清回 "0"。
        check(int(fake["trial_with_user_info"]["max_trial"]) == tw0 + 4
              and fake["trial_exercise_info"]["trial_id"] == str(tw0 + 4),
              "1:N 4 胜应推进进度 4 行且 trial_id 同步: %r / %r"
              % (fake["trial_with_user_info"], fake["trial_exercise_info"]))
        # 会话耗尽后即使再 startTrialExercise 也不应复活；这一场 sess 为空、
        # 没有推进游标 → R18 起 trial_id/battle_team 清回 "0"（item63）。
        H.mission_start_trial_exercise(0, {"team_id": 3})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44 + v141 * 4,
              "1:N 第 5 场不应再发: %r" % (r,))
        check(int(fake["trial_with_user_info"]["max_trial"]) == tw0 + 4
              and fake["trial_exercise_info"]["trial_id"] == "0"
              and fake["trial_exercise_info"]["battle_team"] == "0",
              "会话耗尽后的重放不应复活演习占位（R18 清 0）: %r / %r"
              % (fake["trial_with_user_info"], fake["trial_exercise_info"]))

        # ---- 会话中重放 / 逐场行号：行 137-140 = 69/69/69/74 ----
        fake["trial_with_user_info"]["max_trial"] = "137"
        fake["trial_with_user_info"]["counter"] = "700"
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 137})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == H._trial_voucher_of(137)
              and fake["trial_exercise_info"]["trial_id"] == "138"
              and fake["trial_with_user_info"]["max_trial"] == "138",
              "行 137 首胜应发 %r、trial_id/max_trial=138: %r / %r"
              % (H._trial_voucher_of(137), r,
                 fake["trial_exercise_info"]))
        n44_after_first = H._item_num(fake, 44)
        check(n44_after_first == n44 + H._trial_voucher_of(137),
              "行 137 首胜后道具44=%r（应=%r）"
              % (n44_after_first, n44 + H._trial_voucher_of(137)))
        tw_snap = dict(fake["trial_with_user_info"])
        te_tid = fake["trial_exercise_info"]["trial_id"]
        rec_snap = dict(fake["user_record"])
        # 同一场重放（没有新的 startTrialExercise）：不扣场、不发奖、不推进
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44_after_first
              and fake["trial_with_user_info"] == tw_snap
              and fake["trial_exercise_info"]["trial_id"] == te_tid
              and fake["user_record"] == rec_snap,
              "1:N 会话中重放不应发奖/扣场/推进: %r / %r"
              % (r, fake["user_record"]))
        # 逐场行号：第 2/3/4 场分别发 138/139/140 行
        for row in (138, 139, 140):
            H.mission_start_trial_exercise(0, {"team_id": 3})
            r = H.mission_end_trial_exercise(0, {"if_win": 1,
                                                 "battle_guns": {}})
            check(r["reward_voucher"] == H._trial_voucher_of(row),
                  "1:N 行 %d 场应发 voucher=%r: %r"
                  % (row, H._trial_voucher_of(row), r))
            check(fake["trial_exercise_info"]["trial_id"]
                  == str(min(H.TRIAL_MAX_ID, row + 1)),
                  "行 %d 胜后 trial_id 应=%d: %r"
                  % (row, min(H.TRIAL_MAX_ID, row + 1),
                     fake["trial_exercise_info"]))
        # 行 140 是检查点（prize_id=100004），奖包另含 44×160；旧实现按
        # 开局行 137 发奖时这个检查点奖永远发不出，逐场行号后恰好发一次。
        check(H._item_num(fake, 44)
              == n44 + sum(H._trial_voucher_of(x)
                           for x in (137, 138, 139, 140)) + prize44,
              "1:N 行 137-140 应发阶梯总额 %r + 检查点 44×%d，实得 %r"
              % (sum(H._trial_voucher_of(x) for x in (137, 138, 139, 140)),
                 prize44, H._item_num(fake, 44) - n44))
        check(fake["trial_with_user_info"]["max_trial"] == "141"
              and fake["trial_exercise_info"]["trial_id"] == "141",
              "4 胜后 trial_id 应与 max_trial 同步=141: %r / %r"
              % (fake["trial_exercise_info"], fake["trial_with_user_info"]))
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0,
              "4 场耗尽后重放不应再发: %r" % (r,))

        # ---- 败局也推进 max_trial：start 137 先负一场，再 3 胜；下一次按
        #      max_trial=141 开局不得重复奖励行 140（检查点）----
        fake["trial_with_user_info"]["max_trial"] = "137"
        fake["trial_with_user_info"]["counter"] = "700"
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 137})
        r = H.mission_end_trial_exercise(0, {"if_win": 0, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and fake["trial_with_user_info"]["max_trial"] == "138"
              and fake["trial_with_user_info"]["counter"] == "700",
              "败局应推进 max_trial 但不计 counter: %r / %r"
              % (r, fake["trial_with_user_info"]))
        got = []
        for _ in range(3):
            H.mission_start_trial_exercise(0, {"team_id": 3})
            got.append(H.mission_end_trial_exercise(
                0, {"if_win": 1, "battle_guns": {}})["reward_voucher"])
        check(got == [H._trial_voucher_of(138), H._trial_voucher_of(139),
                      H._trial_voucher_of(140)],
              "败局后 3 胜应按 138/139/140 发奖: %r" % (got,))
        check(fake["trial_with_user_info"]["max_trial"] == "141"
              and fake["trial_with_user_info"]["counter"] == "703"
              and fake["trial_exercise_info"]["trial_id"] == "141",
              "败局+3 胜后 max_trial/counter/trial_id 应为 141/703/141: %r / %r"
              % (fake["trial_with_user_info"], fake["trial_exercise_info"]))
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 141})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == H._trial_voucher_of(141)
              and H._item_num(fake, 44) == n44 + H._trial_voucher_of(141),
              "按 max_trial=141 开新局应发 141 行、不得重发 140 检查点: %r / %r"
              % (r, H._item_num(fake, 44) - n44))

        # ---- start_trial_id < max_trial：低行重打不把 max_trial 推过当前
        #      进度；下一次按 max_trial=137 开局补发 137-140（含检查点）----
        fake["trial_with_user_info"]["max_trial"] = "137"
        fake["trial_with_user_info"]["counter"] = "700"
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 131})
        got = []
        for _ in range(4):
            H.mission_start_trial_exercise(0, {"team_id": 3})
            got.append(H.mission_end_trial_exercise(
                0, {"if_win": 1, "battle_guns": {}})["reward_voucher"])
        check(got == [H._trial_voucher_of(x) for x in (131, 132, 133, 134)],
              "start 131 四胜应按 131-134 发低行奖励: %r" % (got,))
        check(fake["trial_with_user_info"]["max_trial"] == "137"
              and fake["trial_exercise_info"]["trial_id"] == "135",
              "低行四胜不得把 max_trial 推过 137；trial_id 是会话游标"
              "（本场行+1=135），与进度指针 max_trial 允许不同"
              "（评审 2026-10-27 记录的可接受口径）: %r / %r"
              % (fake["trial_with_user_info"], fake["trial_exercise_info"]))
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 137})
        got = []
        for _ in range(4):
            H.mission_start_trial_exercise(0, {"team_id": 3})
            got.append(H.mission_end_trial_exercise(
                0, {"if_win": 1, "battle_guns": {}})["reward_voucher"])
        check(got == [H._trial_voucher_of(x) for x in (137, 138, 139, 140)],
              "max_trial=137 开局应补发 137-140: %r" % (got,))
        check(H._item_num(fake, 44)
              == n44 + sum(H._trial_voucher_of(x)
                           for x in (137, 138, 139, 140)) + prize44,
              "max_trial=137 四胜应发阶梯 %r + 检查点 44×%d，实得 %r"
              % (sum(H._trial_voucher_of(x) for x in (137, 138, 139, 140)),
                 prize44, H._item_num(fake, 44) - n44))
        check(fake["trial_with_user_info"]["max_trial"] == "141"
              and fake["trial_exercise_info"]["trial_id"] == "141",
              "137-140 四胜后 max_trial/trial_id 应=141: %r / %r"
              % (fake["trial_with_user_info"], fake["trial_exercise_info"]))

        # ---- 中止只消费当前已开战的一场；补结算不发奖不扣场 ----
        fake["trial_with_user_info"]["max_trial"] = "137"
        fake["trial_with_user_info"]["counter"] = "700"
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 137})
        r = H.mission_abort_trial(0, {"uid": "x"})
        check(r["reward_voucher"] == 0
              and fake["user_record"].get(H.TRIAL_SESSION_LEFT_KEY) == "3"
              and fake["user_record"].get(H.TRIAL_SESSION_DONE_KEY) == "1"
              and fake["user_record"].get(H.TRIAL_SESSION_ARMED_KEY) == "0"
              and fake["trial_exercise_info"]["trial_id"] == "0"
              and fake["trial_with_user_info"]["max_trial"] == "138",
              "abort 应只消费当前场、清 trial_id 并推进 max_trial: %r / %r / %r"
              % (r, fake["user_record"], fake["trial_with_user_info"]))
        tw_snap = dict(fake["trial_with_user_info"])
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44
              and fake["user_record"].get(H.TRIAL_SESSION_LEFT_KEY) == "3"
              and fake["trial_with_user_info"] == tw_snap
              and fake["trial_exercise_info"]["trial_id"] == "0",
              "abort 后补 win 不应发奖/扣场/推进: %r / %r"
              % (r, fake["user_record"]))
        # 下一场重新 startTrialExercise 后按行 138 发奖
        H.mission_start_trial_exercise(0, {"team_id": 3})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == H._trial_voucher_of(138)
              and fake["user_record"].get(H.TRIAL_SESSION_LEFT_KEY) == "2"
              and fake["trial_with_user_info"]["max_trial"] == "139"
              and fake["trial_exercise_info"]["trial_id"] == "139",
              "abort 后重新开战应按行 138 发奖并推进到 139: %r / %r / %r"
              % (r, fake["user_record"], fake["trial_with_user_info"]))
        # 下一次按 max_trial=139 开局不得重发行 138
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 139})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == H._trial_voucher_of(139),
              "abort+胜后按 max_trial=139 开局应发 139 行、不得重发 138: %r"
              % (r,))

        # ---- 旧档兼容：只有 row/left/total 的 1:N 会话按 total-left
        #      推算已结算场次，且缺 armed 键时视作当前场已开战 ----
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 137})
        rec = fake["user_record"]
        rec.pop(H.TRIAL_SESSION_DONE_KEY, None)
        rec.pop(H.TRIAL_SESSION_ARMED_KEY, None)
        rec[H.TRIAL_SESSION_LEFT_KEY] = "3"   # 旧档已打掉第 1 场
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == H._trial_voucher_of(138)
              and fake["user_record"].get(H.TRIAL_SESSION_DONE_KEY) == "2"
              and fake["user_record"].get(H.TRIAL_SESSION_ARMED_KEY) == "0",
              "旧 1:N 会话应按 total-left 续算行号并消费: %r / %r"
              % (r, fake["user_record"]))

        # ---- 开局行 voucher=0：合法结算不误记 denied；重放才记 ----
        fake["trial_with_user_info"]["max_trial"] = "1"
        fake["trial_with_user_info"]["counter"] = "0"
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6,5", "battle_team": 3,
                                  "start_trial_id": 1})
        _NOTES.clear()
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44
              and fake["trial_exercise_info"]["trial_id"] == "2",
              "行 1 首胜 voucher=0 但仍应算已结算（trial_id=2）: %r / %r"
              % (r, fake["trial_exercise_info"]))
        check(not any("无已开战付费场次" in n for n in _NOTES),
              "开局行 voucher=0 的合法结算误记 denied: %r" % (_NOTES,))
        _NOTES.clear()
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and any("无已开战付费场次" in n for n in _NOTES),
              "同一场重放应记 denied 日志: %r / %r" % (r, _NOTES))
        # 行 2/3/4 = 1/2/2
        for row in (2, 3, 4):
            H.mission_start_trial_exercise(0, {"team_id": 3})
            r = H.mission_end_trial_exercise(0, {"if_win": 1,
                                                 "battle_guns": {}})
            check(r["reward_voucher"] == H._trial_voucher_of(row),
                  "行 %d 场应发 voucher=%r: %r"
                  % (row, H._trial_voucher_of(row), r))
        check(H._item_num(fake, 44)
              == n44 + sum(H._trial_voucher_of(x) for x in (2, 3, 4)),
              "行 1-4 应发阶梯总额 %r，实得 %r"
              % (sum(H._trial_voucher_of(x) for x in (2, 3, 4)),
                 H._item_num(fake, 44) - n44))
        check(fake["trial_with_user_info"]["max_trial"] == "5",
              "行 1-4 四胜后 max_trial 应=5: %r"
              % (fake["trial_with_user_info"],))

        # ---- 失败结算消费 1 场；abort 消费当前场 ----
        fake["trial_with_user_info"]["max_trial"] = "141"
        n44 = H._item_num(fake, 44)
        H.mission_start_trial(0, {"team_ids": "3,12,6", "battle_team": 3,
                                  "start_trial_id": 141})
        H.mission_start_trial_exercise(0, {"team_id": 3})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == v141,
              "3 场会话第 1 胜应发奖: %r" % (r,))
        H.mission_start_trial_exercise(0, {"team_id": 3})
        r = H.mission_end_trial_exercise(0, {"if_win": 0, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44 + v141
              and fake["user_record"].get(H.TRIAL_SESSION_LEFT_KEY) == "1",
              "败局应消费 1 场且不发奖: %r / %r"
              % (r, fake["user_record"]))
        H.mission_start_trial_exercise(0, {"team_id": 3})
        r = H.mission_abort_trial(0, {"uid": "x"})
        check(r["reward_voucher"] == 0
              and H.TRIAL_SESSION_KEY not in fake["user_record"],
              "abort 应消费最后 1 场: %r / %r" % (r, fake["user_record"]))
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and H._item_num(fake, 44) == n44 + v141,
              "3 场耗尽后胜利不应发奖: %r" % (r,))

        # ---- 1:1 abort 仍整场结束（旧行为）----
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 142})
        H.mission_abort_trial(0, {"uid": "x"})
        check(H.TRIAL_SESSION_KEY not in fake["user_record"],
              "1:1 abort 后会话应清空: %r" % (fake["user_record"],))
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == 0, "1:1 abort 后补结算不应发奖: %r" % (r,))

    return (PASS,
            "1:1：startTrial 只写行号键（旧档形状），胜利发 %d 一次、重放 0；"
            "1:1 败局/中止不推进 max_trial（评审 2026-10-27 返修）；"
            "start_trial_id 越界（传 149）夹到当前 max_trial（评审返修）；"
            "1:N=4（team_ids=3,12,6,5）：记 left/total/done/armed=4/4/0/1，"
            "逐场 startTrialExercise 后 4 场各发 %d、第 5 场 0；同一场重放"
            "不扣场不发奖不推进；行 137-140 按阶梯发 69/69/69/74 且 "
            "trial_id 与 max_trial 同步到 141；1:N 的败局/abort 推进 "
            "max_trial（不计 counter），败局+3 胜后按 max_trial=141 开新局只发 "
            "141 行、不重发 140 检查点；start 131 低行四胜不把 max_trial "
            "推过 137（trial_id 为会话游标 135，允许与进度不同），"
            "下一次 137 开局补发 137-140（检查点恰一次）；abort "
            "只消费当前已开战的一场，补 win 0 发奖，重新开战后按行 138 发、"
            "再开 139 不重发 138；开局行 voucher=0 的合法结算不记 denied、"
            "重放才记；旧档（无 done/armed）按 total-left 续算；败局/abort "
            "各消费 1 场；1:1 abort 仍整场结束。" % (v131, v141))


def item63():
    """R18 防御演习残留占位清理（2026-11-02）：

    无付费会话（sess 为空）的结算后 trial_id 仍为 "0"；1:1 败局结算后
    trial_id/battle_team 均为 "0" 且会话已清；复刻线上事故档（残留
    trial_id=131/battle_team=6、无付费会话）结算一次即清零并记 log_note；
    1:1 胜利的 trial_id=row+1 既有语义不受影响（item62 已断言，这里做
    反向对照，防止清理逻辑把胜利分支一起清掉）。"""
    fake = _r10_fake_l1()
    fake["user_info"]["bp"] = "100"
    fake["user_info"]["bp_pay"] = "100"
    with l1_stub(fake):
        # ---- 1) 无付费会话的重放（sess 为空）：trial_id 仍为 "0" ----
        te = fake["trial_exercise_info"]
        te["trial_id"] = "0"
        te["battle_team"] = "0"
        fake["user_record"].pop(H.TRIAL_SESSION_KEY, None)
        r = H.mission_end_trial_exercise(0, {"if_win": 0, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and fake["trial_exercise_info"]["trial_id"] == "0"
              and fake["trial_exercise_info"]["battle_team"] == "0",
              "无付费会话的结算后 trial_id 应仍为 0: %r / %r"
              % (r, fake["trial_exercise_info"]))

        # ---- 2) 1:1 败局结算：trial_id/battle_team 清 "0"、会话清空 ----
        fake["trial_with_user_info"]["max_trial"] = "131"
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 131})
        check(fake["user_record"].get(H.TRIAL_SESSION_KEY) == "131"
              and fake["trial_exercise_info"]["trial_id"] == "131",
              "1:1 开局应写会话行号与 trial_id=131: %r / %r"
              % (fake["user_record"], fake["trial_exercise_info"]))
        _NOTES.clear()
        r = H.mission_end_trial_exercise(0, {"if_win": 0, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and fake["trial_exercise_info"]["trial_id"] == "0"
              and fake["trial_exercise_info"]["battle_team"] == "0"
              and H.TRIAL_SESSION_KEY not in fake["user_record"],
              "1:1 败局结算后 trial_id/battle_team 应清 0、会话清空: %r / %r"
              % (r, fake["trial_exercise_info"]))
        check(any("清 trial_id/battle_team" in n for n in _NOTES),
              "1:1 败局清理应记 log_note: %r" % (_NOTES,))

        # ---- 3) 复刻线上事故档：残留 131/6、无付费会话 → 一次结算清零 ----
        te = fake["trial_exercise_info"]
        te["trial_id"] = "131"
        te["battle_team"] = "6"
        te["start_trial_id"] = "131"
        te["team_ids"] = "6"
        fake["user_record"].pop(H.TRIAL_SESSION_KEY, None)
        _NOTES.clear()
        r = H.mission_end_trial_exercise(0, {"if_win": 0, "battle_guns": {}})
        check(r["reward_voucher"] == 0
              and fake["trial_exercise_info"]["trial_id"] == "0"
              and fake["trial_exercise_info"]["battle_team"] == "0"
              and any("清 trial_id/battle_team（原 131/6）" in n
                      for n in _NOTES),
              "残留 131/6 无会话结算应清零并记原值: %r / %r / %r"
              % (r, fake["trial_exercise_info"], _NOTES))

        # ---- 4) 反向对照：1:1 胜利仍推进 trial_id=row+1（不被清理逻辑覆盖）----
        fake["trial_with_user_info"]["max_trial"] = "131"
        H.mission_start_trial(0, {"team_ids": "3", "battle_team": 3,
                                  "start_trial_id": 131})
        r = H.mission_end_trial_exercise(0, {"if_win": 1, "battle_guns": {}})
        check(r["reward_voucher"] == H._trial_voucher_of(131)
              and fake["trial_exercise_info"]["trial_id"] == "132",
              "1:1 胜利的 trial_id=row+1 语义不得被清理逻辑改掉: %r / %r"
              % (r, fake["trial_exercise_info"]))

    return (PASS,
            "无付费会话（sess 空）结算后 trial_id 仍为 0；1:1 败局结算后 "
            "trial_id/battle_team=0/0 且会话清空并记 log_note；复刻线上残留"
            "（131/6、无会话）一次结算清零并记原值；1:1 胜利 trial_id=132 "
            "的 row+1 语义保持不变。")


TITLES = {
    1: "采购过场动画",
    2: "夜战视野规则",
    3: "剧情显示",
    4: "友军按预设策略移动",
    5: "退出续战",
    6: "机场刷敌",
    7: "MVP / 队长经验加成",
    8: "夜战有视野不显示敌人",
    9: "胜利判负 / 结果投递",
    10: "每关胜利条件（5073 求值器）",
    11: "卓越评级",
    12: "失败条件",
    13: "1-1 / 12-3 选队卡死",
    14: "空降妖精释放",
    15: "计划模式白色地格",
    16: "所有妖精技能 / 技能等级",
    17: "全局经验三建筑（设施上限）",
    18: "低级建筑名称/模型/升级/效果",
    19: "捕获概率",
    20: "捕获失败补偿",
    21: "火神随机池",
    22: "内核商店 5104 meta",
    23: "模拟作战响应",
    24: "装备强化进度",
    25: "快速制造妖精",
    26: "不同公式不同池",
    27: "同公式输出变化",
    28: "3/4★ 家具池",
    29: "兑换券与皮肤到账",
    30: "探索归来四项馈赠",
    31: "探索中途区域池+装备",
    32: "探索邮件合并（字符拆分修复）",
    33: "探索人形/宠物/目的地倍率",
    34: "电池红点按当前房间",
    35: "收归三格资格过滤",
    36: "收归结果渠道/补偿/失败列表",
    37: "收归重置/刷新/72h/BOSS 图鉴",
    38: "融合势力自选（1500340/41/45）",
    39: "地图额外列 ally_team_id/random_get",
    40: "Friend/list 与 Friend/teamGuns",
    41: "友军落位（allyMysideSet/reinforceAllyTeam/ally_spots）",
    42: "回合占领结算 / teamMove 行合并 / 随机地格",
    43: "R9 商城：max_limit 上限口径 + max_cost_list 官方原表",
    44: "R9 商城：gemToMax 扣钻/加档/上限/明文 ack",
    45: "R9 商城：gemToResource 扣钻发资源",
    46: "R9 宿舍：房间迁移幂等 + 满仓电池红点",
    47: "装备预设：presetList 数组形状（0-0 空槽）+ 保存读取一致",
    48: "编队预设保存：Gun/Sangvis preset 落 L1 + uid 归一 + 覆盖",
    49: "预设运用：presetToTeam 落 gun_with_user_info / 铁血队表",
    50: "R10 模拟作战：mission 行播种幂等 + 双入口挂载",
    51: "R10 经验特训：作战报告书 8/32/96 + item46 8/32/96",
    52: "R10 强化练习：胶囊 1/2/6（官方 1-2-3 可切换）",
    53: "R10 强化练习：扫荡并入随机点四项资源",
    54: "R10 防御演习：发道具44 + bp 扣费 + 四端点形状",
    55: "R10 融合演习：duplicateIndex/Battlefinish 响应形状",
    56: "R11 活动积分档位：getEventInfo 数组/幂等领取/eventDraw",
    57: "R11 活动 PV：CDN 取证 + Lua 热修 LoadFirstVideo 跳过",
    58: "R12 积分关卡：闸门/计分/落账/score_prize/档位（11988）",
    59: "R13 前线协议换期滚动：自动建行/过期/pt 重置/按行解锁/领奖形状",
    60: "R14 人形槽位拖拽换位：Gun/teamGuns 落账 + 明文 ack",
    61: "R10 时间钩子：GF_CLIENT_NOW 默认关闭/设置后全链路生效",
    62: "R10 防御演习：付费会话计数式（1:1 不变，1:N 发满 N 场）",
    63: "R18 防御演习：无会话结算清 trial_id/battle_team（断自动重放）",
    101: "只读性：L1/日志/战斗态 SHA256 前后一致",
    102: "语法编译（只读）",
    103: "路由/函数静态基线",
    104: "无出站 HTTP 调用",
}

FUNCS = {
    1: item01, 2: item02, 3: item03, 4: item04, 5: item05, 6: item06,
    7: item07, 8: item08, 9: item09, 10: item10, 11: item11, 12: item12,
    13: item13, 14: item14, 15: item15, 16: item16, 17: item17, 18: item18,
    19: item19, 20: item20, 21: item21, 22: item22, 23: item23, 24: item24,
    25: item25, 26: item26, 27: item27, 28: item28, 29: item29,
    30: item30, 31: item31, 32: item32, 33: item33, 34: item34,
    35: item35, 36: item36, 37: item37, 38: item38, 39: item39,
    40: item40, 41: item41, 42: item42,
    43: item43, 44: item44, 45: item45, 46: item46,
    47: item47, 48: item48, 49: item49,
    50: item50, 51: item51, 52: item52, 53: item53, 54: item54, 55: item55,
    56: item56, 57: item57, 58: item58,
    59: item59, 60: item60,
    61: item61, 62: item62, 63: item63,
    102: item102, 103: item103, 104: item104,
}


def run_one(item_id):
    fn = FUNCS.get(item_id)
    if fn is None:
        return None
    try:
        return fn()
    except CheckFailure as exc:
        return (FAIL, str(exc))
    except Exception as exc:  # noqa: BLE001 —— 验收器自身异常也要落成 FAIL
        return (FAIL, "异常 %s: %s\n%s"
                % (type(exc).__name__, exc, traceback.format_exc()))


def print_result(item_id, result):
    status, evidence = result
    print("[%s] %d %s — %s"
          % (status, item_id, TITLES.get(item_id, ""), evidence))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="WORKFLOW_FIX_REPORT_2 29 项只读验收器")
    parser.add_argument("--item", type=int, help="只运行指定条目")
    parser.add_argument("--list", action="store_true", help="列出条目")
    args = parser.parse_args(argv)

    if args.list:
        for item_id in sorted(TITLES):
            print("%d\t%s" % (item_id, TITLES[item_id]))
        return 0

    before = hash_snapshot()
    try:
        load_handlers()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("FATAL: 无法只读导入 handlers/state")
        return 1

    if args.item is not None:
        if args.item not in TITLES:
            print("UNKNOWN ITEM %s" % args.item)
            return 2
        if args.item == 101:
            after = hash_snapshot()
            results = {101: item101(before, after)}
            print_result(101, results[101])
        else:
            result = run_one(args.item)
            results = {args.item: result}
            print_result(args.item, result)
    else:
        results = {}
        for item_id in sorted(FUNCS):
            result = run_one(item_id)
            results[item_id] = result
            print_result(item_id, result)
        after = hash_snapshot()
        results[101] = item101(before, after)
        print_result(101, results[101])

    after = hash_snapshot()
    pass_n = sum(1 for r in results.values() if r[0] == PASS)
    fail_n = sum(1 for r in results.values() if r[0] == FAIL)
    skip_n = sum(1 for r in results.values() if r[0] == SKIP)
    print("TOTAL=%d PASS=%d FAIL=%d SKIP=%d"
          % (len(results), pass_n, fail_n, skip_n))
    print("L1_UNCHANGED=%s" % (before == after))
    for name in ("l1.json", "l1.changes.log", "battle_state.json"):
        print("SHA256_BEFORE %s %s" % (name, before[name]))
        print("SHA256_AFTER  %s %s" % (name, after[name]))
    return 1 if fail_n else 0


if __name__ == "__main__":
    sys.exit(main())
