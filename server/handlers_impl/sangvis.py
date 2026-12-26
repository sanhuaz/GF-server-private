"""handlers.py 融合势力域原文搬运：融合势力(G7/G8)、融合势力进阶/技能(G8)、融合势力解析(Sangvis/resolution)、融合势力(Sangvis)补齐批 11 条、Gun 族 12 条补齐(2026-11-19)、铁血(sangvis)升级曲线 stc 5105（源：server/handlers.py 8922-9258 / 9722-10100+10537-10656 / 11032-11173 / 35196-35877 / 37788-38363 / 34170-34237；段内混入的 Dorm/skinRead 与 Battlepass 整块 10103-10534、Dorm/giftToSangvis 与兵棋 FlightChess 34240-34376、Equip/presetList+Equip/preset 35880-35972、灰域探查 Daily 整块 35975-36352 属别域留在原文件未搬；_SANGVIS_CHIP_FALLBACK/_upgrade_acts/UPGRADE_ACT_KEY/_pay_quick_train/_apply_sangvis_skill_act/_sangvis_str_row/_sangvis_duplicate_row/_fix_rows/_free_fix_slot/QUICK_FIX_ITEM/_fi_int/gun_preset_to_team 等残留互引名按总规则上提 .common，此处只 import 不带定义）。"""
import json
import math

import state

from .common import l1, stc, handler, _stc_rows, _quest_tick, _ensure_plain_ack, _item_num, _game_config_int, _fi_int, _bj_day_start, _grant_package, _package, _req_int
from .factory import _upgrade_act_type  # 缺 type 旧训练行的统一类型推断

# ---------------------------------------------------------------- 融合势力（G7/G8）
# 5093（StcSangvis_chip）不在盘时用 _SANGVIS_CHIP_FALLBACK（14 行，取自
# data/cdn/stc_package.zip 的 5093.stc）：chip_id → (电池数, 开发秒, 材料串,
# 特殊材料数)。列 8=dev_battery_num、列 9=dev_time、列 15=dev_item_value。
# 5095（StcSangvis_advance）5 行：等级 → (star1, star2, star3, unlock_lv)；
# 5097（StcSangvis_type）给 default_advance_lv 与 skills_max_lv。
SANGVIS_BATTERY_ITEM = 506
SANGVIS_ADVANCE_ITEM = 514
SANGVIS_SKILL_COIN_1 = 515
SANGVIS_SKILL_COIN_2 = 516
# 快速完成芯片开发的钻石价：game_config.sangvis_accelerate_chip_dev = 333，
# 官方单位未定案 → 暂按「剩余秒 / 333 向上取整」估算（S8 推断值，待实机对账）。
SANGVIS_CHIP_ACCELERATE = 333
# 5093（StcSangvis_chip）列 2 = unlock_furniture_level（从
# data/cdn/stc_package.zip 的 5093.stc 实解，14 行全量）。5093.json 不在盘时
# 用这张表做研发等级闸门；未知 chip 不拦（回 0）。
_SANGVIS_CHIP_UNLOCK_FALLBACK = {
    1001: 0, 1002: 1, 1003: 3, 1004: 5, 1005: 4,
    2003: 4, 2004: 5,
    3001: 0, 3002: 1, 3003: 2, 3004: 4, 3005: 3, 3006: 3,
    4001: 0,
}
# 重复进阶层级请求的短去抖：客户端在网络重试时会把同一 body 连发两次
# （requests.log:158722/158725 实证）；3 秒内的同单位请求视为重复，不再 +1。
SANGVIS_ADVANCE_DEBOUNCE = 3
_SANGVIS_ADVANCE_LAST = {}
_SANGVIS_ADVANCE_FALLBACK = {
    1: ("", "", "", 1),
    2: ("514:50", "", "", 10),
    3: ("514:70", "514:100", "", 30),
    4: ("514:100", "514:150", "514:300", 70),
    5: ("514:200", "514:300", "514:450", 90),
}
# 5096（StcSangvis_resolution，330 行 ×25 列）的 66 个 group（每组 lv 0..4）。
# 表不在盘时用它做「该单位是否有解析度配置」的校验；消耗仍以 5095 为准。
_SANGVIS_RESOLUTION_GROUPS = frozenset([
    100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113,
    114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127,
    128, 129, 130, 201, 202, 203, 204, 205, 206, 208, 209, 210, 211, 212,
    213, 214, 215, 216, 217, 218, 301, 302, 303, 304, 305, 306, 307, 308,
    309, 310, 801, 802, 803, 804, 805, 806, 807, 808,
])
# 融合势力技能训练轮廓（5001 里没有可直接引用的 sangvis 技能组；先按
# 1-5 级 0 秒 / 6-10 级 36000 秒，币种 item 515/516。全部集中在此常量，
# 实抓 5001 对应组后只改这里）。
_SANGVIS_SKILL_PROFILE = (
    (0, 0, 0), (0, SANGVIS_SKILL_COIN_1, 100),
    (0, SANGVIS_SKILL_COIN_1, 200), (0, SANGVIS_SKILL_COIN_1, 300),
    (0, SANGVIS_SKILL_COIN_1, 400), (36000, SANGVIS_SKILL_COIN_2, 100),
    (36000, SANGVIS_SKILL_COIN_2, 200), (36000, SANGVIS_SKILL_COIN_2, 300),
    (36000, SANGVIS_SKILL_COIN_2, 400), (36000, SANGVIS_SKILL_COIN_2, 500),
)


def _sangvis_chip_cfg(chip_id):
    """chip_id → 芯片研发配置 dict（缺表用 5093.stc 实解的回退值）。

    5093 列位（zip 内 .stc 头 + meta 字段串实解）：
      2=unlock_furniture_level、4=dev_specialitem_num、8=dev_battery_num、
      9=dev_time、15=dev_item_value。
    表不在盘时 `_SANGVIS_CHIP_FALLBACK` 提供 (battery, dev_time, item_value,
    special_num)，unlock 取 `_SANGVIS_CHIP_UNLOCK_FALLBACK`。
    """
    try:
        cid = int(chip_id)
    except (TypeError, ValueError):
        return {}
    for r in _stc_rows("5093"):
        try:
            if int(r[0]) == cid:
                return {"chip_id": cid,
                        "unlock": int(r[2] or 0),
                        "special_num": int(r[4] or 0),
                        "battery": int(r[8] or 0),
                        "dev_time": int(r[9] or 0),
                        "item_value": str(r[15] or "")}
        except (IndexError, TypeError, ValueError):
            continue
    fb = _SANGVIS_CHIP_FALLBACK.get(cid)
    if fb is None:
        return {}
    battery, dev_time, item_value, special = fb
    return {"chip_id": cid,
            "unlock": int(_SANGVIS_CHIP_UNLOCK_FALLBACK.get(cid, 0)),
            "special_num": int(special or 0),
            "battery": int(battery or 0),
            "dev_time": int(dev_time or 0),
            "item_value": str(item_value or "")}


def _sangvis_chip_info(chip_id):
    """chip_id → (battery, dev_time, item_value, special_num)。"""
    cfg = _sangvis_chip_cfg(chip_id)
    if not cfg:
        return None
    return (cfg["battery"], cfg["dev_time"], cfg["item_value"],
            cfg["special_num"])


def _sangvis_build_level(d):
    """资料室/建筑 902 的当前等级（研发芯片的 unlock_furniture_level 闸门）。"""
    for r in d.get("outhouse_establish_info") or []:
        if str(r.get("establish_type")) == "902":
            try:
                return int(r.get("establish_lv") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _sangvis_chip_acts(d):
    acts = d.get("sangvis_chip_research_act_info")
    if not isinstance(acts, list):
        acts = d["sangvis_chip_research_act_info"] = []
    return acts


def _sangvis_chip_owned(d, chip_id):
    for r in d.get("sangvis_chip_with_user_info") or []:
        if str(r.get("chip_id")) == str(chip_id):
            return True
    return False


def _sangvis_chip_payload(d, chip_id=0, action=None):
    """芯片开发类响应超集（响应键未实抓，见 ask unresolved）。"""
    return {"sangvis_chip_with_user_info":
                d.get("sangvis_chip_with_user_info", []),
            "sangvis_chip_research_action": action if action is not None
                else _sangvis_chip_acts(d),
            "sangvis_chip_research_act_info":
                d.get("sangvis_chip_research_act_info", []),
            "chip_id": int(chip_id or 0),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


def _sangvis_item_pairs(text):
    """5093 dev_item_value "30001:1,30002:2" → [(30001,1), ...]。"""
    out = []
    for part in str(text or "").split(","):
        kv = part.strip().split(":")
        if len(kv) == 2:
            try:
                out.append((int(kv[0]), int(kv[1])))
            except ValueError:
                continue
    return out


def _sangvis_quick_gem(seconds):
    """快速开发/完成芯片的钻石价（S8 推断：ceil(剩余秒 / 333)）。"""
    sec = max(0, int(seconds))
    return max(0, int(math.ceil(sec / float(SANGVIS_CHIP_ACCELERATE))))


@handler("Sangvis/developChip")
def sangvis_develop_chip(uid, req):
    """芯片开发（实抓 {"chip_id":4001,"if_quick":0}，requests.log:158152/158154）。

    G7：校验 5093；扣 item 506（Battery）× 列 8；材料列 15 形如
    "30001:1"——5000 表没有 30001 这个 item id，故只按请求
    selectItemNumMap 实扣，未给则只扣电池并留痕（ask unresolved）。
    写 sangvis_chip_research_act_info；if_quick=1 立即入库并按剩余时间扣钻石。
    响应回芯片整表 + act + chip_id 超集（响应键待实抓）。
    """
    raw = req.get("chip_id")
    if raw in (None, "", 0, "0"):
        raw = req.get("chipCfgId")
    try:
        chip_id = int(raw or 0)
    except (TypeError, ValueError):
        chip_id = 0
    try:
        quick = bool(int(req.get("if_quick") or 0))
    except (TypeError, ValueError):
        quick = False
    info = _sangvis_chip_info(chip_id)
    if info is None:
        state.log_note("Sangvis/developChip 未知 chip=%s req=%s"
                       % (chip_id, str(req)[:200]))
        return _sangvis_chip_payload(l1(), chip_id)

    battery, dev_time, item_value, _special = info

    def apply(d):
        if _sangvis_chip_owned(d, chip_id):
            return {"why": "owned", "act": None}
        acts = _sangvis_chip_acts(d)
        for a in acts:
            if isinstance(a, dict) and str(a.get("chip_id")) == str(chip_id):
                return {"why": "running", "act": a}
        # 902（资料室/研发建筑）等级闸门：SangvisChipCfg.UnlockBuildLevel。
        cfg = _sangvis_chip_cfg(chip_id)
        need_lv = int(cfg.get("unlock") or 0)
        have_lv = _sangvis_build_level(d)
        if have_lv < need_lv:
            return {"why": "build-level:%d<%d" % (have_lv, need_lv),
                    "act": None}
        have = _item_num(d, SANGVIS_BATTERY_ITEM)
        if have < battery:
            return {"why": "no-battery:%d<%d" % (have, battery), "act": None}
        # 材料：优先 selectItemNumMap（实扣），否则只记录 5093 的占位串
        raw_map = req.get("selectItemNumMap")
        pairs = []
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                try:
                    pairs.append((int(k), int(v)))
                except (TypeError, ValueError):
                    continue
        elif isinstance(raw_map, list):
            pairs = _sangvis_item_pairs(",".join(str(x) for x in raw_map))
        if not pairs:
            pairs = _sangvis_item_pairs(item_value)
        paid = []
        unresolved = []
        for iid, num in pairs:
            if num <= 0:
                continue
            if _item_num(d, iid) < num:
                unresolved.append(iid)
                continue
            state.add_item(d, iid, -num)
            paid.append((iid, num))
        state.add_item(d, SANGVIS_BATTERY_ITEM, -battery)
        now = state.now()
        end = now + max(0, dev_time)
        if quick:
            gems = _sangvis_quick_gem(dev_time)
            have_gem = int(state.ui(d).get("gem") or 0)
            take = min(have_gem, gems)
            if take:
                state.add_res(d, gem=-take)
            if take < gems:
                state.log_note("Sangvis/developChip 钻石不足：需 %d 有 %d 实扣 %d"
                               % (gems, have_gem, take))
            end = now
        act = {"id": state.next_id(d, "sangvis_chip_research_act_info"),
               "chip_id": str(chip_id), "user_id": state.ui(d).get("id"),
               "start_time": str(now), "end_time": str(end),
               "if_quick": 1 if quick else 0,
               "battery": battery, "materials": paid}
        if quick:
            owned = d.setdefault("sangvis_chip_with_user_info", [])
            if not any(str(r.get("chip_id")) == str(chip_id) for r in owned):
                owned.append({"user_id": state.ui(d).get("id"),
                              "chip_id": str(chip_id),
                              "dev_time": str(now),
                              "sangvis_with_user_id": "0",
                              "chip_slot": "0"})
        else:
            acts.append(act)
        return {"why": "", "act": act, "paid": paid,
                "unresolved": unresolved}

    res = state.mutate(apply, "Sangvis/developChip chip=%s quick=%s"
                             % (chip_id, quick))
    if not isinstance(res, dict):
        res = {"why": "err", "act": None}
    if res.get("why"):
        state.log_note("Sangvis/developChip 未落账 chip=%s 原因=%s"
                       % (chip_id, res["why"]))
    print("[sangvis] developChip chip=%s battery=%s dev_time=%s quick=%s "
          "materials=%s unresolved=%s %s"
          % (chip_id, battery, dev_time, quick, res.get("paid"),
             res.get("unresolved"), res.get("why")), flush=True)
    d = state.load()
    return _sangvis_chip_payload(d, chip_id)


@handler("Sangvis/finishDevelop")
def sangvis_finish_develop(uid, req):
    """芯片开发完成/快速完成（客户端 RequestSangvisChipResearchFinish）。

    到点后把 {user_id, chip_id, dev_time, sangvis_with_user_id:"0",
    chip_slot:"0"} 追加进 sangvis_chip_with_user_info（L1 实测 13 行、list），
    移除 act；if_quick=1 时按剩余时间扣钻石并立即入库。重复 finish 幂等。
    """
    raw = req.get("chip_id")
    if raw in (None, "", 0, "0"):
        raw = req.get("chipCfgId")
    try:
        chip_id = int(raw or 0)
    except (TypeError, ValueError):
        chip_id = 0
    try:
        quick = bool(int(req.get("if_quick") or 0))
    except (TypeError, ValueError):
        quick = False

    def apply(d):
        acts = _sangvis_chip_acts(d)
        act = None
        for a in acts:
            if isinstance(a, dict) and str(a.get("chip_id")) == str(chip_id):
                act = a
                break
        if act is None:
            return {"why": "owned" if _sangvis_chip_owned(d, chip_id)
                    else "no-act", "gems": 0}
        now = state.now()
        try:
            end = int(act.get("end_time") or 0)
        except (TypeError, ValueError):
            end = 0
        if not quick and end > now:
            return {"why": "not-due", "gems": 0, "act": act}
        gems = 0
        if quick and end > now:
            gems = _sangvis_quick_gem(end - now)
            have = int(state.ui(d).get("gem") or 0)
            take = min(have, gems)
            if take:
                state.add_res(d, gem=-take)
            if take < gems:
                state.log_note("Sangvis/finishDevelop 钻石不足：需 %d 有 %d "
                               "实扣 %d" % (gems, have, take))
        owned = d.setdefault("sangvis_chip_with_user_info", [])
        if not any(str(r.get("chip_id")) == str(chip_id) for r in owned):
            owned.append({"user_id": state.ui(d).get("id"),
                          "chip_id": str(chip_id), "dev_time": str(now),
                          "sangvis_with_user_id": "0", "chip_slot": "0"})
        acts.remove(act)
        return {"why": "", "gems": gems, "chip_id": chip_id}

    res = state.mutate(apply, "Sangvis/finishDevelop chip=%s quick=%s"
                             % (chip_id, quick))
    if not isinstance(res, dict):
        res = {"why": "err", "gems": 0}
    if res.get("why") not in ("", "owned"):
        state.log_note("Sangvis/finishDevelop chip=%s %s"
                       % (chip_id, res.get("why")))
    print("[sangvis] finishDevelop chip=%s quick=%s gems=%s %s"
          % (chip_id, quick, res.get("gems"), res.get("why")), flush=True)
    d = state.load()
    return _sangvis_chip_payload(d, chip_id)


# ---------------------------------------------------------------- 融合势力进阶/技能（G8）
def _sangvis_star(sangvis_id):
    """星级 = sangvis_id//1000 夹到 1..3（1001→1 普通 / 2001→2 精英 /
    3001→3 BOSS）。"""
    try:
        return min(3, max(1, int(sangvis_id) // 1000))
    except (TypeError, ValueError):
        return 1


def _sangvis_type_row(star):
    """5097 行：star3→BOSS(1) / star2→精英(2) / star1→普通(3)。"""
    want = {3: 1, 2: 2, 1: 3}.get(int(star or 1), 3)
    for r in _stc_rows("5097"):
        try:
            if int(r[0]) == want:
                return r
        except (IndexError, TypeError, ValueError):
            continue
    return None


def _sangvis_default_advance(sangvis_id):
    r = _sangvis_type_row(_sangvis_star(sangvis_id))
    try:
        return int(r[16] or 1)
    except (IndexError, TypeError, ValueError):
        return 1


def _sangvis_skill_max(sangvis_id, skill=1):
    """技能上限：5097 skills_max_lv（列 20）的非零最大值（BOSS 10 / 精英 5 /
    普通 5）。取不到回退 10。"""
    r = _sangvis_type_row(_sangvis_star(sangvis_id))
    if r is not None:
        try:
            vals = [int(x) for x in str(r[20] or "").split(",") if x]
            vals = [v for v in vals if v > 0]
            if vals:
                return max(vals)
        except (ValueError, TypeError):
            pass
    return 10


def _sangvis_advance_row(level):
    """5095 行 → (star1, star2, star3, unlock_lv)；缺表用回退。"""
    for r in _stc_rows("5095"):
        try:
            if int(r[0]) == int(level):
                return (str(r[1] or ""), str(r[2] or ""), str(r[3] or ""),
                        int(r[4] or 0))
        except (IndexError, TypeError, ValueError):
            continue
    return _SANGVIS_ADVANCE_FALLBACK.get(int(level))


def _sangvis_advance_cost(level, star):
    row = _sangvis_advance_row(level)
    if not row:
        return None
    text = row[star - 1] if 1 <= star <= 3 else ""
    if not text:
        return None
    pairs = _sangvis_item_pairs(text)
    return pairs[0] if pairs else None


def _sangvis_group_rows(sangvis_id):
    """5096（StcSangvis_resolution）里该单位的 0..4 级行。

    L1 sangvis_id（1001/2001/3001）→ 5096 的 group_id
    （1001→101 / 2001→201 / 3001→301，即 (id//1000)*100 + id%100）。
    表只用于校验/留痕（每级上限 4），不参与进阶消耗（消耗在 5095）。
    """
    try:
        sid = int(sangvis_id)
        # 3001 → 301 / 1001 → 101 / 2001 → 201（5096 的 group_id 段）
        gid = (sid // 1000) * 100 + (sid % 100)
        if not gid:
            gid = sid // 10
    except (TypeError, ValueError):
        return []
    out = []
    for r in _stc_rows("5096"):
        try:
            if int(r[1]) == gid:
                out.append(r)
        except (IndexError, TypeError, ValueError):
            continue
    if not out and gid in _SANGVIS_RESOLUTION_GROUPS:
        # 5096 不在盘：回 5 个等级占位（0..4），只用于校验/日志
        out = [(gid, lv) for lv in range(5)]
    return out


def _sangvis_row(d, key):
    for r in d.get("sangvis_with_user_info") or []:
        if str(r.get("id")) == str(key):
            return r
    return None


def _sangvis_in_team(d, key):
    for t in d.get("sangvis_team_with_user_info") or []:
        info = t.get("info") if isinstance(t, dict) else None
        if not isinstance(info, dict):
            continue
        for v in info.values():
            if isinstance(v, dict) and \
                    str(v.get("sangvis_with_user_id") or "0") == str(key) \
                    and str(key) not in ("", "0"):
                return True
    return False


@handler("Sangvis/advance")
def sangvis_advance(uid, req):
    """融合势力进阶（RequestSangvisSangvisAdvance）。实抓 body 只有
    {"sangvis_with_user_id":8686163}（requests.log:158722/158725）。

    按 5097 default_advance_lv + 5095 行推断目标等级：
      cur = max(L1.sangvis_advance, 默认等级)；cur>=5 → 拒绝；
      下一行 star{星级} 的 item 514 数量（星级 = sangvis_id//1000 夹 1..3）。
    目标锁定/在队/材料不足/C 该星级无 cost → 整单拒绝并留痕。响应回更新后的
    整行 + needBossPerform + 整表（响应键未定，先回超集）。
    """
    key = str(req.get("sangvis_with_user_id") or "")
    need_boss = bool(req.get("needBossPerform"))

    def apply(d):
        row = _sangvis_row(d, key)
        if row is None:
            return {"why": "no-sangvis"}
        now = state.now()
        prev = _SANGVIS_ADVANCE_LAST.get(key)
        if prev and now - prev[0] < SANGVIS_ADVANCE_DEBOUNCE:
            return {"why": "duplicate"}
        if str(row.get("is_locked") or "0") == "1":
            return {"why": "target-locked"}
        if _sangvis_in_team(d, key):
            return {"why": "in-team"}
        sid = row.get("sangvis_id")
        star = _sangvis_star(sid)
        try:
            cur = int(row.get("sangvis_advance") or 0)
        except (TypeError, ValueError):
            cur = 0
        cur = max(cur, _sangvis_default_advance(sid))
        target = cur + 1
        if target > 5:
            return {"why": "max-advance"}
        cost = _sangvis_advance_cost(target, star)
        if not cost:
            return {"why": "no-cost star=%d lv=%d" % (star, target)}
        iid, need = cost
        have = _item_num(d, iid)
        if have < need:
            return {"why": "no-item:%d<%d" % (have, need)}
        state.add_item(d, iid, -need)
        row["sangvis_advance"] = str(target)
        _SANGVIS_ADVANCE_LAST[key] = (now, target)
        return {"why": "", "old": cur, "new": target, "star": star,
                "item": iid, "paid": need, "row": row,
                "resolution_rows": len(_sangvis_group_rows(sid))}

    res = state.mutate(apply, "Sangvis/advance sv=%s" % key)
    if not isinstance(res, dict):
        res = {"why": "err"}
    if res.get("why"):
        state.log_note("Sangvis/advance 未落账 sv=%s 原因=%s"
                       % (key, res["why"]))
    print("[sangvis] advance sv=%s %s->%s star=%s item=%s paid=%s "
          "resolution_rows=%s needBoss=%s %s"
          % (key, res.get("old"), res.get("new"), res.get("star"),
             res.get("item"), res.get("paid"), res.get("resolution_rows"),
             need_boss, res.get("why")), flush=True)
    d = state.load()
    row = _sangvis_row(d, key)
    return {"sangvis_with_user": row or {},
            "sangvis_with_user_info": d.get("sangvis_with_user_info", []),
            "needBossPerform": need_boss,
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


def _sangvis_skill_plan(cur, to_level):
    """(总时长, 计时级数, {item_id: 数量})；越界 → None。"""
    if to_level <= cur or to_level > len(_SANGVIS_SKILL_PROFILE):
        return None
    dur, timed, coins = 0, 0, {}
    for lv in range(cur + 1, to_level + 1):
        t, iid, num = _SANGVIS_SKILL_PROFILE[lv - 1]
        dur += t
        if t > 0:
            timed += 1
        if iid and num:
            coins[iid] = coins.get(iid, 0) + num
    return dur, timed, coins


def _sangvis_upgrade_key(req):
    raw = req.get("sangvis_with_user_id")
    if raw in (None, "", 0, "0"):
        raw = req.get("currentSelectSangvis")
    if isinstance(raw, dict):
        raw = raw.get("sangvis_with_user_id") or raw.get("id") or 0
    key = str(raw or "")
    raw = req.get("skill")
    if raw in (None, "", 0, "0"):
        raw = req.get("currentSelectSkill")
    skill = 1
    if isinstance(raw, dict):
        raw = raw.get("skill") or raw.get("skill_index") or raw.get("id") or 1
    try:
        iv = int(raw)
        if 1 <= iv <= 3:
            skill = iv
    except (TypeError, ValueError):
        pass
    try:
        slot = int(req.get("upgrade_slot") or req.get("currentSlotId")
                   or req.get("slot") or 1)
    except (TypeError, ValueError):
        slot = 1
    try:
        to_level = int(req.get("skill_to_level") or req.get("to_level")
                       or req.get("target_level") or req.get("level") or 0)
    except (TypeError, ValueError):
        to_level = 0
    try:
        quick = bool(int(req.get("if_quick") or req.get("trainIfQuick") or 0))
    except (TypeError, ValueError):
        quick = False
    return key, skill, slot, to_level, quick


def _settle_sangvis_upgrade(d, slot, force_quick=False):
    acts = _upgrade_acts(d)
    for a in list(acts):
        if _upgrade_act_type(a) != "3" or \
                str(a.get("upgrade_slot")) != str(slot):
            continue
        try:
            due = int(a.get("end_time") or 0)
            timed = int(a.get("timed") or 0)
        except (TypeError, ValueError):
            due, timed = 0, 0
        if not force_quick and due > state.now():
            return "not-due"
        paid = _pay_quick_train(d, timed) if force_quick else 0
        _apply_sangvis_skill_act(d, a)
        acts.remove(a)
        return "done quick=%s timed=%d paid=%d" % (force_quick, timed, paid)
    return "no-act"


def _sangvis_upgrade_payload(d, key=0):
    row = _sangvis_row(d, key) if key else None
    return {"sangvis_with_user": row or {},
            "sangvis_with_user_info": d.get("sangvis_with_user_info", []),
            "upgrade_act_info": d.get(UPGRADE_ACT_KEY, []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


@handler("Sangvis/skillUpgrade")
def sangvis_skill_upgrade(uid, req):
    """融合势力技能训练开始（RequestSangvisSkillStartTraining 字段
    currentSelectSkill/currentSelectSangvis/currentSlotId）。

    写 upgrade_act_info type=3（G8）：end_time=now+Σ时长、timed=计时级数；
    训练币 item 515/516（5000: sangvis_skill_coin1/2），不足按持有点到为止；
    if_quick/全 0 秒立即置 skillN 并按 timed 扣 item 8。上限取 5097
    skills_max_lv。响应回整行+act 超集（响应键待实抓）。
    """
    key, skill, slot, to_level, quick = _sangvis_upgrade_key(req)
    try:
        raw = req.get("sangvis_with_user_id") or req.get("currentSelectSangvis")
        if isinstance(raw, dict):
            raw = raw.get("sangvis_with_user_id") or raw.get("id") or 0
        key_int = int(raw or 0)
    except (TypeError, ValueError):
        key_int = 0

    def apply(d):
        row = _sangvis_row(d, key)
        if row is None:
            return "no-sangvis"
        if str(row.get("is_locked") or "0") == "1":
            return "target-locked"
        if _sangvis_in_team(d, key):
            return "in-team"
        field = "skill%d" % skill
        try:
            cur = int(row.get(field) or 0)
        except (TypeError, ValueError):
            cur = 0
        cap = _sangvis_skill_max(row.get("sangvis_id"), skill)
        target = min(to_level or cur + 1, cap)
        if target <= cur:
            return "noop"
        plan = _sangvis_skill_plan(cur, target)
        if plan is None:
            return "no-cfg"
        dur, timed, coins = plan
        for iid, need in coins.items():
            have = _item_num(d, iid)
            take = min(have, need)
            if take:
                state.add_item(d, iid, -take)
            if take < need:
                state.log_note("Sangvis/skillUpgrade item %d 不足：需 %d 有 %d "
                               "实扣 %d" % (iid, need, have, take))
        acts = _upgrade_acts(d)
        for a in list(acts):
            if _upgrade_act_type(a) == "3" and \
                    str(a.get("upgrade_slot")) == str(slot):
                acts.remove(a)
        if dur <= 0 or quick:
            row[field] = str(max(cur, target))
            paid = _pay_quick_train(d, timed) if quick else 0
            # 立即完成不走 _apply_sangvis_skill_act，任务进度在这里补记
            # （口径同该函数：upgrade + upgrade_skill）。
            _quest_tick(d, "upgrade", "upgrade_skill")
            return "done quick=%s timed=%d coins=%s paid8=%d" % (
                quick, timed, coins, paid)
        acts.append({
            "user_id": state.ui(d).get("id"),
            "gun_with_user_id": "0", "skill": str(skill),
            "upgrade_slot": str(slot), "fairy_with_user_id": "0",
            "sangvis_with_user_id": key,
            "end_time": str(state.now() + dur), "type": "3",
            "to_level": str(target), "timed": str(timed), "dur": str(dur),
            "coins": json.dumps(coins, sort_keys=True)})
        return "start %d->%d dur=%d timed=%d coins=%s" % (
            cur, target, dur, timed, coins)

    res = state.mutate(apply, "Sangvis/skillUpgrade sv=%s skill=%s slot=%s"
                       % (key, skill, slot))
    state.log_note("Sangvis/skillUpgrade -> %s" % res)
    print("[sangvis] skillUpgrade sv=%s skill=%s slot=%s to=%s -> %s"
          % (key, skill, slot, to_level, res), flush=True)
    d = state.load()
    return _sangvis_upgrade_payload(d, key)


@handler("Sangvis/finishUpgrade")
def sangvis_finish_upgrade(uid, req):
    """融合势力技能训练正常完成（实抓 {"user_id":9900001,"upgrade_slot":1,
    "if_quick":0}，crashlog:129-135）。到点才结算 type=3；if_quick=1 走快速
    完成并扣 item 8。响应回整表+act 超集（响应键待实抓）。"""
    try:
        slot = int(req.get("upgrade_slot") or req.get("currentSlotId") or 1)
    except (TypeError, ValueError):
        slot = 1
    try:
        quick = bool(int(req.get("if_quick") or 0))
    except (TypeError, ValueError):
        quick = False
    res = state.mutate(lambda d: _settle_sangvis_upgrade(d, slot, quick),
                       "Sangvis/finishUpgrade slot=%s quick=%s"
                       % (slot, quick))
    state.log_note("Sangvis/finishUpgrade slot=%s -> %s" % (slot, res))
    d = state.load()
    return _sangvis_upgrade_payload(d, 0)


@handler("Sangvis/quickUpgrade")
def sangvis_quick_upgrade(uid, req):
    """融合势力技能训练快速完成：结算 type=3、按计时级数扣 item 8。"""
    try:
        slot = int(req.get("upgrade_slot") or req.get("currentSlotId") or 1)
    except (TypeError, ValueError):
        slot = 1
    res = state.mutate(lambda d: _settle_sangvis_upgrade(d, slot, True),
                       "Sangvis/quickUpgrade slot=%s" % slot)
    state.log_note("Sangvis/quickUpgrade slot=%s -> %s" % (slot, res))
    d = state.load()
    return _sangvis_upgrade_payload(d, 0)


@handler("Sangvis/duplicateIndex")
def sangvis_duplicate_index(uid, req):
    """融合演习（SangvisDuplicate）索引。空 body {}。

    客户端 RequestSangvisDuplicateHire::SuccessJsonHandleData(0x2825C00)——
    全库唯一读 'sangvis_duplicate_info' 的代码点（literal 28490，usage 槽
    0x7B19AA8）：
      · sangvis_duplicate_with_user：缺失/非数组/空 → LogBlue 后照常继续；
      · sangvis_duplicate_info：**对象**按 challenge_type 键（"1"/"2"/"3"），
        GameData.LoadSangvisHireData(0x21288D0) 逐行 new
        SangvisDuplicateData(.ctor 0x270F7BC)；
      · 根键 "1"/"2"/"3" = {"win_counter": int}，作为 .ctor 实参写各行
        winCount（0x2825E20-0x2825F74 三块 get_Int）。
    行键序（.ctor 逐键序，JSON 键≠类字段名）：id, sangvis_hiringteam_id,
    challenge_type, enemy_team_id, gun_in_allys, pass_time, is_night,
    map_type, map_code, default_team, award_item, item_cost, start_time,
    end_time；award_item 条目 {reward_type, reward_id, reward_num}。
    **奖励数值为本地移植定值**：tables2 全目录无 sangvis_duplicate 奖励表
    （仅 5016 duplicate_type），客户端也不查表（award_item 直接随行下发），
    见 SANGVIS_DUPLICATE_ROWS 注释。win 计数持久化在 L1 顶层
    sangvis_duplicate_win（官方 dump 无此键，本地移植新增）。
    """
    d = l1()
    wins = d.get("sangvis_duplicate_win") or {}
    with_user = d.get("sangvis_duplicate_with_user")
    if isinstance(with_user, list):
        with_user = [_sangvis_str_row(r) if isinstance(r, dict) else r
                     for r in with_user]
    else:
        with_user = []
    resp = {
        "sangvis_duplicate_with_user": with_user,
        "sangvis_duplicate_info": {
            str(k): _sangvis_duplicate_row(k) for k in (1, 2, 3)},
    }
    for k in ("1", "2", "3"):
        try:
            resp[k] = {"win_counter": int(wins.get(k) or 0)}
        except (TypeError, ValueError):
            resp[k] = {"win_counter": 0}
    return resp


# 融合演习三关配置（服务端定值，2026-10-24）：
# 客户端 SangvisDuplicateData..ctor 运行时反汇编（0x270F7BC）：
#   id/sangvis_hiringteam_id/challenge_type/enemy_team_id/pass_time/is_night/
#   maptype/start_time/end_time 走 get_Int（服务端统一回字符串，get_Int 可解析）；
#   gun_in_allys/gun_default_team 走 get_String → ',' Split → Int32.TryParse；
#   award_item 走 get_String，get_ListAwardItem 再按 ',' Split 成 List<string>，
#   GetItemIcon 每条按 ':' Split 成 type:id:num；
#   item_cost 走 get_String → ':' Split → 必须两段（costItemID:costItemAmount）。
#   2026-10-26 实机反汇编复核（tools/_dis_va.py，GF_VA=0x270f7bc）：
#   .ctor 内 0x270fd50 imm16=0x3a（':'），随后两次 Int32::Parse；
#   旧写法 "0;0" 必抛 FormatException→Number.ParseInt32→SangvisDuplicateData..ctor
#   （crashlog.txt:13126），三行构造失败→GameData 列表空→面板空/NRE。
#   **costItemID 不是“只看显示”的字段**（2026-10-28 实机 + 反汇编闭环）：
#   .ctor 在 0x270fda4 把首段 Parse 到行+0x60；LoadSangvisHireData 在
#   0x2128bdc 执行 `str w20,[x19,#0xa0]` 把它写进 **UserInfo.sangvisBpCode**
#   （默认值 603 来自 UserInfo::.cctor 0x377d380，会被这行覆盖）。
#   get_sangvisBpFree(0x3780334)=GameData::GetItem(sangvisBpCode)。
#   旧值 "0:0" ⇒ sangvisBpCode=0 ⇒ GetItem(0)=0 ⇒ 顶栏「基础势能 0 / 超导势能 0」，
#   出击被客户端静默拦下（round_i1_1.png；即便 user_info 注入 603，重进
#   融合演习 2 秒内又被 LoadSangvisHireData 重置为 0）。
#   因此 item_cost 必须是 "603:<cost>"：603=基础势能道具（契约 §3.1），
#   第二段是卡片「出击」上显示的 ⚡ 消耗数（round_i1_1.png 三卡均为 3）。
# reward_type 只有两种合法值（GetItemIcon 0x250DBD4）：
#   1 → 5000 StcItem（ItemInfo，显示持有量）；2 → 5087 StcGift_item。
# 奖励 id/类型定案（docs/FUSION_BATTERY_CONTRACT.md §2.3，PC 5000/5087 直读
# + 官方 samples.json 的 item_with_user_info/gift_with_user_info 交叉验证）：
#   突击成长存储碟 = 2:400001（5087 gift，gift_item-10400001）
#   开发培养皿     = 1:514    （5000 item，sangvis_advance_item）
#   初级训练密钥   = 1:515    （5000 item，sangvis_skill_coin1）
#   高级训练密钥   = 1:516    （5000 item，sangvis_skill_coin2）
# 三卡 = ctype1 固定 / ctype2 固定 / ctype3 二选一（award_item 两段）。
# 数量 10/6/70 只来自 PLAN_9 的 PC 截图（表里没有 duplicate 奖励表，
# 契约 §2.4 标 unconfirmed），验收时按截图逐卡对照。
# 三关难度递增（敌方等级）；时间窗用固定宽窗（常开）。
# 2026-10-26 实机：enemy_team_id 22001/22002/22003 在客户端 EnemyTeamInfo
# 表里不存在（logcat「铁血养成副本缺少id数据EnemyTeamInfo22001」，
# MissionSelectionSangvisSimDungeonBoxController.LoadEnemyInfo 与
# OnClickAutoFormation→GF.Battle.Gun..ctor NRE）。改用 5002 表中实际
# 出现的敌方队伍 id 29/30/31（handler 注释里 mission 11 spot 153 = 29）。
# gun_in_allys / default_team 都是 **STC 5004（Cmd.StcGun_in_ally）的行 id
# 逗号串**，不是 5231 的 gun_id，也不是 5061 的队伍 id（2026-10-27 运行时
# 反汇编 + 实机定案）：SangvisDuplicateData..ctor 把同名字段 Split(',') 成
# List<int>（0x270f998），MissionSelectionSangvisSimDungeonBoxController.
# OnClickAutoFormation 再逐个 GameData.listAllyGun.GetDataById(id)（0x250aec8）
# 构造 GF.Battle.Gun。客户端第一次点时先 LoadStream 出 5004（logcat
# “stcGun_in_allyList文件流加载完成”），随后 id0 查不到 → “id0不在AllyGunCfg中”，
# 自动编成拿到 null → Gun..ctor NRE。故必须给真实行 id。
# 取值与 5061 第 110 行（LoadSangvisHireData 固定 GetDataById(0x6e=110) 的队伍）
# 的 guns 列一致：718,719,720,721,722（5004 满级 100 级五枪，位置 1..5）。
SANGVIS_DUPLICATE_GUNS = "718,719,720,721,722"
SANGVIS_DUPLICATE_ROWS = {
    1: {"id": 1, "sangvis_hiringteam_id": 0, "challenge_type": 1,
        "enemy_team_id": 29, "gun_in_allys": SANGVIS_DUPLICATE_GUNS,
        "pass_time": 0, "is_night": 0, "map_type": 0, "map_code": 0,
        "default_team": SANGVIS_DUPLICATE_GUNS,
        "award_item": [
            {"reward_type": 2, "reward_id": 400001, "reward_num": 10},
        ],
        "item_cost": "603:3", "start_time": 1600000000, "end_time": 2000000000},
    2: {"id": 2, "sangvis_hiringteam_id": 0, "challenge_type": 2,
        "enemy_team_id": 30, "gun_in_allys": SANGVIS_DUPLICATE_GUNS,
        "pass_time": 0, "is_night": 0, "map_type": 0, "map_code": 0,
        "default_team": SANGVIS_DUPLICATE_GUNS,
        "award_item": [
            {"reward_type": 1, "reward_id": 514, "reward_num": 6},
        ],
        "item_cost": "603:3", "start_time": 1600000000, "end_time": 2000000000},
    3: {"id": 3, "sangvis_hiringteam_id": 0, "challenge_type": 3,
        "enemy_team_id": 31, "gun_in_allys": SANGVIS_DUPLICATE_GUNS,
        "pass_time": 0, "is_night": 1, "map_type": 0, "map_code": 0,
        "default_team": SANGVIS_DUPLICATE_GUNS,
        "award_item": [
            {"reward_type": 1, "reward_id": 515, "reward_num": 70},
            {"reward_type": 1, "reward_id": 516, "reward_num": 70},
        ],
        "item_cost": "603:3", "start_time": 1600000000, "end_time": 2000000000},
}


# ---------------------------------------------------------------- 融合势力解析（Sangvis/resolution）
# 实抓（mission_bodies.log:12292 @10:42:26，**全库唯一一次真实请求**；
# requests.log:138757/138759 是同一次请求的 POST 行 + handler 结果行）：
#   {"sangvis_with_user_id":12557150,"sangvis_list":[12096932]}
# 请求类字段（clsfields --exact RequestAddSangvisResolution，meta 12095）：
# sangvisId / materials → 序列化为 sangvis_with_user_id / sangvis_list。
# L1 佐证：12557150 与 12096932 同为 sangvis_id 2008 → sangvis_list 是**被吃的
# 副本实例 id**。
#
# **响应不需要任何键（明文 ack []）**：客户端
# RequestAddSangvisResolution::SuccessHandleData（meta 95653）方法体磁盘加密，
# 内存 dump tools/_seg_6.bin 偏移 0x370e2c 反汇编得：
#   WWW::get_text(0x5d167b4) → ConnectionController::CheckONE(0x27ab950)
#   → 失败 0x3370ef8 `tbz w0,#0 → 0x337107c` 直接 ret；成功路径只做本地动作
#   （materials[0] 计数 +1、SangvisGun::set_resolutionLevel(lv+1)），
#   **整个方法体的 bl 目标里没有任何 JsonData 方法**（无 0x5c2xxxx 段）、也没有
#   Package::GetPackage(0x2793904) ⇒ 本端点不解析响应体。所以：
#   · 必须同时进 gfserver.PLAIN_ACK_ROUTES 并回 []，否则 CheckONE 失败
#     （弹「程序运行错误」，crashlog:11054-11068，condition="Sangvis/resolution"）
#     且本地 +1 不执行 → 回调里 `resolutionEffect[resolutionLevel-1]` 下标 -1 →
#     IndexOutOfRangeException（crashlog:11080-11084；反汇编 78377 在 0x31a4310
#     `mov w1,#4` + InitializeArray 造 4 元素 resolutionEffect、0x31a44f4
#     `sub w9,w23,#1` / 0x31a4500 `b.lo` / 0x31a4504 越界 raise）；
#   · **不要**为了「补列表」而把响应做成带 sangvis_list 的对象——本端点不走
#     Package::GetPackage（sangvis_list 只在通用回包应用器 meta 66565 里读），
#     加了也没用。
SANGVIS_RESOLUTION_MAX = 4      # 解析度上限（依据见 _sangvis_resolution_max）


def _sangvis_resolution_max():
    """解析度等级上限。表在盘上就用表，不在就用默认 4。

    默认值 4 的依据（三方一致，都不依赖 server/data/stc）：
      ① stc 5096 = Cmd.StcSangvis_resolution（330 行 25 列），
         `python tools/stc_table_extract.py --dump 5096` 解析后统计：
         **66 个 group 的最大 lv 全部是 4**（每组最大 lv 取值分布 = {4: 66}），
         且 unlock_num 在 lv1..4 都是 1（每升 1 级吃 1 个副本）；
      ② 客户端 CombineController.RequestAddSangvisResolutionHandle（meta 78377）
         造的是 **4 元素** resolutionEffect 数组、下标取 resolutionLevel-1
         → 等级有效范围 1..4；
      ③ L1 实测 134 行的 sangvis_resolution_level 最大就是 4。
    5096 的 group_id（100..1xx）与 L1 的 sangvis_id（如 2008）不是同一命名空间，
    但既然每组上限都是 4，就不需要这个映射。
    """
    mx = 0
    try:
        rows = stc("5096")
    except OSError:
        rows = None
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    for r in rows or []:
        try:
            mx = max(mx, int(r[2] or 0))          # 列 2 = lv
        except (IndexError, TypeError, ValueError):
            continue
    return mx or SANGVIS_RESOLUTION_MAX


@handler("Sangvis/resolution")
def sangvis_resolution(uid, req):
    """融合势力（铁血）解析度提升。请求（实抓，见本节顶部注释）：
      {"sangvis_with_user_id":12557150,"sangvis_list":[12096932]}

    **响应 = 明文 ack []**（已挂 gfserver.PLAIN_ACK_ROUTES）。客户端不解析响应
    体，回 '#'+gzip 会 CheckONE 失败 → 弹「程序运行错误」且本地 +1 不执行 →
    回调 `resolutionEffect[resolutionLevel-1]` 下标 -1 → IndexOutOfRangeException。

    落账（契约 rules②）：吃 sangvis_list 里的副本（从 sangvis_with_user_info
    删除）+ 目标 `sangvis_resolution_level` 与 `sangvis_resolution` 各 +1
    —— L1 实测 134 行里这两列的取值分布**完全一致**
    （{4:78, 0:44, 1:9, 3:2, 2:1}），所以两个一起加；等级按
    _sangvis_resolution_max() 封顶（本档 = 4）。

    边界（全部整单不改动 + 留痕）：目标不存在 / 目标锁定 / sangvis_list 为空 /
    副本不存在 / 副本锁定 / 副本就是目标自身 / 已达等级上限。
    """
    key = str(req.get("sangvis_with_user_id") or "")
    raw = req.get("sangvis_list")
    if isinstance(raw, dict):
        raw = list(raw.keys())
    elif not isinstance(raw, list):
        raw = [raw] if raw else []
    foods = []
    for x in raw:
        k = str(x.get("sangvis_with_user_id") if isinstance(x, dict) else x)
        if k and k not in ("", "0") and k not in foods:
            foods.append(k)

    def find(rows, k):
        for r in rows:
            if isinstance(r, dict) and str(r.get("id")) == k:
                return r
        return None

    def apply(d):
        rows = d.get("sangvis_with_user_info")
        if not isinstance(rows, list):
            return "no-table"
        target = find(rows, key)
        if target is None:
            return "no-target"
        if str(target.get("is_locked") or "0") == "1":
            return "target-locked"
        if not foods:
            return "no-material"
        for k in foods:
            if k == key:
                return "self-food"
            hit = find(rows, k)
            if hit is None:
                return "missing-food:%s" % k
            if str(hit.get("is_locked") or "0") == "1":
                return "locked-food:%s" % k
        try:
            lv = int(target.get("sangvis_resolution_level") or 0)
        except (TypeError, ValueError):
            lv = 0
        mx = _sangvis_resolution_max()
        if lv >= mx:
            return "max-level:%d" % mx
        for k in foods:                       # 吃掉的副本从表里移除
            for i, r in enumerate(rows):
                if isinstance(r, dict) and str(r.get("id")) == k:
                    rows.pop(i)
                    break
        try:
            val = int(target.get("sangvis_resolution") or 0)
        except (TypeError, ValueError):
            val = lv
        target["sangvis_resolution_level"] = str(lv + 1)
        # 两列在 L1 里始终相等；取 max 保单调，不把脏数据写成降级
        target["sangvis_resolution"] = str(max(val, lv) + 1)
        return "lv=%d eaten=%d" % (lv + 1, len(foods))

    res = state.mutate(apply, "Sangvis/resolution target=%s food=%s"
                             % (key, foods))
    state.log_note("Sangvis/resolution target=%s food=%s -> %s"
                   % (key, foods, res))
    print("[sangvis] resolution target=%s food=%s -> %s" % (key, foods, res),
          flush=True)
    return []


# ---------------------------------------------------------------- 融合势力（Sangvis）补齐批
# 本批 11 条（ROUTE_COVERAGE.md:193-203 的 Sangvis 缺口）。信封判据沿用项目定案：
# 方法名以 SuccessHandleData 结尾 = 明文 ack（CheckONE 只认 "[]"），以
# SuccessJsonHandleData 结尾 = '#'+gzip 信封。每条 handler 的 docstring 里写明
# 该条自己的 meta/VA 实证，不在此处重复。


def _sangvis_fix_duration():
    """铁血修复时长（秒）：取 game_config `fix_time_sangvis` 首项（=10800）。

    客户端 `SangvisGun::GetFixDuration`（VA 0x315e8ac，本轮 re2_dis 实跑）读
    `fix_time_sangvis`(0x7989838) 与 `fix_time_sangvis2`(0x7a32ba0) 两条配置，
    再按 `basicSangvisTypeData` 的 mp_fix_ratio 等系数做「基值 + 二次项」合成
    （0x315ed84-0x315ed98：`s1 = basic[0x44] * s11 * missing / maxLife`）。
    **服务端拿不到 maxLife**（L1 sangvis 行无 max_life 字段、server/data/stc 也
    没有等级→生命上限表，同 dorm_gift_to_sangvis 的 blocked 注释
    handlers.py:33659），所以无法按缺失比例缩放 —— 只取配置基值 10800 秒，
    与 Gun 侧 fixcost.fallback_duration 的「退化近似」同性质。
    """
    text = ""
    try:
        for row in stc("game_config_info"):
            if str(row.get("parameter_name")) == "fix_time_sangvis":
                text = str(row.get("parameter_value") or "")
                break
    except (OSError, ValueError, AttributeError):
        text = ""
    head = text.split(",")[0].strip()
    try:
        sec = int(float(head))
    except (TypeError, ValueError):
        sec = 0
    return sec if sec > 0 else 10800


def _sangvis_fix_settle(l1):
    """结算到期的铁血修复：`fix_end_time` 已过 → life 写满并摘掉对应 act 行。

    与 settle_fixes（handlers.py:16636，人形版）同构，但只遍历
    sangvis_with_user_info、只摘 `sangvis_with_user_id` 命中的 act 行，
    互不误伤（人形行没有 sangvis_with_user_id 键，str(None) 不会匹配）。
    **不接入 Index/index**：登录结算点在本模块之外（gfserver.py:2672 只调
    handlers.settle_fixes_now），按本 ask 硬规则不动其他模块 —— 故铁血修复
    只在进入本族端点时惰性结算，见返回值里的 open 说明。
    """
    now = state.now()
    n = 0
    done = set()
    for s in l1.get("sangvis_with_user_info") or []:
        try:
            end = int(s.get("fix_end_time") or 0)
            life = int(s.get("life") or 0)
        except (TypeError, ValueError):
            continue
        if end and end <= now and life < FIX_LIFE_FULL:
            s["life"] = str(FIX_LIFE_FULL)
            done.add(str(s.get("id")))
            n += 1
    if done:
        l1["fix_act_info"] = [r for r in _fix_rows(l1)
                              if str(r.get("sangvis_with_user_id")) not in done]
    return n


def _sangvis_fix_slots(l1):
    """`fix_act_info` 里属于铁血的槽位行 → [row]（按 fix_slot 升序）。

    判定：行内 sangvis_with_user_id 非空且非 "0"/"None"（人形行没有该键）。
    """
    out = []
    for r in _fix_rows(l1):
        if not isinstance(r, dict):
            continue
        sid = str(r.get("sangvis_with_user_id") or "")
        if sid and sid != "0":
            out.append(r)
    out.sort(key=lambda r: _fi_int(r.get("fix_slot"), 0))
    return out


def _sangvis_fix_complete(l1, slot, pay):
    """把第 `slot` 号铁血修复槽位立刻完成（pay=True 时扣 1 张快速修复契约）。

    返回完成的实例 id（str）或 None。槽位行缺失时回 None（不改状态）——
    铁血与人形共用 fix_act_info，槽位号是客户端 FixAction 列表的全局编号，
    不能像人形版那样按 fix_end_time 升序兜底（会抢到人形槽位）。
    """
    now = state.now()
    hit = None
    for r in _sangvis_fix_slots(l1):
        if _fi_int(r.get("fix_slot"), 0) == slot:
            hit = r
            break
    if hit is None:
        return None
    want = str(hit.get("sangvis_with_user_id"))
    for s in l1.get("sangvis_with_user_info") or []:
        if str(s.get("id")) == want:
            s["fix_end_time"] = str(now)
            s["life"] = str(FIX_LIFE_FULL)
            break
    else:
        # 槽位行指向已不存在的实例：只摘行，不扣券（没有任何东西被修好）
        _fix_rows(l1).remove(hit)
        return None
    _fix_rows(l1).remove(hit)
    if pay:
        state.add_item(l1, QUICK_FIX_ITEM, -1)
    return want


def _sangvis_fix_ids(req):
    """`fix_sangvis_list` → [实例 id 字符串]。

    结构实证（`RequestSangvisFixStart::Request` meta 95622 / VA 0x2827380，
    本轮 keyscan+dis_one 实跑）：`0x0282742c WritePropertyName('fix_sangvis_list')`
    → `WriteObjectStart` → 按 `get_Count` 循环，每轮
    `0x028274b0 bl 0x59550bc`（字典取第 i 个 key，int）→
    `0x028274c0 bl 0x4a29c70`（Int32.ToString）→ `WritePropertyName`，
    再 `0x02827504 bl 0x59693f4` 取值 → `[x23+0x18]` → `JsonWriter::Write`。
    即 **{实例 id: <值>} 的字典**，键就是 sangvis 实例 id —— 与 Gun/fixGuns
    的 `fix_guns={人形实例 id: 1}`（handlers.py:16802）同构，值内容本地移植忽略。
    """
    raw = req.get("fix_sangvis_list")
    if not isinstance(raw, dict):
        return []
    out = []
    for k in raw:
        key = str(k).strip()
        if key and key not in ("0", "None"):
            out.append(key)
    return out


@handler("Sangvis/fix")
def sangvis_fix(uid, req):
    """铁血（融合势力）修复开始。

    信封：**plain** —— `RequestSangvisFixStart::SuccessHandleData`（meta 95623 /
    VA 0x28276d4）本轮 dis_one 实跑：`0x02827764 bl WWW::get_text` →
    `0x02827798 bl ConnectionController::CheckONE` → 必须 return [] 且进
    PLAIN_ACK_ROUTES（脚本统一接线）。

    请求键（`RequestSangvisFixStart::Request` meta 95622 / VA 0x2827380，
    本轮 `GF_META=memfix python tools/keyscan.py 95622 --all` 实跑）：
      `fix_sangvis_list`(0x0282742c) —— {实例 id: <值>}，见 _sangvis_fix_ids；
      `if_quick`(0x02827580) —— int，1 = 勾了「快速修复」。
    响应键：无（明文 ack）。

    落账口径**照抄 Gun/fixGuns**（handlers.py:16794）：
      · if_quick=1 → `fix_end_time=now` + life 写 FIX_LIFE_FULL 哨兵 + 扣 1 张
        快速修复契约（QUICK_FIX_ITEM=4）；不写 act 行；
      · if_quick=0 → `fix_end_time=now+_sangvis_fix_duration()` + 写一条
        `fix_act_info` 行，到期由 _sangvis_fix_settle 补满。
    act 行 schema 由 `FixAction::.ctor`（VA 0x3179ff8，本轮 re2_dis 实跑）
    逐键定案 —— **三键都无 Contains 守卫，缺键直接 NRE**：
      0x317a078 get_Item('fix_slot') → 0x317a090 get_Int
      0x317a0b8 get_Item('gun_with_user_id') → 0x317a0d0 get_Long
      0x317a0f8 get_Item('start_time') → 0x317a110 get_Int
    铁血行另加 0x317a140 get_Item('sangvis_with_user_id') → get_Long，
    非 0 时 0x317a160 覆盖实例 id 并 0x317a164 置 isSangvis=1。
    所以铁血行**必须同时写 gun_with_user_id="0"**（否则 ctor 在
    gun_with_user_id 那步就 NRE），start_time 写到期时刻（同 Gun 侧
    handlers.py:16856 的理由：客户端把 start_time 当收枪时刻）。
    **不扣四资源**：铁血修复成本公式（`SangvisGun::GetFixInformation`
    VA 0x315e498）要 `basicSangvisTypeData` 与 maxLife，服务端两者都不可得，
    与 Vehicle/fix（handlers.py:29950「成本不扣」）同口径 —— 扣错会让重登
    回滚并弹错。
    """
    _ensure_plain_ack("Sangvis/fix")
    if_quick = _fi_int(req.get("if_quick"), 0)
    ids = _sangvis_fix_ids(req)
    if not ids:
        state.log_note("Sangvis/fix 空 fix_sangvis_list req=%r" % (req,))
        return []
    want = set(ids)
    now = state.now()
    dur = _sangvis_fix_duration()

    def apply(l1):
        _sangvis_fix_settle(l1)
        hit = 0
        for s in l1.get("sangvis_with_user_info") or []:
            if str(s.get("id")) not in want:
                continue
            hit += 1
            rows = _fix_rows(l1)
            # 同一实例重复开工（或先普通修后快速修）：先摘掉旧行，
            # 避免同一 id 占两个槽位 / 快速修完还留着幽灵倒计时槽。
            rows[:] = [r for r in rows
                       if str(r.get("sangvis_with_user_id")) != str(s.get("id"))]
            if if_quick:
                s["fix_end_time"] = str(now)
                s["life"] = str(FIX_LIFE_FULL)
                continue
            end = now + dur
            s["fix_end_time"] = str(end)
            slot = _free_fix_slot(l1)
            if slot is None:
                continue
            rows.append({"fix_slot": str(slot),
                         "gun_with_user_id": "0",
                         "sangvis_with_user_id": str(s.get("id")),
                         "start_time": str(end)})
        if if_quick and hit:
            state.add_item(l1, QUICK_FIX_ITEM, -hit)
        return hit

    n = state.mutate(apply, "Sangvis/fix ids=%s quick=%s" % (sorted(want),
                                                            if_quick))
    state.log_note("Sangvis/fix ids=%d 命中=%s quick=%s dur=%ss"
                   % (len(want), n, if_quick, dur))
    return []


@handler("Sangvis/fixFinish")
def sangvis_fix_finish(uid, req):
    """铁血修复完工 / 快速完成。

    信封：**plain** —— `RequestSangvisFixFinish::SuccessHandleData`（meta 95632 /
    VA 0x2827200）本轮 dis_one 实跑：`0x02827284 bl WWW::get_text` →
    `0x028272c4 b ConnectionController::CheckONE` → 必须 return [] 且进
    PLAIN_ACK_ROUTES。

    请求键（meta 95631 / VA 0x2826fb4，本轮 keyscan 实跑）：
      `fix_slot`(0x02827064) —— int，修复槽位号；
      `if_quick`(0x028270b0) —— int。
    响应键：无（明文 ack）。

    与 Gun 族的关键差异：铁血**没有**独立的 quickFix 路由。客户端
    `FixAction::RequestQuickFinish`（VA 0x317a248）在 isSangvis 分支里直接
    `0x0317a2e8 bl 0x2826f10 RequestSangvisFixFinish::.ctor(slot, 1)`
    —— 即「快速完成」= 本端点 + if_quick=1。所以：
      · if_quick=1 → 立刻完成该槽位 + 扣 1 张快速修复契约；
      · if_quick=0 → 领取自然到期，**不扣券**（同 Gun/fixFinish 的理由：
        自然到期本来就不该扣）。
    槽位 → 实例的映射只认 `fix_act_info` 里 sangvis_with_user_id 命中的行；
    行缺失即回 [] 不改状态（不按 fix_end_time 兜底，理由见 _sangvis_fix_complete）。
    """
    _ensure_plain_ack("Sangvis/fixFinish")
    slot = _fi_int(req.get("fix_slot"), 1)
    pay = bool(_fi_int(req.get("if_quick"), 0))

    def apply(l1):
        _sangvis_fix_settle(l1)
        return _sangvis_fix_complete(l1, slot, pay)

    got = state.mutate(apply, "Sangvis/fixFinish slot=%s quick=%s"
                       % (slot, pay))
    if got:
        state.log_note("Sangvis/fixFinish slot=%s -> 实例 %s quick=%s"
                       % (slot, got, pay))
    else:
        state.log_note("Sangvis/fixFinish slot=%s 无对应铁血槽位（未改动）" % slot)
    return []


@handler("Sangvis/collectList")
def sangvis_collect_list(uid, req):
    """铁血图鉴收集列表。

    信封：**json** —— `RequestSangvisIllusInfos::SuccessJsonHandleData`
    （meta 95677 / VA 0x282b5c0）本轮 dis_one 实跑：`0x0282b660 bl
    JsonData::Contains` → `tbz w0,#0 → 0x282b7ac`（缺键整段跳过）→
    `0x0282b680 JsonData::get_Item` → 循环 `get_Item(i)` + `get_Int`。

    请求键：`user_id`（`Request` meta 95676 / VA 0x282b41c，本轮
    `GF_META=memfix python tools/keyscan.py 95676 --all` 实跑 → KEY 'user_id'
    0x0282b4c4）。类字段 gunTagsList/needBossList（clsfields --exact
    RequestSangvisIllusInfos → F: gunTagsList, needBossList）未出现在键名里，
    不采信。
    响应键：`sangvis_collect_info` —— 必须是 **JSON 数组**，元素为 **int**
    （0x282b6c0 get_Item(index) 后 0x282b6d8 直接 get_Int，无二级 get_Item）。
    数据源 = L1 `sangvis_capture_collect_info`（实测 48 项，元素是字符串
    "1001"/"2003"…），这里转成 int 下发；非数字项丢弃（客户端 get_Int 会抛）。
    URL↔类绑定硬证据：RequestUrls 字段表第 397 项 = SangvisIllusInfos，
    对应 `tools/_simrecon_requrls_map.out:396 static+0xc68 'Sangvis/collectList'`。
    """
    d = state.load()
    out = []
    for x in d.get("sangvis_capture_collect_info") or []:
        try:
            out.append(int(str(x).strip()))
        except (TypeError, ValueError):
            continue
    return {"sangvis_collect_info": out}


@handler("Sangvis/contract")
def sangvis_contract(uid, req):
    """铁血誓约（契约）。

    信封：**json** —— `RequestSangvisContract::SuccessJsonHandleData`（meta 95738 /
    VA 0x2825070）本轮 dis_one 实跑，**响应键无 Contains 守卫**：
    `0x02825190 JsonData::get_Item('soul_bond_time')` → `0x02825198 cbnz x20` /
    `0x0282519c bl 0x1d37280`（null 即抛 NRE）→ `0x028251a8 get_Int` →
    `0x028251bc str w20,[x21,#0x48]`。所以响应**必须是对象且顶层含 int 型
    `soul_bond_time`**，否则必崩。
    请求键：`sangvis_with_user_id`（`Request` meta 95737 / VA 0x2824ec4，本轮
    keyscan 实跑 → KEY 0x02824f6c）；类字段只有 gun
    （clsfields --exact RequestSangvisContract → F: gun）。
    响应键：`soul_bond_time`（必需，int）+ 同 Gun/contract 的超集
    （sangvis_with_user_info / item_with_user_info / user_info）供本地刷新。

    语义照抄 Gun/contract（handlers.py:32112）并换表：
      · 已 soul_bond=1 → 幂等返回现状（不重复扣戒指、不重复翻倍上限）；
      · 否则置 soul_bond=1、soul_bond_time=now、favor_toplimit ×2、扣戒指(item 7)。
    客户端 0x02825124 `UserInfo::get_ring` → `0x0282515c set_ring(ring-1)` 与
    0x0282517c `strb 1,[x21+0x44]`（置誓约标志）逐条对应，与 Gun 版反汇编同构。
    """
    key = str(req.get("sangvis_with_user_id") or "")

    def apply(d):
        row = _sangvis_row(d, key)
        if row is None:
            return None
        if str(row.get("soul_bond") or "0") == "1":
            return row                  # 已誓约：幂等
        row["soul_bond"] = "1"
        row["soul_bond_time"] = str(state.now())
        try:
            row["favor_toplimit"] = str(
                int(row.get("favor_toplimit") or 0) * 2)
        except (TypeError, ValueError):
            pass
        ring = None
        for it in d.get("item_with_user_info") or []:
            if str(it.get("item_id")) == "7":
                ring = it
                break
        if ring is not None and int(ring.get("number") or 0) > 0:
            ring["number"] = str(int(ring.get("number") or 0) - 1)
        else:
            state.log_note("Sangvis/contract 无戒指仍放行 sv=%s ring=%s"
                           % (key, "缺行" if ring is None
                              else ring.get("number")))
        return row

    out = state.mutate(apply, "Sangvis/contract sv=%s" % key)
    d = state.load()
    row = _sangvis_row(d, key) or {}
    if out is None:
        state.log_note("Sangvis/contract 未找到实例 sv=%s" % key)
    # soul_bond_time 必须存在且可转 int（客户端 get_Int 无守卫）
    try:
        sbt = int(row.get("soul_bond_time") or 0)
    except (TypeError, ValueError):
        sbt = 0
    return {"soul_bond_time": sbt,
            "sangvis_with_user": row,
            "sangvis_with_user_info": d.get("sangvis_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


@handler("Sangvis/changeSkin")
def sangvis_change_skin(uid, req):
    """铁血换装。

    信封：**plain** —— `RequestSangvisChangeSkin::SuccessHandleData`（meta 95671 /
    VA 0x2822444）方法名以 SuccessHandleData 结尾（项目定案判据），方法体在磁盘上
    是密文（本轮 `python tools/dis_one.py 95671` 只打出方法头、无指令行）→
    必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键：`sangvis_with_user_id` / `skin_id`。类字段实证 gun/skin
    （clsfields --exact RequestSangvisChangeSkin → F: gun, skin），键名按同族
    实测口径：Dorm/changeSkin 实抓 {gun_with_user_id, skin_id}
    （handlers.py:27420），Fairy/changeSkin 实抓 {fairy_with_user_id, skin_id}
    （handlers.py:16237）。
    响应键：无（明文 ack）。

    必须落库：L1 sangvis_with_user_info 行确有 `skin` 字段（save-2184747 实测
    221 行、取值 "0"/"1"），不写就重登回滚（同 Dorm/changeSkin 的实证）。
    **不做皮肤持有校验**：L1 `skin_with_user_info`（125 项）里没有铁血皮肤 id
    （铁血 skin 取值 0/1，而该表键是 4-5 位数字的普通皮肤 id，不含 "1"），
    照 Dorm/changeSkin 的校验会把所有铁血换装拒掉。
    """
    _ensure_plain_ack("Sangvis/changeSkin")
    key = str(req.get("sangvis_with_user_id") or "")
    try:
        skin = int(req.get("skin_id") or 0)
    except (TypeError, ValueError):
        skin = 0
    if not key:
        return []

    def apply(d):
        row = _sangvis_row(d, key)
        if row is None:
            return None
        row["skin"] = str(skin)
        return skin

    out = state.mutate(apply, "Sangvis/changeSkin sv=%s skin=%d" % (key, skin))
    if out is None:
        state.log_note("Sangvis/changeSkin 未找到实例 sv=%s" % key)
    else:
        state.log_note("Sangvis/changeSkin sv=%s -> skin=%d" % (key, skin))
    return []


@handler("Sangvis/changeLock")
def sangvis_change_lock(uid, req):
    """铁血上锁/解锁。**最小安全骨架 —— 契约未实证，实机验证后再定形。**

    信封：**plain**（按同族处置，非本端点实证）——
      · URL 实证：`tools/_simrecon_requrls_map.out:408 static+0xcc8
        'Sangvis/changeLock'`（字段 RequestUrls.SangvisChangeLock）；
      · metadata 里**没有任何 Request*Sangvis*Lock / ChangeLock 类**（遍历 382 个
        Request* 类型，含 lock 字段的只有 RequestLockMails / RequestChangeFairyLock /
        RequestSquadAddUnLockProgress / RequestSquadChipLock，均非 Sangvis）；
        lit_xref 对该槽报 0 个代码引用点（方法体加密）→ **请求键名无任何实证**。
    同族信封证据本身分歧：Fairy/changeLock（handlers.py:16227，明文）vs
    Chip/changeLock（handlers.py:9651）/ Equip/changeLock（handlers.py:36874，回整表）。
    无法判定 → 只注册明文 []、**不改 L1**，与 Fairy/changeLock 的既有处置一致。
    响应键：无（明文 ack）。
    """
    _ensure_plain_ack("Sangvis/changeLock")
    state.log_note("Sangvis/changeLock 键未实证，仅留痕 req=%r" % (req,))
    return []


@handler("Sangvis/setPosition")
def sangvis_set_position(uid, req):
    """铁血编队阵型格坐标保存。

    信封：**plain** —— 同族 Gun/setPosition（handlers.py:15205）实抓为扁平 map
    `{实例id: 位置}` 且必须明文 `[]`（未注册时客户端弹「程序运行错误！请重新
    登录！」并强制重登，已进 PLAIN_ACK_ROUTES）；铁血版按同一口径。
    URL 实证：`tools/_simrecon_requrls_map.out:184 static+0x5c8
    'Sangvis/setPosition'`（字段 RequestUrls.SetSangvisPosition，紧邻
    0x5c0 'Gun/setPosition' / 0x5d0 'SetAllyPosition'）。
    请求键：**无实证** —— metadata 无任何 Request*Position 类，lit_xref 对该槽
    报 0 引用点（方法体加密）→ 契约 requestKeys 留空。
    响应键：无（明文 ack）。

    落账（最小面）：请求按扁平 map 解析，只更新**已在编队里**的实例的
    `sangvis_team_with_user_info.info[槽].position` —— 该字段是 L1 既有键
    （save-2184747 实测 info 每槽 {sangvis_with_user_id, position}）。
    **不往 sangvis 行里新增 position 字段**：sangvis_with_user_info 的 28 个
    实测键里没有 position，凭空加字段属于契约未实证的编造。
    未命中任何编队槽位的键直接忽略（不改状态）。
    """
    _ensure_plain_ack("Sangvis/setPosition")
    src = req.get("positions")
    if not isinstance(src, dict):
        src = req
    want = {}
    for k, v in (src or {}).items():
        key = str(k).strip()
        try:
            pos = int(v)
        except (TypeError, ValueError):
            continue
        if key and key not in ("0", "None") and pos >= 0:
            want[key] = str(pos)
    if not want:
        state.log_note("Sangvis/setPosition 无可解析键 req=%r" % (req,))
        return []

    def apply(d):
        n = 0
        for t in d.get("sangvis_team_with_user_info") or []:
            info = t.get("info") if isinstance(t, dict) else None
            if not isinstance(info, dict):
                continue
            for slot, v in info.items():
                if not isinstance(v, dict):
                    continue
                sid = str(v.get("sangvis_with_user_id") or "")
                if sid in want:
                    v["position"] = want[sid]
                    n += 1
        return n

    n = state.mutate(apply, "Sangvis/setPosition keys=%d" % len(want))
    state.log_note("Sangvis/setPosition 命中编队槽位=%s/%s"
                   % (n, len(want)))
    return []


@handler("Sangvis/setSign")
def sangvis_set_sign(uid, req):
    """铁血签名（指挥官签名/标记）。

    信封：**plain** —— `RequestSangvisSetSign::SuccessHandleData`（meta 95668 /
    VA 0x282d828）本轮 dis_one 实跑：`0x0282d8ac bl WWW::get_text` →
    `0x0282d8e0 bl ConnectionController::CheckONE` → 通过后只把请求对象里的
    signid 写本地字段，**不解析响应体** → 必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键（`Request` meta 95667 / VA 0x282d630，本轮 keyscan 实跑）：
      `sangvis_with_user_id`(0x0282d6d8) / `sign`(0x0282d734)；
    类字段 gun/signid 印证（clsfields --exact RequestSangvisSetSign → F: gun, signid）。
    响应键：无（明文 ack）。

    落库：L1 sangvis 行有 `sign` 字段（save-2184747 实测取值 0/5/16），
    不写就重登回滚。
    """
    _ensure_plain_ack("Sangvis/setSign")
    key = str(req.get("sangvis_with_user_id") or "")
    raw = req.get("sign")
    try:
        sign = int(raw) if raw not in (None, "") else 0
    except (TypeError, ValueError):
        sign = 0
    if not key:
        return []

    def apply(d):
        row = _sangvis_row(d, key)
        if row is None:
            return None
        row["sign"] = str(sign)
        return sign

    out = state.mutate(apply, "Sangvis/setSign sv=%s sign=%s" % (key, sign))
    if out is None:
        state.log_note("Sangvis/setSign 未找到实例 sv=%s" % key)
    return []


@handler("Sangvis/setCollect")
def sangvis_set_collect(uid, req):
    """铁血「收藏」标记（图鉴/列表里的收藏星）。

    信封：**plain** —— `RequsetSetCollect::SuccessHandleData`（meta 96026 /
    VA 0x2383744，注意客户端类名拼写就是 Requset）本轮 dis_one 实跑：
    `0x023837c8 bl WWW::get_text` → `0x023837fc bl ConnectionController::CheckONE`
    → 必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键（`Request` meta 96025 / VA 0x23833e0，本轮 keyscan 实跑四个 get_Item）：
      `gun_with_user_id`(0x023834a4) / `sangvis_with_user_id`(0x02383538) /
      `fairy_with_user_id`(0x023835cc) / `is_collect`(0x02383658)；
    类字段 gun/sangvisGun/fairy/collect 一一对应（clsfields --exact
    RequsetSetCollect → F: gun, sangvisGun, fairy, collect）。
    响应键：无（明文 ack）。

    落账：**只写 sangvis 表**。Gun/setCollect（handlers.py:37479）走
    _gun_collect_row 会先命中 gun 表，铁血与 gun 实例 id 万一撞号就会写错行，
    故这里按 sangvis_with_user_id 直接定位 sangvis 行；缺该键时回退到
    gun/fairy 键但**仍只在 sangvis 表里找**（不越界改别人的行）。
    is_collect 在 L1 是字符串 "0"/"1"（save-2184747 实测 221 行中 3 行为 1）。
    """
    _ensure_plain_ack("Sangvis/setCollect")
    flag = _gun_bool01(req.get("is_collect"))
    key = str(req.get("sangvis_with_user_id")
              or req.get("gun_with_user_id")
              or req.get("fairy_with_user_id") or "")

    def apply(d):
        row = _sangvis_row(d, key)
        if row is None:
            return None
        row["is_collect"] = flag
        return flag

    out = state.mutate(apply, "Sangvis/setCollect sv=%s collect=%s"
                       % (key, flag))
    if out is None:
        state.log_note("Sangvis/setCollect 未命中铁血实例 id=%s（req=%r）"
                       % (key, req))
    else:
        state.log_note("Sangvis/setCollect sv=%s -> is_collect=%s" % (key, flag))
    return []


@handler("Sangvis/applyShareTeam")
def sangvis_apply_share_team(uid, req):
    """套用分享/预设的铁血队伍。

    信封：**plain** —— 同族 Sangvis/presetToTeam（handlers.py:34544）与
    Sangvis/teamSangvis（handlers.py:8869）都是「team_id + 整表落 L1 + 明文 []」，
    applyShareTeam 是同一件事的分享版。
    URL 实证：`tools/_simrecon_requrls_map.out:509 static+0xff0 slot=0x79dec18
    'Sangvis/applyShareTeam'`，字段名 = RequestUrls.SangvisApplyShareTeam
    （metadata 字段表 off 0xff0/8=510）。
    请求键：`team_id` / `preset_no` / `guns`。唯一候选类
    RequestApplyTeamRecord.Request（meta 94873）的 KEY 集合去重 =
    {team_id, preset_no, guns, gun_with_user_id, position}；类字段同名
    （clsfields --exact RequestApplyTeamRecord → teamId/teamRecord/forceApply/
    teamBefore/teamAfter）。
    **未证**：该类对 0x79dec18 的 URL 归属（lit_xref 报 0 个引用点，方法体加密）。
    因此按「键不符则不动状态」的安全策略实现：只有真的凑出非空队伍表才落库，
    否则只回 []。

    落账：与 presetToTeam 同口径 —— 按 team_id 找 sangvis_team_with_user_info
    行、整体替换 info。队伍表来源优先级：
      1) `guns` / `team_set` 字典（实测形状，同 Sangvis/teamSangvis 实抓）；
      2) 给了 `preset_no` 时查 L1 `sangvis_preset_info` 里同 preset_no 的
         `sangvis` 字典（Sangvis/preset 写入的形状，handlers.py:34534）。
    两者都取不到 → 不改状态。
    响应键：无（明文 ack）。
    """
    _ensure_plain_ack("Sangvis/applyShareTeam")
    tid = str(req.get("team_id") or "")
    slots = req.get("guns")
    if not isinstance(slots, dict):
        slots = req.get("team_set")
    if not isinstance(slots, dict) or not slots:
        try:
            preset_no = str(int(req.get("preset_no") or 0))
        except (TypeError, ValueError):
            preset_no = ""
        if preset_no:
            for r in state.load().get("sangvis_preset_info") or []:
                if not isinstance(r, dict):
                    continue
                if str(r.get("preset_no") or "") != preset_no:
                    continue
                cand = r.get("sangvis")
                if isinstance(cand, dict) and cand:
                    slots = cand
                break
    if not tid or not isinstance(slots, dict) or not slots:
        state.log_note("Sangvis/applyShareTeam team=%s 无队伍表（未改动）req=%r"
                       % (tid, req))
        return []
    info = {}
    for slot, val in slots.items():
        val = val if isinstance(val, dict) else {}
        info[str(slot)] = {
            "sangvis_with_user_id":
                str(val.get("sangvis_with_user_id")
                    or val.get("gun_with_user_id") or "0"),
            "position": str(val.get("position") or "0")}

    def apply(d):
        for row in d.get("sangvis_team_with_user_info") or []:
            if str(row.get("team_id") or "") != tid:
                continue
            row["info"] = info
            return 1
        return 0

    n = state.mutate(apply, "Sangvis/applyShareTeam team=%s slots=%d"
                     % (tid, len(info)))
    if n:
        state.log_note("Sangvis/applyShareTeam team=%s -> 已落 L1（%d 槽）"
                       % (tid, len(info)))
    else:
        state.log_note("Sangvis/applyShareTeam team=%s 无匹配行（未落库）" % tid)
    return []


@handler("Sangvis/trans")
def sangvis_trans(uid, req):
    """铁血「转化」。

    信封：**plain** —— `RequestSangvisTransfer::SuccessHandleData`（meta 95694 /
    VA 0x282f08c）方法名以 SuccessHandleData 结尾（明文 ack 判据）；方法体
    部分加密，本轮 dis_one 只打出方法头、re2_dis 对该 VA 无输出。
    必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键（`Request` meta 95693 / VA 0x282edf4，本轮 keyscan 实跑）：
      `sangvis_with_user_id_from`(0x0282eea4) /
      `sangvis_with_user_id_to`(0x0282eef0) /
      `if_trans_special`(0x0282ef3c)；
    类另有 coreId/coreNum（clsfields --exact RequestSangvisTransfer），但这两个
    键名未在 keyscan 中出现，不采信、不读取。
    响应键：无（明文 ack）。

    **最小安全骨架 —— 契约未实证，实机验证后再定形。**
    已实证的只有「信封 + 三个请求键」；**转化语义（谁变谁、消耗什么、结果
    单位如何算）没有任何证据**：无同族实现可对照（Gun 族无此功能），
    `server/data/stc` 的 game_config 里也没有 sangvis trans 相关配置项
    （本轮实跑：仅 theater_advantage_sangvis_score 含 sangvis，无 trans 项）。
    契约 evidence 里「L1 只需改两行 sangvis 的 sangvis_id/sangvis_advance 等
    字段」本身是推测（"等字段"），照此改档会在实机上产生不可逆的错误单位。
    故本实现只做**存在性校验 + 留痕**，不动任何存档字段；实机抓包确认真实
    前后状态后再定形。
    """
    _ensure_plain_ack("Sangvis/trans")
    src = str(req.get("sangvis_with_user_id_from") or "")
    dst = str(req.get("sangvis_with_user_id_to") or "")
    special = _fi_int(req.get("if_trans_special"), 0)
    d = state.load()
    have = {str(s.get("id")) for s in d.get("sangvis_with_user_info") or []}
    state.log_note("Sangvis/trans from=%s(%s) to=%s(%s) special=%s "
                   "—— 转化语义未实证，未改档"
                   % (src, "有" if src in have else "无",
                      dst, "有" if dst in have else "无", special))
    return []


# ================================================================ Gun 族 12 条补齐（2026-11-19）
#
# 与上段「路由覆盖补齐」同理，集中追加在文件末尾：并行工作流在改本文件上部
# （格纳库/制造/任务），末尾追加避免编辑冲突，后续整理再按模块搬迁。
#
# 信封判据（与上段一致，来自运行时 dump 反汇编实证的规律）：
#   SuccessHandleData      → WWW::get_text → ConnectionController::CheckONE
#                            （0x27ab950，只认明文 "[]"/"1"）→ 必须 return []
#                            且登记 gfserver.PLAIN_ACK_ROUTES
#   SuccessJsonHandleData  → JsonWWWResultHandler → '#'+gzip 加密 JSON 信封
#
# 键名取证工具（本轮实跑）：
#   python tools/keyscan.py <meta> [--all]      # 按「最近一次定义」跟踪寄存器，
#                                               # 修掉 lit_slot --scan 的误报
#   python tools/dis_one.py <meta> --max N      # 按 VA 反汇编方法体
#   python tools/clsfields.py --methods <子串>  # 列 IL2CPP 类型字段/方法
# 下面每条 docstring 都写了具体 meta 下标与 VA，便于复核。


def _gun_id_list(value):
    """请求里的实例 id 集合 → 去重后的字符串列表。

    Gun/changeLock 的请求体是 {"lock":[id…],"unlock":[id…]}（反汇编
    CommonCharacterListController::RequestLock 0x244c090 WriteArrayStart →
    0x244c11c JsonWriter::Write 逐项写，0x244c214 WriteArrayEnd 收尾）。
    为防其它调用点发单值/逗号串，这里统一归一。
    """
    out = []
    if isinstance(value, (list, tuple)):
        for x in value:
            s = str(x).strip()
            if s and s not in out:
                out.append(s)
    elif value not in (None, ""):
        for tok in str(value).split(","):
            s = tok.strip()
            if s and s not in out:
                out.append(s)
    return out


def _gun_bool01(value):
    """请求里的布尔字段 → "1"/"0"（兼容 true/false/1/0/"1"/"0"）。

    Gun/setCollect 的 is_collect 在客户端是 bool（反汇编 0x2383744 起按 bool
    分支选字面量 0x7cf0/0x7cf1），L1 里同一字段是字符串 "0"/"1"。
    """
    if isinstance(value, bool):
        return "1" if value else "0"
    if value is None:
        return "0"
    return "1" if str(value).strip().lower() in ("1", "true") else "0"


def _gun_collect_row(d, key):
    """按实例 id 取「收藏」类表的行 → (row, kind)；找不到 (None, "")。

    gun_with_user_info / sangvis_with_user_info 是**列表**（行内 id 匹配），
    fairy_with_user_info 是 **dict**（键 = 实例 id）。三张表 L1 实测都有
    is_collect 字段（值 "0"）。
    """
    key = str(key or "")
    if not key:
        return None, ""
    for g in d.get("gun_with_user_info") or []:
        if isinstance(g, dict) and str(g.get("id")) == key:
            return g, "gun"
    for s in d.get("sangvis_with_user_info") or []:
        if isinstance(s, dict) and str(s.get("id")) == key:
            return s, "sangvis"
    fairies = d.get("fairy_with_user_info")
    if isinstance(fairies, dict):
        row = fairies.get(key)
        if isinstance(row, dict):
            return row, "fairy"
    return None, ""


def _gun_team_set_has_member(slots):
    """team_set 里是否至少有一个 id 属于 gun_with_user_info（→ bool）。

    Gun/applyShareTeam 复用 gun_preset_to_team 前的前置校验：后者的
    「不在新表的同队成员归 0」分支（handlers.py:34481-34484）会把该
    team_id 下的人形整队清空，而本端点的请求类实证键是
    `sangvis_with_user_id`（铁血形态，RequestGunApplySangvisTeamRecord
    meta 94876 / VA 0x2e97d0c）。L1 实测两张表的实例 id 完全不相交
    （gun 384 行 / sangvis 221 行，交集 0），铁血 id 落到 gun 表必然
    0 命中，于是「清空」照做、「落队」落空 —— 纯破坏。
    故这里只认 gun 表实例；任一槽命中才允许委托落账。
    """
    if not isinstance(slots, dict) or not slots:
        return False
    want = set()
    for val in slots.values():
        if not isinstance(val, dict):
            continue
        gid = str(val.get("gun_with_user_id") or "").strip()
        if gid and gid != "0":
            want.add(gid)
    if not want:
        return False
    d = state.load()
    for g in d.get("gun_with_user_info") or []:
        if isinstance(g, dict) and str(g.get("id")) in want:
            return True
    return False


@handler("Gun/applyShareTeam")
def gun_apply_share_team(uid, req):
    """套用队伍记录到梯队（分享队伍 / 编成预设的「应用」，RequestApplyTeamRecord）。

    信封：**plain** —— RequestGunApplySangvisTeamRecord::SuccessHandleData
    （meta 94877 / VA 0x2e981e4）在 0x2e982b4 调
    ConnectionController::CheckONE(0x27ab950)、0x2e982b8 `tbz w0,#0`
    → 失败直接返回（明文 ack 实证）→ 必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键：`team_id` / `team_set`（RequestGunApplySangvisTeamRecord::Request
    meta 94876 / VA 0x2e97d0c，keyscan 实证 'team_id'/'team_set'/
    'sangvis_with_user_id'/'position'）。
    响应键：无（明文 ack）。

    复用依据：`python tools/clsfields.py --methods ApplyTeam` 实测
    RequestApplyTeamRecord(11838) 与 RequestGunApplySangvisTeamRecord(11839)
    字段表逐项相同（teamId/teamRecord/forceApply/teamBefore/teamAfter/
    teamPosId3After）——同一请求类被两个 URL 复用；后者对应的
    Gun/presetToTeam 已实抓（handlers.py:32792 注释 requests.log:165817）
    并已实现落队（写 team_id/location/position，原队成员不在新表的清出），
    故直接复用 gun_preset_to_team（它读 guns 也读 team_set，返回 []）。

    一处**本 handler 内的**键归一（不改 gun_preset_to_team）：上面 keyscan
    实证的槽位键是 `sangvis_with_user_id`，而 gun_preset_to_team 只读
    `gun_with_user_id` → 直接委托会静默落空（ack 仍对、队伍没变）。这里把
    team_set 每槽的 sangvis_with_user_id 补一份 gun_with_user_id 再委托，
    两种形态都能落队。

    **跨表误清防护（2026-11-19 复核新增）**：gun_preset_to_team 的
    `elif str(g.get("team_id") or 0) == str(team_id)` 分支
    （handlers.py:34481-34484）会把该 team_id 下**未列入新表的人形**
    team_id/location 归 0。若本次 team_set 是铁血形态（只有
    sangvis_with_user_id，gun 表里一个都命中不了），直接委托就会把
    team_id 相同的**人形编队整队清空** —— 这是不可逆的数据破坏。
    故委托前先验「team_set 里至少有一个 id 属于 gun_with_user_info」，
    不满足时只回明文 ack、不落账（不落盘只会保持原状，不会破坏数据）。
    """
    slots = req.get("team_set")
    if isinstance(slots, dict) and slots:
        norm = {}
        for slot, val in slots.items():
            if isinstance(val, dict):
                v = dict(val)
                if v.get("gun_with_user_id") in (None, "", 0, "0"):
                    v["gun_with_user_id"] = v.get("sangvis_with_user_id")
                norm[slot] = v
            else:
                norm[slot] = val
        req = dict(req)
        req["team_set"] = norm
    if not _gun_team_set_has_member(slots):
        state.log_note("Gun/applyShareTeam team=%r 无 gun 实例命中 → "
                       "只 ack 不落队（防跨表误清人形编队）req=%s"
                       % (req.get("team_id"), str(req.get("team_set"))[:200]))
        return []
    return gun_preset_to_team(uid, req)


@handler("Gun/changeDamage")
def gun_change_damage(uid, req):
    """人形「受损」显示切换（SwitchGunDamage）。

    信封：**json** —— SuccessJsonHandleData（meta 95898 / VA 0x26407d8，
    size=0x80）。方法体在磁盘上是密文（hexdump 起始 38d372a0c4723089…，
    非合法 ARM64 指令流），无运行时 dump 可读 → 响应键无证据。
    Request（meta 95897 / VA 0x26405f8）keyscan 无键；类
    RequestSwitchGunDamage 字段仅 guns，但 JSON 键名未实证。
    请求键：无证据。响应键：无证据。

    0x80 字节的方法体说明客户端几乎不解析响应 → 回**结构合法的空对象**
    `{}`，不改状态，只留痕（契约未实证，实机验证后再定形）。
    """
    state.log_note("Gun/changeDamage（键未实证，仅留痕）req=%s"
                   % (str(req)[:200],))
    return {}


@handler("Gun/changeLock")
def gun_change_lock(uid, req):
    """人形上锁/解锁（编成列表的锁图标，CommonCharacterListController）。

    信封：**plain** —— RequestLockHandle（meta 55095 / VA 0x244c968）在
    0x244c9fc 调 WWW::get_text、0x244ca30 调 CheckONE(0x27ab950)、
    0x244ca34 `tbz w0,#0` → 0x244cd98 失败返回；成功路径只走
    LitJson.JsonWriter(0x5c3c2dc) + 本地 UI/集合动作，**无 Package::GetPackage
    也无 JsonData 读取** → 必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键（RequestLock meta 55094 / VA 0x244bf30，keyscan 实证）：
    `lock`(0x244c04c) 与 `unlock`(0x244c234)，两者都是**数组**
    （0x244c090 WriteArrayStart → 0x244c11c JsonWriter::Write 逐项 →
    0x244c214 WriteArrayEnd）→ `{"lock":["<id>",…],"unlock":[…]}`。
    响应键：无。

    落账：lock 里的实例 is_locked="1"、unlock 里的 "0"——按请求的显式列表
    直接置位（不做 "1"↔"0" 取反：重复上锁应保持锁定）。口径与
    Chip/changeLock(handlers.py:8925)、Equip/changeLock(handlers.py:34520)
    的 is_locked "1"/"0" 一致。
    """
    lock = _gun_id_list(req.get("lock"))
    unlock = _gun_id_list(req.get("unlock"))
    if not lock and not unlock:
        state.log_note("Gun/changeLock 空请求 req=%r" % (req,))
        return []

    def apply(d):
        rows = {}
        for g in d.get("gun_with_user_info") or []:
            if isinstance(g, dict):
                rows[str(g.get("id"))] = g
        hit = 0
        for gid in lock:
            row = rows.get(gid)
            if row is not None:
                row["is_locked"] = "1"
                hit += 1
        for gid in unlock:
            row = rows.get(gid)
            if row is not None:
                row["is_locked"] = "0"
                hit += 1
        return hit

    n = state.mutate(apply, "Gun/changeLock lock=%s unlock=%s"
                     % (lock, unlock))
    state.log_note("Gun/changeLock lock=%d unlock=%d 命中=%s"
                   % (len(lock), len(unlock), n))
    return []


@handler("Gun/coreRecoverGun")
def gun_core_recover_gun(uid, req):
    """人形「核心回收」（工厂→回收，RequestRecoverGun）。

    信封：**json** —— SuccessJsonHandleData（meta 94932 / VA 0x281bee8，
    0x390 字节，未加密已完整反汇编）。
    请求键：`gun_id`（Request meta 94931 / VA 0x281bcb8，keyscan 在
    0x281bd70 实证）。
    响应键：`gun_with_user_id` —— 0x281bf74-0x281bf88 adrp/ldr slot
    0x7a2a2a8 → JsonData::get_Item(0x5c2dffc)，keyscan 解为
    'gun_with_user_id'；随后 0x281bfa4 String::Format("{0}") →
    0x281bfd8 Convert::ToInt64 → 0x281c044 `GF.Battle.Gun::.ctor`
    (0x2c2da64) 用该 id 构造枪对象。

    语义未实证：0x281c0d8 的 Data::GetString 读的是 game_config
    `gun_recover_core`（本地表键，**不是响应键**）→ Split(',') → 取
    [rank-1] → Substring(2) → ToInt32 → 0x281c1e0 `sub` 写回
    [x23+0xc8]。反汇编只能证明「客户端拿 gun_with_user_id 建枪 + 按星级
    核心值本地扣减某个计数」，扣的是核心还是回收次数、是否新建实例、
    是否消耗枪，都无法从这段定论（[x23+0xc8] 属于哪个单例字段未解）。
    故本实现**只回结构合法的 gun_with_user_id**（按请求的 gun_id 找自己
    已持有的实例；找不到回 0），**不改任何存档**，留痕待实机验证。
    """
    gid = str(req.get("gun_id") or "")
    d = state.load()
    hit = ""
    for g in d.get("gun_with_user_info") or []:
        if isinstance(g, dict) and str(g.get("gun_id")) == gid:
            hit = str(g.get("id") or "")
            break
    if hit:
        state.log_note("Gun/coreRecoverGun gun_id=%s -> 实例 %s（未落账）"
                       % (gid, hit))
    else:
        state.log_note("Gun/coreRecoverGun 未持有 gun_id=%s（req=%r）→ 回 0"
                       % (gid, req))
    return {"gun_with_user_id": hit or 0}


@handler("Gun/developCollectDel")
def gun_develop_collect_del(uid, req):
    """取消制造记录的收藏星标（制造记录页，GunDevelopLog）。

    信封：**plain** —— RequestDelCollectHandle（meta 78561 / VA 0x2426a28）：
    0x2426ae0 调 CheckONE(0x27ab950)、0x2426ae4 `tbz w0,#0` → 0x2426b1c
    ret；成功路径 0x2426af0 `bl 0x2425ccc GunDevelopLog::set_isCollect(x0,0)`
    后 0x2426b18 `System.Action::Invoke`，**全程无 JsonData 调用**
    → 必须 return [] 且进 PLAIN_ACK_ROUTES。
    请求键：`log_id`（RequestDelCollect meta 78560 / VA 0x24267dc，keyscan
    在 0x24268d8 实证）。响应键：无。

    本地移植没有制造日志表（Gun/developLog 恒回空数组，handlers.py:34466），
    没有可取消标记的行 → 只留痕，不改状态。
    """
    state.log_note("Gun/developCollectDel log_id=%r（无日志表，仅留痕）"
                   % (req.get("log_id"),))
    return []


@handler("Gun/developLogCollect")
def gun_develop_log_collect(uid, req):
    """给制造记录加收藏星标（制造记录页，GunDevelopLog）。

    信封：**plain** —— RequestCollectHandle（meta 78559 / VA 0x24266f4）：
    0x24267ac 调 CheckONE(0x27ab950)、0x24267b0 `tbz w0,#0` → 0x24267cc
    ret；成功 0x24267c8 `b 0x2425ccc GunDevelopLog::set_isCollect(x0,1)`
    —— 无 JsonData 调用 → 必须 return [] 且进 PLAIN_ACK_ROUTES。
    请求键：`log_id`（同族 DelCollect 已实证；RequestCollect 本身用
    LitJson.JsonWriter 逐键拼整条日志行——dev_uid/log_id/log_info/dev_type/
    item1_num/core/input_level/dev_uname/dev_lv/gun_id/mp/ammo/mre/part，
    见 RequestCollect meta 78558 / VA 0x2425ff8）。响应键：无。

    本地移植没有制造日志表（Gun/developLog 恒回空数组，handlers.py:34466）
    → 只留痕，不改状态。
    """
    state.log_note("Gun/developLogCollect log_id=%r（无日志表，仅留痕）"
                   % (req.get("log_id"),))
    return []


@handler("Gun/edit_soul_bond_time")
def gun_edit_soul_bond_time(uid, req):
    """修改誓约时间（RequestEditSoulBondTime）。

    信封：**json** —— SuccessJsonHandleData（meta 95347 / VA 0x2b0fde8，
    0xf4 字节）。方法体在磁盘上是密文（hexdump 起始 f84e71c918de30c9…，
    f8 后接非指令字节），无运行时 dump 可读 → 响应键无证据。
    请求键：无证据 —— Request（meta 95346 / VA 0x2b0fbf0）keyscan 无键；
    类字段是 soulBondTime/gun（C# 字段名，非 JSON 键）。

    契约「绝不瞎编键名」→ 回**结构合法的空对象** `{}`，不落账，只把请求
    体记进变更日志等实机抓包定形（与 Fairy/setCollect 的
    _fairy_undetermined 同口径；誓约时间由 Gun/contract 写 soul_bond_time，
    见 handlers.py:30467）。
    """
    state.log_note("Gun/edit_soul_bond_time（形状未定，仅留痕）req=%s"
                   % (str(req)[:200],))
    return {}


@handler("Gun/setCollect")
def gun_set_collect(uid, req):
    """人形/铁血/妖精的「收藏」标记（图鉴或列表里的收藏星）。

    信封：**plain** —— RequestSetCollect::SuccessHandleData（meta 96026 /
    VA 0x2383744）：0x23837fc 调 CheckONE(0x27ab950)、0x2383800
    `tbz w0,#0` → 0x23838c4 ret；成功路径只写本地字段 [x8+0x198]、按 bool
    选字面量 0x7cf0/0x7cf1 → Data::GetLang(0x2198e08) →
    CommonController::LightMessageTips(0x2650fd8)，**全程无 JsonData**
    → 必须 return [] 且进 PLAIN_ACK_ROUTES。

    请求键（RequestSetCollect::Request meta 96025 / VA 0x23833e0，
    keyscan 实证四个 get_Item）：`gun_with_user_id`(0x23834a4) /
    `sangvis_with_user_id`(0x2383538) / `fairy_with_user_id`(0x23835cc) /
    `is_collect`(0x2383658)。响应键：无。

    落账：三类 id 只会有一个非 0，命中哪张表就写哪张表的 is_collect
    （L1 三张表实测都有该字段）。
    """
    flag = _gun_bool01(req.get("is_collect"))
    key = str(req.get("gun_with_user_id")
              or req.get("sangvis_with_user_id")
              or req.get("fairy_with_user_id") or "")

    def apply(d):
        row, kind = _gun_collect_row(d, key)
        if row is None:
            return "no-row"
        row["is_collect"] = flag
        return "%s=%s" % (kind, flag)

    res = state.mutate(apply, "Gun/setCollect id=%s collect=%s" % (key, flag))
    if res == "no-row":
        state.log_note("Gun/setCollect 未命中实例 id=%s（req=%r）"
                       % (key, req))
    else:
        state.log_note("Gun/setCollect -> %s" % (res,))
    return []



_WISH_CODES = ("wishGunDevelop", "wishGunDevelopReturn", "wishGunDevelopReturnSP")


def _wish_params(d, event, now):
    """登录、选枪、构筑共用活动有效期和按枪号对齐的条件。"""
    if not isinstance(event, dict) or event.get("code") not in _WISH_CODES:
        return
    start = _fi_int(event.get("start_time"), -1)
    if not 0 <= start <= now <= _fi_int(event.get("end_time"), -1):
        return
    if event["code"] != "wishGunDevelop":
        from .activity import _returnback_enabled, _returnback_event
        # 回归排期很长，不能覆盖账号明确关闭或已过期的回归状态。
        info = d.get("returnback_event_info")
        if not _returnback_enabled():
            return
        if info is not None:
            if not isinstance(info, dict) or _returnback_event(info) != 1:
                return
            if not _fi_int(info.get("rt_start_time")) <= now <= _fi_int(info.get("rt_end_time"), now):
                return
    cfg = dict(x.split(":", 1) for x in str(event.get("condition") or "").split(";") if ":" in x)
    pool = cfg.get("gun_pool", "").split(",")
    pity = cfg.get("wish_griffin_num", "").split(",")
    weights = cfg.get("rank_weight_add_num", "").split(",")
    if (cfg.get("develop_type") not in ("1", "2") or _fi_int(cfg.get("wish_gun_num")) <= 0
            or len(pool) != len(pity) or len(pool) != len(weights)
            or any(not x.isdecimal() or int(x) <= 0 for x in pool + pity)
            or any(not x.isdecimal() for x in weights)):
        return
    return cfg


def _wish_rates(d,row,cfg,misses):
    """APPROX：万分制，缺 iop_weights.json 时用本地权重兜底，官方逐枪权重未知。

    1200 权重档按历史样本拟合，连续未命中 6/22/28 次对应附加值
    49/182/232，其他档位按活动权重同比例估算。
    """
    from . import index
    event,cost,pity,limit=cfg
    target=str(row["wish_gun"])
    eid = str(row.get("event_id"))
    known = 0
    for r in reversed(d["wish_gun_with_user_info"]):
        if str(r.get("event_id")) == eid and str(r.get("wish_gun")) == target:
            base = _fi_int(r.get("wish_gun_probability"))
            if 0 < base <= 10000:
                known = base
                break
    if not known:
        known=max(1,round(10000*index.roll_gun(**cost,costs=cost,rate_target=int(target))))
    params=dict(k.split(":",1) for k in event["condition"].split(";") if ":" in k)
    pos=params["gun_pool"].split(",").index(target)
    weights=params.get("rank_weight_add_num","").split(",")
    weight=int(weights[pos]) if pos<len(weights) and weights[pos].isdigit() else 0
    extra=max(0,misses)*83*weight//12000
    if misses+1>=pity:
        extra=10000-known
    row["wish_gun_probability"]=str(known)
    row["wish_gun_probability_add"]=str(min(10000-known,extra))
    return known+int(row["wish_gun_probability_add"])


def prepare_wish_login(text,now):
    """Expose active personal events before the client builds its factory cache."""
    d=json.loads(text)
    events=d.get("event_info") or {}
    rows=d.get("wish_gun_with_user_info")
    if rows is None:
        rows=d["wish_gun_with_user_info"]=[]
    if not isinstance(rows,list):
        return text
    changed=False
    for event in (events.values() if isinstance(events,dict) else events):
        if not isinstance(event, dict) or event.get("code") not in _WISH_CODES:
            continue
        eid=str(event.get("id") or "")
        if not eid:
            continue
        saved=_wish_row(d,eid)
        if saved:
            target=str(saved.get("wish_gun") or "")
            cfg=_wish_config(d,eid,target,now)
            if cfg:
                _wish_rates(d,saved,cfg,_wish_counts(saved.get("wish_gun_count")).get(target,0))
                changed=True
            continue
        if not _wish_params(d, event, now):
            continue
        rows.append(dict(id=state.next_id(d,"wish_gun_with_user_info"),
                         event_id=eid,user_id=str(d["user_info"]["id"]),
                         start_time=str(event["start_time"]),end_time=str(event["end_time"]),
                         wish_gun="0",wish_gun_count="",wish_gun_num="",
                         wish_gun_probability="0",wish_gun_probability_add="0"))
        changed=True
    return json.dumps(d,ensure_ascii=False) if changed else text


def _wish_config(d, eid, target, now=None):
    from .common import _stc_zip_rows
    from .shop import _formula_5068_gun_ids
    events = d.get("event_info") or {}
    event = events.get(eid) if isinstance(events, dict) else next(
        (r for r in events if str(r.get("id")) == eid), None)
    cfg = _wish_params(d, event, state.now() if now is None else now)
    if not cfg or not eid or str(event.get("id")) != eid:
        return
    pool = cfg["gun_pool"].split(",")
    if target not in pool:
        return
    gun = next((r for r in _stc_rows("5005") if str(r[0]) == target), None)
    if not gun:
        return
    formula = next((r for r in _stc_zip_rows("5068")
                    if str(r["develop_type"]) == cfg.get("develop_type")
                    and str(r["type"]) == str(gun[9])
                    and int(target) in _formula_5068_gun_ids(r)), None)
    if not formula:
        return
    cost = {k: _fi_int(formula.get(k)) for k in ("mp","ammo","mre","part")}
    if min(cost.values()) > 0:
        pity = int(cfg["wish_griffin_num"].split(",")[pool.index(target)])
        return event, cost, pity, int(cfg["wish_gun_num"])


def _wish_remaining(wins, target, limit):
    """活动总额度跨目标共享。开启唯一限制时，每把枪只能占一个名额。"""
    remaining = limit - sum(wins.values())
    if _game_config_int("wish_gun_unique", 1) == 1:
        remaining = min(remaining, 1 - wins.get(target, 0))
    return max(0, remaining)


def _wish_counts(raw):
    return {k:int(v) for item in (raw or "").split(",") if ":" in item
            for k,v in [item.split(":",1)] if k.isdigit() and v.isdigit()}


def _wish_row(d, eid):
    return next((r for r in d.get("wish_gun_with_user_info") or []
                 if str(r.get("event_id")) == eid), None)


class _WishReject(Exception):
    """退出 state.mutate，丢弃本次加载的临时数据，跳过保存和变更日志。"""


@handler("Gun/setWishGun")
def gun_set_wish_gun(uid, req):
    if not isinstance(req, dict):
        return {"_wish_error": "event or selection"}
    eid, target = (str(req.get(k) or "") for k in ("event_id","gun_id"))
    def select(d):
        cfg = _wish_config(d, eid, target)
        if not cfg:
            raise _WishReject("event or selection")
        event, _, _, limit = cfg
        row = _wish_row(d, eid)
        if not row:
            row = dict(id=state.next_id(d,"wish_gun_with_user_info"),
                       event_id=eid, user_id=str(state.ui(d)["id"]),
                       start_time=str(event["start_time"]), end_time=str(event["end_time"]),
                       wish_gun_probability="0",wish_gun_probability_add="0",
                       wish_gun_count="",wish_gun_num="")
            d.setdefault("wish_gun_with_user_info", []).append(row)
        if not _wish_remaining(_wish_counts(row.get("wish_gun_num")), target, limit):
            raise _WishReject("limit")
        if str(row.get("wish_gun")) != target:
            row["wish_gun_probability"] = "0"
        row["wish_gun"] = target
        _wish_rates(d,row,cfg,_wish_counts(row.get("wish_gun_count")).get(target,0))
        return row
    try:
        row = state.mutate(select, "Gun/setWishGun event="+eid)
    except _WishReject as exc:
        return {"_wish_error": str(exc)}
    return {k:int(row.get(k) or 0) for k in ("wish_gun_probability","wish_gun_probability_add")}


@handler("Gun/wishGunDevelop")
def gun_wish_gun_develop(uid, req):
    from . import index, factory, common
    if not isinstance(req, dict):
        return {"_wish_error": "slots"}
    eid = str(req.get("event_id") or "")
    slots = req.get("build_slots")
    quick = str(req.get("if_quick",0)) == "1"
    if (not isinstance(slots,list) or not slots or any(type(s) is not int or s<1 for s in slots)
            or len(set(slots))!=len(slots) or str(req.get("if_quick",0)) not in ("0","1")):
        return {"_wish_error": "slots"}
    tier_notes = []
    def build(d):
        row = _wish_row(d,eid)
        target = str((row or {}).get("wish_gun") or "")
        cfg = _wish_config(d,eid,target)
        if not cfg:
            raise _WishReject("event or selection")
        _, cost, _, limit = cfg
        counts, wins = (_wish_counts(row.get(k)) for k in ("wish_gun_count","wish_gun_num"))
        remaining = _wish_remaining(wins, target, limit)
        if not remaining:
            raise _WishReject("limit")
        n = len(slots)
        u = state.ui(d)
        busy = {str(a.get("build_slot") or a.get("slot")) for a in d.get("develop_act_info") or []}
        busy.update(d.get("_build_pending") or {})
        if max(slots)>int(u["max_build_slot"]) or any(str(s) in busy for s in slots):
            raise _WishReject("busy")
        if quick and len(d.get("gun_with_user_info",[]))+n>int(u["maxgun"]):
            raise _WishReject("capacity")
        total = {k:v*n for k,v in cost.items()}
        if not factory._wallet_payable(d,total)[0] or _item_num(d,1)<n or (quick and _item_num(d,3)<n):
            raise _WishReject("funds")
        result = []
        import random
        for slot in slots:
            hit=False
            if remaining:
                rate=_wish_rates(d,row,cfg,counts.get(target,0))
                hit=random.randrange(10000)<rate
                counts[target]=counts.get(target,0)+1
            if hit:
                gid=int(target)
            else:
                # 目标已独立抽取，普通池不能再次命中同一目标。
                for _ in range(64):
                    gid=index.roll_gun(**cost,costs=cost.copy(),tier_notes=tier_notes)
                    if int(gid)!=int(target):
                        break
                else:
                    raise _WishReject("pool")
            if hit:
                remaining -= 1
                wins[target] = wins.get(target,0)+1
                counts[target] = 0
            result.append(dict(slot=slot,gun_id=int(gid),wish_gun=int(target) if hit else 0,
                               gun_with_user_id=0))
        if any(not r["gun_id"] for r in result):
            raise _WishReject("pool")
        state.add_wallet(d,**{k:-v for k,v in total.items()})
        state.add_item(d,1,-n)
        if quick:
            state.add_item(d,3,-n)
        for r in result:
            gid, slot = r["gun_id"], str(r["slot"])
            if quick:
                gun = common._new_gun_row(d,gid)
                d.setdefault("gun_with_user_info",[]).append(gun)
                factory._gun_collect_add(d,gid)
                r["gun_with_user_id"] = int(gun["id"])
            else:
                d.setdefault("_build_pending",{})[slot] = str(gid)
                d.setdefault("develop_act_info",[]).append(dict(
                    id=state.next_id(d,"develop_act_info"),develop_type="0",item_type="0",
                    build_slot=slot,start_time=str(state.now()),gun_id=str(gid),
                    wish_gun=str(r["wish_gun"]),is_produce=False))
        for key, values in (("wish_gun_count",counts),("wish_gun_num",wins)):
            row[key] = ",".join(f"{k}:{v}" for k,v in values.items())
        _quest_tick(d,"develop_gun","develop_all",n=n)
        _wish_rates(d,row,cfg,counts.get(target,0))
        # 506 先按 event_id 查找活动，再读目标、概率和计数。数字串可由 get_Int 读取。
        info = {k:str(row[k]) for k in ("event_id","wish_gun","wish_gun_probability",
                "wish_gun_probability_add","wish_gun_count","wish_gun_num")}
        # 506 在区分快速和普通前回写同一活动，快速出货结束后从该对象重绘概率。
        return {"develop_result":result,"wish_gun_with_user":info}
    try:
        reply = state.mutate(build,"Gun/wishGunDevelop event="+eid)
    except _WishReject as exc:
        return {"_wish_error": str(exc)}
    for note in tier_notes:
        state.log_note(note)
    return reply




@handler("Gun/supplyGun")
def gun_supply_gun(uid, req):
    """编成界面补给（FormationSupplyGun，非战斗内补给）。

    信封：**json** —— SuccessJsonHandleData（meta 95106 / VA 0x2640260，
    0x1d4 字节）。方法体在磁盘上是密文（hexdump 起始 92736fda85773388…，
    非合法 ARM64 指令流），无运行时 dump 可读 → 响应键无证据。
    Request（meta 95105 / VA 0x26400b4）keyscan 无键（0x2245e48 起 60 条
    反汇编全是 ctor/JsonWriter，未到写键处）→ 请求键也未实证。
    （战斗内的 DeploymentTeamInfoController.RequestSupply meta 72599 是
    另一条链，对应 Mission/supplyTeam，见 handlers.py:23798。）

    契约按信封判据定 json、键无证据留空 → 回**结构合法的空对象** `{}`，
    不扣资源、不改 L1（编成补给的弹药/口粮公式未定案），只留痕等实机抓包。
    """
    state.log_note("Gun/supplyGun（键未实证，仅留痕）req=%s"
                   % (str(req)[:200],))
    return {}


@handler("Gun/tagLike")
def gun_tag_like(uid, req):
    """人形标签点赞（LikeGunTag）。

    信封：**plain** —— 元数据里没有任何 RequestTagLike* 类，只有
    GunTagLikeLog（字段 gunId/tagId，全类只有 ..ctor，无 Request/Success
    方法，`python tools/clsfields.py --methods TagLike` 实测 1 条）→ 无独立
    信封证据，按同族 Gun/like 定案：RequestLikeGun::SuccessHandleData
    (VA 0x2e9ec18) 走 WWW::get_text → CheckONE，不解析响应体；
    handlers.py:28842 的 gun_like 回 [] 且 gfserver.py:937 已列入
    PLAIN_ACK_ROUTES → 必须 return [] 且进 PLAIN_ACK_ROUTES。
    请求键：GunTagLikeLog 的 gunId/tagId 只是 IL2CPP 字段名，JSON 键名
    无实证 → 不改状态，回 []。
    """
    return []




# ---- 铁血（sangvis）升级曲线：stc 5105 --------------------------------------
# 曲线 = stc **5105**（100 行 2 列 ii，行 = [lv, exp(lv)]）的 exp 列，**逐字取自
# data/cdn/stc_package.zip**（`python tools/stc_table_extract.py --dump 5105` →
# rows=100 cols=2；前几行 [1,100],[2,100],[3,200],[4,300],[5,400],[6,500]…，
# 末行 [100,0]）。Σ exp(lv) = **3,255,500**，与 game_config `max_sangvis_exp`
# **完全相等**，可作口径自证。索引 i ↔ 等级 i+1。
# 为什么内联：server/data/stc 下没有 5105.json（真源在 zip），而契约 rules②
# 让读的 gfport/port/out/stc/tables2/5105.json **也不存在** —— 表一旦落盘，
# _sangvis_exp_curve() 会自动改读 stc("5105") 接管。
SANGVIS_EXP_CURVE = (
    100, 100, 200, 300, 400, 500, 500, 600, 700, 700, 800, 900,
    1000, 1000, 1100, 1200, 1200, 1300, 1400, 1400, 1500, 1600, 1600, 1700,
    1800, 1900, 2100, 2300, 2500, 3300, 3600, 3900, 4200, 4500, 4800, 5100,
    5500, 5800, 6200, 6600, 7000, 7400, 7800, 8200, 8700, 9100, 9600, 10100,
    10600, 15400, 16100, 16900, 17700, 18600, 19400, 20300, 21200, 22100, 23100, 24100,
    25100, 26100, 27200, 28200, 29300, 30400, 31600, 32800, 34000, 47300, 49100, 50800,
    52700, 54500, 56400, 58400, 60400, 62400, 64400, 66500, 68700, 70900, 73100, 75400,
    77700, 80000, 82400, 84900, 87300, 113000, 116400, 119800, 123300, 126800, 130400, 134000,
    137700, 141500, 145300, 0,
)
SANGVIS_MAX_EXP_DEFAULT = 3255500     # game_config max_sangvis_exp
SANGVIS_LV_MAX_DEFAULT = 100          # game_config sangvis_lv_max


def _sangvis_exp_curve():
    """铁血升级曲线的 exp 列（索引 i ↔ 等级 i+1）。优先 stc("5105")，缺表回常量。"""
    try:
        rows = stc("5105")
    except OSError:
        rows = None
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    vals = {}
    for r in rows or []:
        try:
            vals[int(r[0])] = int(r[1])
        except (IndexError, TypeError, ValueError):
            continue
    if vals:
        return [vals.get(lv, 0) for lv in range(1, max(vals) + 1)]
    return list(SANGVIS_EXP_CURVE)


def _sangvis_level_of(exp, cap=None):
    """经验 → 铁血等级：阈值 T(L) = Σ_{lv=1..L-1} exp(lv)，等级 = max{L : exp ≥ T(L)}，
    按 game_config `sangvis_lv_max` 封顶（与客户端 GameData::ExpToSangvisLevel
    VA 0x2103888 的「逐项累减、第 1 项起算」同构）。

    口径自证：T(100) = 3,255,500 = game_config max_sangvis_exp；且 L1 实测
    sangvis_with_user_info 全 134 行 (sangvis_level, sangvis_exp) 逐行代入
    **0 mismatch**（含 level1 的 95 行 exp=0、level6/1200、61/385200、70/655160、
    75/905094、91/2084262、92/2206109、100 的 19 行 3255500）。
    """
    if cap is None:
        cap = _game_config_int("sangvis_lv_max", SANGVIS_LV_MAX_DEFAULT)
    if cap <= 0:
        cap = SANGVIS_LV_MAX_DEFAULT
    curve = _sangvis_exp_curve()
    lv = 1
    thr = 0                      # T(1) = 0
    for level in range(2, cap + 1):
        i = level - 2
        thr += curve[i] if 0 <= i < len(curve) else 0
        if int(exp) >= thr:
            lv = level
        else:
            break
    return lv


# ---- 融合势能（BP）--------------------------------------------------------
# 客户端侧没有 sangvisBpFree/sangvisBpCharge 两个 JSON 存储键，
# get_sangvisBpFree/Charge/Total（0x3780334/0x37804B0/0x3780634）直接读
# 背包道具（FUSION_BATTERY_CONTRACT §3.1/§3.2）：
#   free   = item 603  （模拟作战基础势能）
#   charge = item 10603（模拟作战超导势能）
#   total  = free + charge
# 恢复模型（§3.3）：603 行带 last_recover_time，周期 7200s、上限 6；
# 10603 只由商城购买增长，不随时间恢复。period/cap 来自 UserInfo::.cctor
# （0x3783974 写 6 / 0x1C20 / 6）；"7200 专属于 603" 仍是推断，验收时用
# GF_CLIENT_NOW 看顶栏倒计时确认。
SANGVIS_BP_ITEM = 603
SANGVIS_BP_CHARGE_ITEM = 10603
SANGVIS_BP_CAP = 6
SANGVIS_BP_PERIOD = 7200
# 单场消耗兜底。请求体带 costbp/cost_bp/bp_cost 时以它为准；否则用该
# challenge_type 行 item_cost 的第二段（SANGVIS_DUPLICATE_ROWS，= 卡片上
# 显示的 ⚡ 数）。2026-10-28 实机 round_i1_1.png 三卡均显示 3，故兜底 3；
# 5016 里 duplicate_type=1/2/3 的最深一行 costbp 也正好是 3（1103/1203/1303）。
SANGVIS_BP_COST_DEFAULT = 3


def _item_row(d, item_id):
    """背包行（不存在回 None；只读）。"""
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == str(item_id):
            return it
    return None


def _sangvis_bp_free(d):
    """free = item 603 当前持有数（客户端 get_sangvisBpFree 同口径）。"""
    return _item_num(d, SANGVIS_BP_ITEM)


def _sangvis_bp_charge(d):
    """charge = item 10603 当前持有数（客户端 get_sangvisBpCharge 同口径）。"""
    return _item_num(d, SANGVIS_BP_CHARGE_ITEM)


def _sangvis_bp_recover(d):
    """按 item 603 的 last_recover_time 补到 cap，返回本次补到的数量。

    公式与 settle_impulse 同构（§3.3）：
      periods = (now - base) // 7200
      add     = min(periods, max(0, cap - cur))
      last_recover_time 推进到最近一个产出点（相位保留，客户端倒计时连续）。
    base<=0 时只把计时起点写成 now（与官方样本 603 带 last_recover_time 的
    时间恢复模型一致），不补数量。
    """
    row = _item_row(d, SANGVIS_BP_ITEM)
    if row is None:
        return 0
    now = state.now()
    try:
        base = int(row.get("last_recover_time") or 0)
        cur = int(row.get("number") or 0)
    except (TypeError, ValueError):
        return 0
    if base <= 0:
        row["last_recover_time"] = str(now)
        return 0
    periods = (now - base) // SANGVIS_BP_PERIOD
    if periods <= 0:
        return 0
    add = min(periods, max(0, SANGVIS_BP_CAP - cur))
    if add:
        row["number"] = str(cur + add)
    row["last_recover_time"] = str(base + periods * SANGVIS_BP_PERIOD)
    return add


def _sangvis_bp_due(d):
    """是否有到期的 603 恢复（只读；未到点/已满不写盘）。"""
    row = _item_row(d, SANGVIS_BP_ITEM)
    if row is None:
        return False
    try:
        base = int(row.get("last_recover_time") or 0)
        cur = int(row.get("number") or 0)
    except (TypeError, ValueError):
        return False
    return base > 0 and cur < SANGVIS_BP_CAP \
        and state.now() - base >= SANGVIS_BP_PERIOD


def settle_sangvis_bp(d):
    """登录/主页的融合势能时间恢复（幂等）。"""
    return _sangvis_bp_recover(d)


def settle_sangvis_bp_now():
    """没到产出点/已满就不写盘。"""
    if not _sangvis_bp_due(state.load()):
        return 0
    return state.mutate(settle_sangvis_bp,
                        "settleSangvisBp: 融合势能按时间恢复")


def _sangvis_bp_pay(d, cost):
    """扣势能，返回实扣数。按 set_sangvisBpTotal(0x37806D0) 的**公式**推导：

        charge' = min(v, charge)
        free'   = max(0, free + v - total) = max(0, v - charge)
        （v = total - cost）

    ⇒ v >= charge 时 free 减少 cost；v < charge 时 free 先被清零、charge 再降到 v。
    也就是说 **free(603) 先扣，扣完再扣 charge(10603)**（契约 §3.1 的公式，
    文档里“先扣 charge”的散文与公式相反，以公式/客户端行为为准）。
    """
    cost = max(0, int(cost or 0))
    if cost <= 0:
        return 0
    take_free = min(cost, _sangvis_bp_free(d))
    if take_free:
        state.add_item(d, SANGVIS_BP_ITEM, -take_free)
    left = cost - take_free
    take_charge = min(left, _sangvis_bp_charge(d))
    if take_charge:
        state.add_item(d, SANGVIS_BP_CHARGE_ITEM, -take_charge)
    return take_free + take_charge


def _sangvis_bp_cost(req, ctype=0):
    """本场势能消耗：优先请求体 costbp/cost_bp/bp_cost，否则用该关卡的
    item_cost 第二段（与卡片 ⚡ 显示同源）；ctype 非法时回兜底 3。"""
    for key in ("costbp", "cost_bp", "bp_cost"):
        v = (req or {}).get(key)
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n >= 0:
            return n
    try:
        raw = str(SANGVIS_DUPLICATE_ROWS[int(ctype)]["item_cost"] or "")
        parts = raw.split(":")
        if len(parts) == 2 and int(parts[1]) >= 0:
            return int(parts[1])
    except (KeyError, TypeError, ValueError):
        pass
    return SANGVIS_BP_COST_DEFAULT


def _sangvis_str_val(val):
    """JsonData .String 兼容：标量转字符串，数组/对象编码成 JSON 字符串。"""
    if isinstance(val, str):
        return val
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    return str(val)


def _sangvis_str_row(row):
    """按客户端 SangvisDuplicateData..ctor 逐键 .String 的读法归一一行。"""
    return {str(k): _sangvis_str_val(v) for k, v in row.items()}


def _sangvis_duplicate_row(ctype):
    row = dict(SANGVIS_DUPLICATE_ROWS.get(int(ctype) or 0)
               or SANGVIS_DUPLICATE_ROWS[1])
    # award_item 必须是 "type:id:num,type:id:num,…" 字符串：客户端
    # get_ListAwardItem 按 ',' Split 成 List<string>，GetItemIcon 再按 ':'
    # Split 取 type/id/num（运行时 0x250DBD4 反汇编实证）。给 JSON 数组/
    # 对象串会让 Split 结果无法 Int32.Parse。
    row["award_item"] = ",".join(
        "%d:%d:%d" % (int(x.get("reward_type") or 0),
                      int(x.get("reward_id") or 0),
                      int(x.get("reward_num") or 0))
        for x in row["award_item"])
    return _sangvis_str_row(row)


def _sangvis_selected_key(rec, ctype):
    """user_record.sangvis_duplicate_select 里该 ctype 的 award_item_key。

    缺省/脏值回 0；ctype 1/2 是固定奖励（只允许 0），由 _sangvis_award_for
    统一强制。
    """
    sel = (rec or {}).get("sangvis_duplicate_select")
    if isinstance(sel, dict):
        row = sel.get(str(ctype))
        if isinstance(row, dict):
            try:
                return int(row.get("award_item_key") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _sangvis_award_for(ctype, key):
    """(challenge_type, award_item_key) → 奖励条目；越界回该行第一条/None。"""
    try:
        items = SANGVIS_DUPLICATE_ROWS[int(ctype)]["award_item"]
    except (KeyError, TypeError, ValueError):
        return None
    if int(ctype) in (1, 2):
        key = 0                       # 卡 1/2 固定奖励
    try:
        return items[int(key)]
    except (IndexError, TypeError, ValueError):
        return items[0] if items else None


@handler("Sangvis/duplicateAward")
def sangvis_duplicate_award(uid, req):
    """融合演习自选奖励（明文 ack []）。body {"challenge_type":<int>,
    "award_item_key":<int>}。

    客户端 RequestChooseSangvisDuplicateAward::SuccessHandleData(0x27E9874)
    = WWW::get_text → CheckONE → 不解析响应体（gfserver.PLAIN_ACK_ROUTES 已
    注册），成功后只把选中项写 currentSangvisDuplicateData+0x98，**不改背包**
    （§6.2）。所以服务端这里也**只记录选择、不发奖**（FUSION_BATTERY_CONTRACT
    §6.4 定案）：user_record.sangvis_duplicate_select[ctype] = {day,
    award_item_key}，last_type 记最后一次选择的 ctype。

    幂等：同一北京日同一 ctype 可改选（覆盖），不产生发放；奖励统一在
    duplicateBattlefinish 按最后一次选择发放一次（day|challenge_type）。
    ctype 1/2 只允许 key=0（固定奖励），ctype 3 允许 0/1（二选一，0 基，
    对应 GetRewardItemIcon 的 rewardItemNode3/4）。
    """
    ctype = _req_int(req, "challenge_type", 0)
    key = _req_int(req, "award_item_key", 0)
    day = str(_bj_day_start(state.now()))
    items = (SANGVIS_DUPLICATE_ROWS.get(ctype) or {}).get("award_item") or []
    valid = (ctype in (1, 2, 3) and 0 <= key < len(items)
             and not (ctype in (1, 2) and key != 0))

    if not valid:
        state.log_note("Sangvis/duplicateAward 忽略非法选择 type=%s key=%s"
                       % (ctype, key))
        return []

    def apply(d):
        rec = d.setdefault("user_record", {})
        sel = rec.get("sangvis_duplicate_select")
        if not isinstance(sel, dict):
            sel = {}
        sel[str(ctype)] = {"day": day, "award_item_key": key}
        sel["last_type"] = ctype
        rec["sangvis_duplicate_select"] = sel
        return True

    state.mutate(apply, "Sangvis/duplicateAward 记录选择 type=%s key=%s"
                       % (ctype, key))
    return []


@handler("Sangvis/duplicateBattlefinish")
def sangvis_duplicate_battlefinish(uid, req):
    """融合演习结算（发奖 + 势能）。C# 发送器(0x28257D4)无 body，但
    SuccessJsonHandleData(0x2825948) 只剩 xlua DelegateBridge 热修转发
    （__Hotfix0_）→ 真实请求体/解析在 Lua（metadata 348064 邻域键串
    challenge_type/if_win/sangvis_duplicate_info_id/…）。

    响应键（BattleController::RequestSangvisSimBattleFinishHandle
    0x2169608，FUSION_BATTERY_CONTRACT §4）：
      · get_reward_type/get_reward_id/get_reward_num（int）——本次实际发放
        奖励的 type/id/num，键名由 keyscan 144219 验证；败局/无效局回 0/0/0。
      · recover_bp_and_item603（int，可选）——仅当本次时间恢复恰好把 603 补
        到 6 时发 1（客户端会把 603/普通 BP 都设 6 并跳过本地扣减）。
      · **不要**回 surpluseBattleNum：0x2169608 不读该 JSON 键，无 recover
        键时的客户端扣减量来自 [GameData+0xB8+0xAA8]+0x64（来源未定位）。
    另外保留 duplicateIndex 同形（三行 sangvis_duplicate_info + win_counter）
    + 标准增量键（_simulation_response）。**不要**进 PLAIN_ACK_ROUTES。

    发奖口径（§6.4）：按 duplicateAward 记录的最后选择取该行 award_item，
    同一「北京日 + challenge_type」只发一次；重放返回**同一组** 4 键且不再
    入账/扣势能（user_record.sangvis_duplicate_battle_award 记上次数值）。
    当日首次胜利才扣势能（cost 优先取请求体 costbp，缺省 1；按
    set_sangvisBpTotal 公式先扣 603 再扣 10603，见 _sangvis_bp_pay）。
    败局/缺 if_win 不发奖。
    """
    ctype = _req_int(req, "challenge_type", 0)
    if_win = _req_int(req, "if_win", 0)
    cost = _sangvis_bp_cost(req, ctype)

    def apply(d):
        rec = d.setdefault("user_record", {})
        use = ctype
        if use not in (1, 2, 3):
            # body 可能没有 challenge_type（Lua 热修路径）：用最后一次选择
            sel = rec.get("sangvis_duplicate_select")
            if isinstance(sel, dict):
                try:
                    use = int(sel.get("last_type") or 0)
                except (TypeError, ValueError):
                    use = 0
        out = {"pkg": _package(), "type": 0, "id": 0, "num": 0,
               "recover": 0, "granted": False, "replay": False}
        # 先把到期的 603 时间恢复结算掉（写盘由本次 mutate 承载）
        refilled = _sangvis_bp_recover(d)
        if use not in (1, 2, 3) or not if_win:
            return out
        day = str(_bj_day_start(state.now()))
        done = set(str(rec.get("sangvis_duplicate_battle_claimed")
                       or "").split(";")) - {""}
        ck = "%s|%d" % (day, use)
        awards = rec.get("sangvis_duplicate_battle_award")
        if not isinstance(awards, dict):
            awards = {}
        if ck in done:
            prev = awards.get(str(use)) or {}
            if str(prev.get("day")) == day:
                out.update({"type": int(prev.get("type") or 0),
                            "id": int(prev.get("id") or 0),
                            "num": int(prev.get("num") or 0),
                            "replay": True})
            return out                   # 当日已结算：幂等，不再发/扣
        award = _sangvis_award_for(use, _sangvis_selected_key(rec, use))
        if award is None:
            return out
        atype = int(award.get("reward_type") or 0)
        aid = int(award.get("reward_id") or 0)
        anum = int(award.get("reward_num") or 0)
        pkg = _package()
        if atype == 2:                   # 5087 gift → gift_with_user_info
            pkg["gift"] = "%d-%d" % (aid, anum)
        else:                            # 5000 item
            pkg["item_ids"] = "%d-%d" % (aid, anum)
        _grant_package(d, pkg)
        if refilled and _sangvis_bp_free(d) >= SANGVIS_BP_CAP:
            # 本次恢复到满：发 recover 键；客户端会跳过本地扣减，所以服务端
            # 也不再扣（否则顶栏 6 与真实背包不一致）。
            out["recover"] = 1
        else:
            _sangvis_bp_pay(d, cost)
        wins = d.setdefault("sangvis_duplicate_win", {})
        try:
            cur = int(wins.get(str(use)) or 0)
        except (TypeError, ValueError):
            cur = 0
        wins[str(use)] = str(cur + 1) if isinstance(
            wins.get(str(use)), str) else cur + 1
        # 任务进度：融合演习（5188 sangvis_exercise「融合演习 3 次」，
        # carnival_goto_page_info 的 sangvis_exercise → MissionSelection-2-7
        # 就是融合演习入口）。只在「当日首次胜利、真发奖」这条分支记：
        # 上面的重放分支（ck in done）与败局/无效 type 都已 return，
        # 不会重复计数。
        _quest_tick(d, "sangvis_exercise")
        # 5189 identity=7「累计完成12次模拟作战或融合演习」
        # （type=combat_simulation, count=12，官方文案含融合演习）：
        # 与 sangvis_exercise 同处成功首胜分支记一次；5188 identity=14
        # 已由 sangvis_exercise 覆盖。
        _quest_tick(d, "combat_simulation")
        done.add(ck)
        # 只留近 3 天的记录，防止无限膨胀
        keep = sorted(x for x in done if x.split("|", 1)[0] >= str(
            int(day) - 3 * 86400))
        rec["sangvis_duplicate_battle_claimed"] = ";".join(keep)
        awards[str(use)] = {"day": day, "type": atype, "id": aid,
                            "num": anum}
        rec["sangvis_duplicate_battle_award"] = awards
        out.update({"pkg": pkg, "type": atype, "id": aid, "num": anum,
                    "granted": True})
        return out

    res = state.mutate(
        apply, "Sangvis/duplicateBattlefinish type=%s win=%s cost=%s"
        % (ctype, if_win, cost))
    if res["replay"]:
        state.log_note("Sangvis/duplicateBattlefinish 重放 type=%s win=%s "
                       "→ 复用当日奖励 %s/%s/%s" % (
                           ctype, if_win, res["type"], res["id"], res["num"]))
    elif not res["granted"]:
        state.log_note("Sangvis/duplicateBattlefinish type=%s win=%s 未发奖"
                       "（败局/缺 if_win/无效 type）" % (ctype, if_win))
    resp = sangvis_duplicate_index(uid, {})
    resp.update(_simulation_response(res["pkg"]))
    resp["get_reward_type"] = res["type"]
    resp["get_reward_id"] = res["id"]
    resp["get_reward_num"] = res["num"]
    if res["recover"]:
        resp["recover_bp_and_item603"] = 1
    return resp
