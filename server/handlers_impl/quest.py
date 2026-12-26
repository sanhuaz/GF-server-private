"""handlers.py 任务账本域原文搬运（源：server/handlers.py「生涯任务进度」26501-26976、「任务进度账本」26977-27192、「日常/周常领奖账本」27193-27356、「每日任务抽签」27357-27917、「图鉴/任务/活动」14361-14781、「M17 基础体验」27918-28313；_career_int/_quest_period_ends/QUEST_PROGRESS_KEY/_quest_tick 四处定义已上提 .common 未搬，此处 import 使用）。"""
import calendar
from collections import Counter
from copy import deepcopy
from itertools import product
import json
import os
import random
import re
import threading
import time

import state

from .common import _career_mail_open, _client_mails, _save_mails, mails_content
from .common import l1, stc, handler, _career_int, _bj_day_start, _fi_int, _prize_package, _merge_package, _stc_zip_rows, BASE, QUEST_PROGRESS_KEY, _quest_period_ends, _quest_ensure_period, _package, _grant_package, _int_csv, _mi_int, _game_config_str, _gun_row_by_id


# ================================================================ 生涯任务进度
# 5167 的 count 是目标量，condition 是筛选条件。客户端按 type 读字符串。
CAREER_CLAIM_LEDGER_FILE = os.path.join(BASE, "data", "career_claim_ledger.json")
_CAREER_KEY = "_career_quests"

# 只收既有结算点确认的增量。周期任务值、库存规模、请求中的数量都不能作历史事件数。
_CAREER_EVENTS = {
    "develop_gun", "special_develop_gun", "develop_equip", "retire_gun",
    "eat_equip", "eat_fairy", "adjust_fairy", "operation", "map_capture",
    "sangvis_daily_retrieval", "get_vehicle_component", "adopt_pet",
    "squad_eat_chip_num", "combine_gun", "change_gender",
}
_CAREER_ALIASES = {"eat": "eat_gun", "procurement": "gasha_count",
                   "auto_battle": "auto_mission", "consume_aid": "sangvis_aided_retrieval"}
# 其他同名事件仅从成就实值桥接，不用同类物品数量推算次数。
_CAREER_HISTORY = _CAREER_EVENTS | set(_CAREER_ALIASES.values()) | {
    "special_develop_fairy", "adjust_equip", "coffeeshop_comic", "explore_has_time", "from_friend_build_coin",
    "get_vehicle_component_rank5", "open_gift", "sangvis_disassemble", "sangvis_resolution",
    "sangvis_skillpractic", "sangvis_transport", "squad_base_data_analyse",
    "squad_get_chip", "squad_get_type1_unit", "squad_level_max", "squad_rank_max",
    "squad_senior_data_analyse", "squad_up_advanced_times", "squad_up_rank",
    "squad_up_skill_times", "uniform_get_color", "upgrade", "upgrade_fairy",
    "vehicle_defeat_challenge_1", "vehicle_kill", "vehicle_progress",
}


def _career_events(d):
    history = d.get("achievement_progress") or {}
    owner = str((d.get("user_info") or {}).get("id") or "")
    if not isinstance(history, dict) or (owner and str(history.get("user_id") or owner) != owner):
        history = {}
    saved = d.get(_CAREER_KEY, {}).get("events", {})
    return {k: max(0, _career_int(saved.get(k)), _career_int(history.get(k)))
            for k in _CAREER_HISTORY}


def _career_tick(d, keys, n):
    hits = {_CAREER_ALIASES.get(k, k) for k in keys
            if k in _CAREER_EVENTS or k in _CAREER_ALIASES}
    if hits and n > 0:
        current = _career_events(d)
        events = d.setdefault(_CAREER_KEY, {}).setdefault("events", {})
        for k in hits:
            events[k] = current[k] + n


def _rows_of(d, key):
    rows = d.get(key) or []
    if isinstance(rows, dict):
        rows = rows.values()
    elif not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _career_quest_rows():
    return [r for r in _stc_zip_rows(5167) if isinstance(r, dict)]


def _career_grade_rows():
    return [r for r in _stc_zip_rows(5169) if isinstance(r, dict)]


def _career_teams(d, guns):
    """同一梯队，按实例与 location 验证。阵型 position 和扩编 number 不参与。"""
    limits = d.get("max_limit") if isinstance(d.get("max_limit"), dict) else {}
    cap = _mi_int(limits, "maxteam") or _mi_int(d.get("user_info"), "maxteam") or 14
    occupied = {_mi_int(t, "team_id") for t in _rows_of(d, "sangvis_team_with_user_info")
                if any(_mi_int(x, "sangvis_with_user_id") > 0 for x in _rows_of(t, "info"))}
    teams = {}
    instances = Counter(_career_int(g.get("id")) for g in guns)
    for g in guns:
        tid = _career_int(g.get("team_id"))
        if 1 <= tid <= min(cap, 14) and tid not in occupied:
            teams.setdefault(tid, []).append(g)
    types = {r[0]: r[9] for r in _stc_zip_rows(5005) if len(r) > 9}
    full = {tid: group for tid, group in teams.items()
            if len(group) == 5 and {str(g.get("location")) for g in group} == {"1", "2", "3", "4", "5"}
            and all(_career_int(g.get("id")) > 0 and instances[_career_int(g.get("id"))] == 1
                    and _career_int(g.get("gun_id")) in types for g in group)}
    out = {"gun5_into_team": int(bool(full)), "gun5_into_team2": int(2 in full)}
    if full:
        # 5109 自动编队的第 5 列是 格:枪种[:可选枪种]。只比较枪种组成。
        teams = {tuple(sorted(types.get(_mi_int(g, "gun_id"), 0) for g in group))
                 for group in full.values()}
        for row in _stc_zip_rows(5109):
            if 1 <= row[0] <= 5:
                choices = [list(map(int, s.split(":")[1:])) for s in row[4].split(",")]
                out["team_from_%d" % row[0]] = int(any(
                    tuple(sorted(group)) in teams for group in product(*choices)))
    return out


def _career_missions(d, values):
    wins, gold = {}, set()
    for row in _rows_of(d, "mission_with_user_info"):
        mid = _mi_int(row, "mission_id")
        n = max(_mi_int(row, "win_counter"), int(_mi_int(row, "medal1") == 1))
        if mid > 0 and n > 0:
            wins[mid] = max(wins.get(mid, 0), n)
            if _mi_int(row, "bestrank") >= 5:
                gold.add(mid)
    # 5016 的 [if_emergency, campaign, sub] 只认正篇；2 是副本，3 才是夜战。
    modes = {0: "normal", 1: "emergency", 3: "night"}
    chapters = {}
    for r in _stc_zip_rows(5016):
        if len(r) < 7:
            continue
        mid, dup, camp, sub, mode = r[0], r[1], r[4], r[5], r[6]
        if dup in (1, 2, 3, 5) and mode == 2 and mid in wins:
            values["mission_duplicate_type%d" % dup] += wins[mid]
        if dup or camp < 0 or sub < 1 or mode not in modes:
            continue
        if mode == 0:
            chapters.setdefault(camp, set()).add(mid)
        if mid in wins:
            values["mission_emergency_%d_%d_%d" % (mode, camp, sub)] = 1
            values["complete_%s_mission" % modes[mode]] += 1
    values["complete_campaign"] = sum(mids <= wins.keys() for mids in chapters.values())
    return wins, gold


_CAREER_LEVELS = {
    "c_gun_level": ("gun", "gun_level"), "c_gun_skill_level": ("gun", "skill1"),
    "c_gun_skill2_level": ("gun", "skill2"), "c_equip_enhancement": ("equip", "equip_level"),
    "c_fairy_level": ("fairy", "fairy_lv"), "c_fairy_rank": ("fairy", "quality_lv"),
    "c_fairy_skill_level": ("fairy", "skill_lv"),
    "c_sangvis_level": ("sangvis", "sangvis_level"),
    "c_sangvis_advance": ("sangvis", "sangvis_advance"),
    "c_squad_rank": ("squad", "rank"), "c_squad_level": ("squad", "squad_level"),
    "c_squad_chip_level": ("chip", "chip_level"),
}


def _career_progress_index(d):
    """每次同步只扫一次 L1，各条件共用同一张快照。"""
    values = Counter(_career_events(d))
    wins, gold = _career_missions(d, values)
    pools = {name: _rows_of(d, name + "_with_user_info")
             for name in ("gun", "equip", "fairy", "sangvis", "squad", "chip", "sangvis_chip",
                          "vehicle", "vehicle_component", "skin")}
    guns = pools["gun"]
    values.update(_career_teams(d, guns))
    for n in (1, 2, 3):
        values["up_mod%d" % n] = sum(_mi_int(g, "if_modification") >= n for g in guns)
    # 5167 #169 是首次升级二技能。已有二技能 2..10 级也能证明至少升过一次。
    values["upgrade2"] = int(any(2 <= _mi_int(g, "skill2") <= 10 for g in guns))
    values["favor100_gun"] = sum(_mi_int(g, "favor") >= 1000000 for g in guns)
    values["soul_bond_gun"] = sum(_mi_int(g, "soul_bond") > 0 for g in guns)
    for name in ("fairy", "equip", "sangvis_chip", "skin"):
        field = "chip_id" if name == "sangvis_chip" else name + "_id"
        values["different_" + name] = len({_mi_int(r, field) for r in pools[name]
                                            if _mi_int(r, field) > 0})
    equip_defs = {r[0]: r for r in _stc_zip_rows(5038) if len(r) > 5}
    wearers = {_mi_int(g, "id"): g for g in guns if _mi_int(g, "id") > 0}
    for eq in pools["equip"]:
        info = equip_defs.get(_mi_int(eq, "equip_id"))
        if not info:
            continue
        values["rank5_equip"] += int(info[3] == 5)
        g = wearers.get(_mi_int(eq, "gun_with_user_id"))
        if g and _mi_int(eq, "id") > 0 and any(
                _mi_int(g, "equip%d" % i) == _mi_int(eq, "id") for i in range(1, 5)):
            values["gun_equip_type_%d" % info[5]] = 1

    facilities, comfort = Counter(), Counter()
    for r in _rows_of(d, "outhouse_establish_info"):
        kind = _mi_int(r, "establish_type")
        facilities[kind] = max(facilities[kind], _mi_int(r, "establish_lv"))
    for r in _rows_of(d, "dorm_score_info"):
        room = _mi_int(r, "dorm_id")
        if room > 0:
            comfort[room] = max(comfort[room], _mi_int(r, "score"))
    values["dorm_comfort"] = sum(comfort.values())
    # 5221 node_type=3 的 slot_id 才是实际解锁槽，不能用任意节点数代替。
    slots = {(r[1], r[0]): r[7] for r in _stc_zip_rows(5221) if len(r) > 7 and r[6] == 3}
    for v in pools["vehicle"]:
        vid = _mi_int(v, "vehicle_id")
        if vid != 1:
            continue
        values["different_vehicle_1"] = 1
        opened = {slots[vid, node] for node in _int_csv(v.get("unlocked_nodes"))
                  if (vid, node) in slots}
        values["vehicle_unlock_slot1"] = max(values["vehicle_unlock_slot1"], len(opened))
    kinds = {r[0]: r[5] for r in _stc_zip_rows(5218) if len(r) > 5}
    for r in pools["vehicle_component"]:
        k = kinds.get(_mi_int(r, "component_id"))
        if k in range(5):
            lv = _mi_int(r, "level")
            for key in ("vehicle_component_level", "vehicle_component_level_type%d" % k):
                values[key] = max(values[key], lv)

    levels = {key: [_mi_int(x, field) for x in pools[pool]]
              for key, (pool, field) in _CAREER_LEVELS.items()}
    # 旧档中 skillN 也可能是技能组号，绝不能当等级相加。
    skills = ([_mi_int(r, "skill%d" % i) for i in (1, 2, 3)] for r in pools["squad"])
    levels["c_squad_allskills_level"] = [sum(s) for s in skills if all(0 <= n <= 10 for n in s)]
    try:
        doc = json.loads((d.get("guide_info") or {}).get("guide") or "{}")
        course = doc.get("course", [])
    except (ValueError, AttributeError, TypeError):
        course = []
    return values, levels, facilities, wins, gold, course


def _career_actual(row, ix):
    values, levels, facilities, wins, _, _ = ix
    typ, cond = row["type"], _career_int(row["condition"])
    if typ in levels:
        return sum(x >= cond for x in levels[typ]) if cond > 0 else 0
    if typ == "c_establish_up":
        return facilities[cond]
    if typ == "c_tutorial_mission":
        return int(cond in wins)
    return values[typ]


def _career_unlocked(d, row, ix, done):
    values, _, _, wins, gold, course = ix
    if _mi_int(d.get("user_info"), "lv") < _mi_int(row, "unlock_lv"):
        return False
    if row["unlock_label"]:
        kind, _, num = row["unlock_label"].partition(":")
        if kind == "mission" and _career_int(num) not in wins:
            return False
        if kind == "bestrank1" and len(gold) < _career_int(num):
            return False
    if row["unlock_ids"]:
        typ, _, target = row["unlock_ids"].partition(":")
        if values[typ] < _career_int(target):
            return False
    slot = _mi_int(row, "unlock_course")
    if slot and not (isinstance(course, list) and slot < len(course) and str(course[slot]) == "1"):
        return False
    parent = _mi_int(row, "new_unlock_ids")
    return parent <= 0 or str(parent) in done


def _career_legacy():
    """读坏时停止发放，避免将坏账视为空账。"""
    try:
        with open(CAREER_CLAIM_LEDGER_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("claimed"), dict):
        return data["claimed"]
    return None


def _career_mail_fields(row, player, now, mid):
    from .battle_settle import _mission_reward_mail_row
    from .common import _prize_all_row
    prize = _prize_all_row(row["prize_id"])
    if not prize:
        return None
    # 沿用完整邮件行形状，保留 5079 的原始带参串。主键由生涯账本统一分配。
    try:
        letter = _mission_reward_mail_row(row["prize_id"], player, now, [], prize)
    except (ValueError, TypeError):
        return None
    for k in ("gun_id", "skin"):
        if letter[k] == "0":
            letter[k] = ""
    letter.update(id=str(mid), type="21", sub_id=str(row["id"]),
                  end_time=str(min(2147483647, now + 10*365*86400)))
    return letter


def _career_reconcile(d, mails, legacy, *, issue):
    """在 state 锁内核对两种历史凭据。领取入口只认已经存在的原信。"""
    rows = _career_quest_rows()
    book = d.setdefault(_CAREER_KEY, {})
    done = book.setdefault("done", {})
    paid = book.setdefault("paid", {})
    ids = book.setdefault("mail_id", {})
    player = str(state.ui(d).get("id") or "")
    now = state.now()
    used = Counter(_career_int(m.get("id")) for m in mails)
    # 删信后的主键同样保留，不让迟到的旧单领命中新奖励。
    reserved = set(used) | {_career_int(i) for i in ids.values()}
    largest = max((i for i in reserved if 0 < i < 2147483647), default=0)
    next_id = max(1000000, largest + 1)
    originals = {}
    received = {}
    for pos, m in enumerate(mails):
        if str(m.get("type")) != "21" or str(m.get("user_id") or player) != player:
            continue
        key = str(m.get("sub_id"))
        if str(m.get("if_received")) == "1":
            received[key] = _career_int(m.get("id"))
        else:
            originals.setdefault(key, []).append((pos, m))

    ix = _career_progress_index(d)
    # 保存有来源的非零历史下限。成就后置也记录同一事件，不能再相加。
    for k in _CAREER_HISTORY:
        if ix[0][k] > 0:
            book.setdefault("events", {})[k] = ix[0][k]
    counts = {}
    for r in rows:
        qid = r["id"]
        key = str(qid)
        if key in legacy or key in received:
            paid[key] = 1
            if 0 < received.get(key, 0) <= 2147483647:
                ids.setdefault(key, received[key])
        if key in paid:
            done[key] = 1
        actual = _career_actual(r, ix)
        if key not in done and _career_unlocked(d, r, ix, done) and actual >= r["count"]:
            done[key] = 1
        counts[qid] = max(actual, r["count"]) if key in done else actual
        if key not in done and _mi_int(d.get("user_info"), "lv") < _mi_int(r, "unlock_lv"):
            counts[qid] = 0
        if key not in done or key in paid:
            continue
        letters = originals.get(key, [])
        if letters:
            # 旧信补齐缺列，不续期、不解锁、不改变已有附件。碰撞的主键禁止领取。
            valid = [(pos, m) for pos, m in letters
                     if re.fullmatch(r"[1-9][0-9]{0,9}", str(m.get("id")))
                     and int(m["id"]) <= 2147483647 and used[int(m["id"])] == 1]
            if valid:
                pos, letter = next((p for p in valid if int(p[1]["id"]) == ids.get(key)), valid[0])
                mid = ids[key] = int(letter["id"])
                if issue and (len(letter) < 34 or not isinstance(letter["id"], str)
                              or letter["type"] != "21" or letter["sub_id"] != key):
                    defaults = _career_mail_fields(r, player, now, mid)
                    if defaults:
                        mails[pos] = dict(defaults | letter, id=str(mid), type="21", sub_id=key)
            else:
                ids.pop(key, None)
            continue
        if not issue:
            continue
        # 上次 L1 已提交、邮件文件未写成时，尽量复用同一主键。
        mid = ids.get(key)
        if type(mid) is not int or not 0 < mid <= 2147483647 or mid in used:
            if next_id >= 2147483647:
                next_id = 1
            while next_id in reserved:
                next_id += 1
            mid = next_id
            next_id += 1
        letter = _career_mail_fields(r, player, now, mid)
        if letter:
            mails.append(letter)
            reserved.add(mid)
            ids[key] = mid
    return counts


def _career_save_mails(d, mails, *, paid_only=False):
    """L1 是权威记录。只能在 L1 原子替换成功后刷新邮箱副本。"""
    paid = d[_CAREER_KEY]["paid"]
    player = str(state.ui(d).get("id") or "")
    for i, m in enumerate(mails):
        if (str(m.get("type")) == "21" and str(m.get("sub_id")) in paid
                and str(m.get("user_id") or player) == player and str(m.get("if_received")) != "1"):
            mails[i] = dict(m, if_received="1", if_read="1")
    cached = mails_content(for_update=True)
    if mails != cached:
        old = cached[:]
        cached[:] = mails
        try:
            _save_mails()
        except OSError:
            cached[:] = old
            if not paid_only:
                raise
            # 奖励和 paid 已落盘，不能让重试成为再次发奖的理由。下次同步修复投影。
            state.log_note("career mail projection deferred")


def _career_snapshot(event=None):
    """home、任务、待办和邮件使用同一时点的进度和邮件；无变化不写存档。"""
    with state._lock:
        d = state.load()
        before = deepcopy(d.get(_CAREER_KEY))
        if event:
            _career_tick(d, (event,), 1)
        mails = list(mails_content(for_update=True))
        legacy = _career_legacy()
        if legacy is None:
            state.log_note("career ledger unreadable, awards suspended")
        counts = _career_reconcile(d, mails, legacy or {}, issue=legacy is not None)
        if d[_CAREER_KEY] != before:
            state.save(d, "career sync")
        _career_save_mails(d, mails)
        return d, counts, _client_mails(mails, d)


def _career_counts(counts):
    groups = {}
    for r in _career_quest_rows():
        groups.setdefault(r["type"], {})[r["id"]] = counts[r["id"]]
    # 506：条件行按 qid 定位，即使 condition 相同也保留各自的 id。
    return {typ: (",".join("%d-%d" % pair for pair in progress.items())
                  if typ.startswith("c_") or typ == "squad_get_chip"
                  else str(max(progress.values())))
            for typ, progress in groups.items()}


def _career_grades(d):
    """每组按 grade 顺序停在首个未领完的档；全领完显示 5169 末档。"""
    paid = d[_CAREER_KEY]["paid"]
    pending = {r["grade_id"] for r in _career_quest_rows() if str(r["id"]) not in paid}
    groups = {}
    for g in sorted(_career_grade_rows(), key=lambda x: (x["grade"], x["id"])):
        groups.setdefault(str(g["group"]), []).append(g["id"])
    return {k: str(next((i for i in grades if i in pending), grades[-1]))
            for k, grades in groups.items()}


def _career_grade_list(d):
    done = d[_CAREER_KEY]["done"]
    groups = {}
    for r in _career_quest_rows():
        if str(r["id"]) in done:
            groups.setdefault(r["grade_id"], []).append(str(r["id"]))
    return [{"grade_id": gid, "accomplish_quest_ids": ",".join(groups[gid])}
            for gid in sorted(groups)]


def _career_accomplish_csv(d):
    book = d[_CAREER_KEY]
    return ",".join(sorted(book["done"].keys() - book["paid"].keys(), key=int))


def _career_claim(d, mails, *, grade=None, mid=None):
    """三条领取路径在同一把 state._lock 内调用。邮件只选目标，发奖依据 5167→5079。"""
    from .common import _career_grant
    empty = {"career_mail_ids": []}
    if not any(str(m.get("type")) == "21" and str(m.get("if_received")) != "1"
               and (mid is None or str(m.get("id")) == mid) for m in mails):
        return empty
    legacy = _career_legacy()
    if legacy is None:
        return empty
    _career_reconcile(d, mails, legacy, issue=False)
    book = d[_CAREER_KEY]
    rows = {str(r["id"]): r for r in _career_quest_rows()}
    now = state.now()
    player = str(state.ui(d).get("id") or "")
    selected = {}
    for m in mails:
        key = str(m.get("sub_id"))
        row = rows.get(key)
        if (not row or str(m.get("type")) != "21" or str(m.get("user_id") or player) != player
                or key in book["paid"] or key not in book["done"]
                or book["mail_id"].get(key) != _mi_int(m, "id")
                or (grade is not None and grade != row["grade_id"])
                or (mid is not None and mid != str(m.get("id")))
                or str(m.get("if_locked", 0)) != "0" or not _career_mail_open(m, now)):
            continue
        selected[key] = row
    if not selected:
        return empty
    # 整批试算，未识别的列、坏参数、旧库存结构均不能触发部分发奖或销账。
    trial = deepcopy(d)
    try:
        pkg = _career_grant(trial, [r["prize_id"] for r in selected.values()])
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, OSError):
        state.log_note("career rejected qids=" + ",".join(selected))
        return empty
    trial[_CAREER_KEY]["paid"].update(dict.fromkeys(selected, 1))
    pkg["career_mail_ids"] = [book["mail_id"][k] for k in selected]
    d.update(trial)
    return pkg


# ---------------------------------------------------------------- 任务进度账本
#
# 2026-11-19：进度以前恒 0（_daily_block/_weekly_row/_weekly_block 都注了
# 「无计数器源」）。但客户端把 progress 当**累计计数**用（WeekQuestInfo.
# get_IsAccomplished 拿任务行的 type 查字典，跟任务行的目标数量比大小），
# 所以玩法一动作就该 +1，否则任务永远做不完、红点不出。
#
# 账本落在 L1 的 quest_progress：
#   {"day": <当日结束 epoch>, "week": <本周结束 epoch>,
#    "daily": {type: n}, "weekly": {type: n}}
# 读侧用 _quest_progress_view 校验周期（跨日/跨周即视为 0，旧桶等下一次
# tick 覆盖，不清空——l1 是热加载的，少写一次盘就少一次风险）。
def _quest_progress_view(d, now=None):
    """当前周期的进度桶 (daily, weekly)；跨周期返回空字典。"""
    now = state.now() if now is None else now
    day_end, week_end = _quest_period_ends(now)
    rec = d.get(QUEST_PROGRESS_KEY)
    if not isinstance(rec, dict):
        return {}, {}
    try:
        day_ok = int(rec.get("day") or 0) == int(day_end)
        week_ok = int(rec.get("week") or 0) == int(week_end)
    except (TypeError, ValueError):
        return {}, {}
    daily = rec.get("daily") if day_ok else None
    weekly = rec.get("weekly") if week_ok else None
    return (daily if isinstance(daily, dict) else {},
            weekly if isinstance(weekly, dict) else {})


# daily_complete / weekly_complete 不是「动作计数」，而是**派生值**：
# 官方样本 Index/home 的 weekly.progress 里 weekly_complete=8、同一份
# accomplish_quest_list="8,6,1,3,5,7,9,10"（8 条），而 5189.weekly_complete
# 行的 count=4 —— 若它是「达标一次 +1」，达到 4 之后就不再涨，不会等于 8。
# 所以它是「已完成任务条数」，由读侧按当前 progress 现算，不落账本（落账本
# 会和 tick 的时序打架）。官方 home 样本没有 daily 块，daily_complete 按
# 同构推断（5188 的 daily_complete 行 count=4、daily_progress="6:8317" 是
# 「完成 6 条领每日奖」的门槛，与「条数」语义一致）。
def _quest_complete_count(table_id, prog, skip_type="", only_ids=None):
    """已达标任务条数（daily_complete / weekly_complete 的官方口径）。"""
    return len(_quest_done_ids(table_id, prog, only_ids=only_ids,
                               skip_type=skip_type))


def _quest_progress_out(keys, prog, complete_key=None, complete_value=None):
    """progress 字典：表里每个 type 键都有值，缺键补 0。

    complete_key 是派生键（daily_complete / weekly_complete），值由调用方
    现算后传入；其余键直接取账本，缺键/坏值一律 0。
    """
    out = {}
    for k in keys:
        key = str(k)
        try:
            out[key] = int(prog.get(key) or 0)
        except (TypeError, ValueError):
            out[key] = 0
    if complete_key:
        out[complete_key] = max(0, int(complete_value or 0))
    return out


def _quest_id_list(table_id):
    """5188/5189 的 identity 列 → [任务 id]（表缺失回 []）。"""
    ids = []
    for row in _stc_zip_rows(table_id):
        if not isinstance(row, dict):
            continue
        qid = _career_int(row.get("identity"))
        if qid > 0:
            ids.append(qid)
    return ids


# 官方 home weekly.progress 的统计键（server/samples/samples.json:248204-248240，
# 共 41 键）。客户端 WeekQuestInfo.get_IsAccomplished 用任务行的 type 直接查
# 这个字典，缺键 = KeyNotFoundException（r21 logcat:4475 / crashlog:14044）。
# 服务端没有每日/每周计数器源，值一律 0：不假报完成，也就不会生成可领取红点，
# 但键必须齐全，否则 Badge.UpdateBadge 链会抛异常。
_WEEKLY_PROGRESS_KEYS = (
    "fix", "win_robot", "win_person", "win_boss", "win_armorrobot",
    "win_armorperson", "operation", "s_win", "eat", "develop_gun",
    "upgrade", "coin_mission", "develop_equip", "special_develop_gun",
    "adjust_equip", "eat_equip", "special_develop_equip", "adjust_fairy",
    "eat_fairy", "squad_data_analyse", "squad_eat_chip", "win_normal",
    "win_armor", "complete_squad_daily", "retire_gun", "explore",
    "sangvis_daily_retrieval", "sangvis_exercise", "consume_aid",
    "procurement", "win_enemy", "chess", "sp_develop", "upgrade_skill",
    "auto_battle", "battery_collect", "map_capture", "daily_complete",
    "develop_all", "combat_simulation", "weekly_complete",
)


def _quest_type_keys(table_id):
    """表里的 type 列 → progress 的键（客户端用 type 查，identity 不是键）。

    5188/5189 的 type 才是 WeekQuestInfo 的查表键（官方样本 weekly.progress
    的键全部是 win_normal/s_win/... 这类 type）。本函数按表内容生成，表缺失
    时回空列表。
    """
    keys = []
    for row in _stc_zip_rows(table_id):
        if not isinstance(row, dict):
            continue
        key = str(row.get("type") or "").strip()
        if key and key not in keys:
            keys.append(key)
    return keys


def _quest_done_ids(table_id, prog, only_ids=None, skip_type=""):
    """按 5188/5189 的 count 列 + 当前 progress 算出已达标任务的 identity。

    客户端 get_IsAccomplished 的判据是 `current_count >= condition` 且
    `condition > 0`（DailyQuestInfo::get_IsAccomplished 0x2ebed18：
    0x2ebed88 get_condition → 0x2ebed8c cmp/b.ge，0x2ebeda4 cset gt）。
    condition 就是任务行的 count 列，而 progress 的键是 type（不是
    identity），所以这里必须经表行把 type 映射回 identity。

    only_ids：只在这些 identity 里判（daily 只认当天抽中的 8 条）；
    skip_type：跳过某个 type（weekly_complete 的自指行不能算自己）。
    """
    out = []
    want = None if only_ids is None else set(only_ids)
    for row in _stc_zip_rows(table_id):
        if not isinstance(row, dict):
            continue
        qid = _career_int(row.get("identity"))
        if qid <= 0 or (want is not None and qid not in want):
            continue
        typ = str(row.get("type") or "").strip()
        if not typ or typ == skip_type:
            continue
        need = _career_int(row.get("count"))
        if need <= 0:
            continue
        try:
            cur = int(prog.get(typ) or 0)
        except (TypeError, ValueError):
            cur = 0
        if cur >= need:
            out.append(qid)
    return out


def _quest_accomplish_csv(ids):
    """accomplish_quest_list：**已领取**任务 identity 的逗号串（空则 "0"）。

    客户端 DailyQuestOverallInfo::InitAccomplishList（0x2ebef88 起，Daily 段
    被反作弊剥离、Weekly 同模板 0x34bf0a4）对该键做 Split(',') + Int32.Parse，
    空串必抛 FormatException，所以没有已领项时兜底 "0"（0 不是任何任务的
    identity，等价于空集合）。
    """
    return ",".join(str(int(x)) for x in ids) or "0"


def _refresh_count_csv(ids):
    """refresh_count：任务列表里每个任务一个刷新计数。

    DailyQuestOverallInfo/WeeklyQuestOverallInfo::InitRefreshList
    （VA 0x2ec0614 / 0x34bf3fc）把 refresh_count 按 ',' Split 后
    Int32.Parse 存进 +0x50 数组；GetRefreshCount（0x2ec07a8 / 0x34bf590）
    用 DailyWeekItem.refresh_index（任务是 daily/weekly 列表里的第几个，
    由 GetRefershIndexById 0x2ec0138 / 0x34befa0 算出）索引该数组。
    只发 "0"（1 个元素）时，打开任务面板初始化第二行就
    IndexOutOfRangeException（r23 logcat 4707/4723/5728/5741）。
    这里给每个任务一个 0（=未刷新）；列表为空时仍发 "0"，避免
    Split 后对空串调用 Int32.Parse。
    """
    return ",".join("0" for _ in ids) or "0"


# ------------------------------------------------------------ 日常/周常领奖账本
#
# 2026-11-19：每日/每周任务以前只「显示」（progress 恒 0、没有领奖入口）。
# 进度账本接通后（见 QUEST_PROGRESS_KEY），领奖要真正发奖且**幂等**：
# 同一任务第二次请求回空包，跨日后同一条每日任务可以重新领。
#
# 账本形状（data/quest_claim_ledger.json）：
#   {"claimed": {"daily": {"<identity>": {"time": <epoch>}}, "weekly": {...}}}
# 只记 daily / weekly 两类，生涯奖励由 L1 内部记录防重。
#
# 周期判定只看记录里的 time，不额外存周期字段（账本形状保持上面那样）：
# daily 用 _bj_day_start 比自然日，weekly 用 _quest_period_ends 比自然周。
QUEST_CLAIM_LEDGER_FILE = os.path.join(BASE, "data", "quest_claim_ledger.json")
# 原子写的临时落点（与正式文件同目录的固定文件名，不参与路径拼接）。
QUEST_CLAIM_LEDGER_TMP = os.path.join(BASE, "data", "quest_claim_ledger.tmp")
_QUEST_KINDS = ("daily", "weekly")


def _quest_ledger_load():
    """领奖账本 → {"claimed": {"daily": {...}, "weekly": {...}}}（坏文件当空）。"""
    try:
        with open(QUEST_CLAIM_LEDGER_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    claimed = data.get("claimed")
    if not isinstance(claimed, dict):
        claimed = data["claimed"] = {}
    for kind in _QUEST_KINDS:
        if not isinstance(claimed.get(kind), dict):
            claimed[kind] = {}
    return data


def _quest_ledger_save(data):
    """原子写账本（临时文件 + os.replace；两个路径都是代码里的固定字面量）。"""
    with open(QUEST_CLAIM_LEDGER_TMP, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, sort_keys=True)
    os.replace(QUEST_CLAIM_LEDGER_TMP, QUEST_CLAIM_LEDGER_FILE)


def _quest_claim_fresh(kind, rec, now):
    """账本记录是否属于**当前**周期（跨日/跨周即作废，不清理也按未领算）。"""
    if not isinstance(rec, dict):
        return False
    try:
        t = int(rec.get("time") or 0)
    except (TypeError, ValueError):
        return False
    if t <= 0:
        return False
    if kind == "daily":
        return _bj_day_start(t) == _bj_day_start(now)
    return _quest_period_ends(t)[1] == _quest_period_ends(now)[1]


def _quest_claimed_ids(kind, now=None):
    """当前周期内已领的任务 identity 集合（daily / weekly 各一本账）。"""
    now = state.now() if now is None else now
    bucket = _quest_ledger_load()["claimed"].get(kind)
    out = set()
    if not isinstance(bucket, dict):
        return out
    for key, rec in bucket.items():
        if not str(key).isdigit():
            continue
        if _quest_claim_fresh(kind, rec, now):
            out.add(int(key))
    return out


# ------------------------------------------------------------ 每周活跃度账本
#
# 2026-12-15 每周任务修复（B2.1/B2.2）：5000 表 item 10605 code=weekly_accumulation
# （5079 奖励 8308 每日 = 10605-5,10606-5；8309 每周 = 10605-40,10606-45；
# 8318 weekly_complete = 10605-40,10606-60）。官方样本 Index/home.weekly 的
# weekly_accumulation="320"（=8×40）且 l1.item_with_user_info 的 10605.number="320"。
# 所以 10605 是**按周重置**的周活跃度累计道具，字段值 = 本周已领取任务累计的 10605。
# 账本落在 quest_progress.weekly_accum（int，与 week 同周期）；跨周由
# _quest_ensure_period 归 0 并清 10605。首次部署（week 已是本周但键缺失）读侧
# 按 data/quest_claim_ledger.json 当前新鲜条目回推基线：
#   40 × 本周已领 weekly 任务数 + 5 × 今日已领 daily 任务数。
WEEKLY_ACCUM_ITEM = 10605
DAILY_ACCUM_POINTS = 5
WEEKLY_ACCUM_POINTS = 40


def _weekly_accum_baseline(now=None):
    """首次迁移的账本基线：40×本周已领weekly + 5×今日已领daily。"""
    now = state.now() if now is None else now
    return (WEEKLY_ACCUM_POINTS * len(_quest_claimed_ids("weekly", now))
            + DAILY_ACCUM_POINTS * len(_quest_claimed_ids("daily", now)))


def _weekly_accum_value(d, now=None):
    """本周活跃度累计值（int）。

    仅当 quest_progress.week == 当前周结束 epoch 时有效：
      · 键存在 → 返回其 int 值（坏值/负值回 0）；
      · 键不存在（首次部署）→ 返回 _weekly_accum_baseline(now)；
      · 跨周/账本缺失/结构不对 → 0。
    """
    now = state.now() if now is None else now
    rec = d.get(QUEST_PROGRESS_KEY)
    if not isinstance(rec, dict):
        return 0
    _, week_end = _quest_period_ends(now)
    try:
        if int(rec.get("week") or 0) != int(week_end):
            return 0
    except (TypeError, ValueError):
        return 0
    if "weekly_accum" not in rec:
        return _weekly_accum_baseline(now)
    try:
        val = int(rec.get("weekly_accum"))
    except (TypeError, ValueError):
        return 0
    return max(0, val)


def _weekly_accum_item_num(d):
    """L1 里 item 10605（weekly_accumulation）的当前 number（缺行/坏值 0）。"""
    items = d.get("item_with_user_info")
    rows = (list(items.values()) if isinstance(items, dict)
            else (items if isinstance(items, list) else []))
    for it in rows:
        if (isinstance(it, dict)
                and str(it.get("item_id")) == str(WEEKLY_ACCUM_ITEM)):
            try:
                return int(it.get("number") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _weekly_accum_sync_item(d, value):
    """把 L1 的 item 10605 计数同步为账本值（官方：10605 == weekly_accumulation）。"""
    new = max(0, int(value))
    cur = _weekly_accum_item_num(d)
    diff = new - cur
    if diff:
        state.add_item(d, WEEKLY_ACCUM_ITEM, diff)
    return new


def _weekly_accum_apply_claim(d, now, gained):
    """本次领奖后的活跃度累计：base = 当前账本值（首次按磁盘账本基线），
    new = max(0, base + gained)，写回 weekly_accum 并同步 item 10605。
    调用方必须保证它发生在 _quest_ledger_save 之前（否则首次迁移的基线会把
    本次新领条目也算进去，重复累加）。
    """
    rec, _day_ok, _week_ok = _quest_ensure_period(d, now)
    base = _weekly_accum_value(d, now)
    new = max(0, int(base) + int(gained or 0))
    rec["weekly_accum"] = new
    _weekly_accum_sync_item(d, new)
    return new


def _quest_ledger_prune(ledger, now):
    """丢掉跨周期的旧记录（daily 过日 / weekly 过周），账本只留当前周期。

    返回是否删过东西：删过但本次没领到奖时也要落盘，否则账本文件里会
    长期堆着过期条目（读侧有 _quest_claim_fresh 兜底，不影响正确性）。
    """
    changed = False
    for kind in _QUEST_KINDS:
        bucket = ledger["claimed"].get(kind)
        if not isinstance(bucket, dict):
            continue
        stale = [k for k, rec in bucket.items()
                 if not _quest_claim_fresh(kind, rec, now)]
        for key in stale:
            bucket.pop(key, None)
            changed = True
    return changed


# 5188/5189 行内奖励列（_STC_ZIP_COLUMNS 的列名）。这两张表里这 7 列当前
# 全是 0——奖励实际挂在 prize_id 指向的 5079 行（8308 每日 / 8309 每周 /
# 8318 weekly_complete），所以组包必须两路都取，否则发出去的是空包。
_QUEST_REWARD_INT_KEYS = ("user_exp", "mp", "ammo", "mre", "part", "core",
                          "gem")


def _quest_row_package(row):
    """5188/5189 任务行 → Package（行自带奖励列 + prize_id 展开）。

    键集与官方 ex_prize 样本同形（_package），可直接交给 _grant_package
    写进 L1，也可以原样塞进响应 Quest（家具/装备会被回写成客户端要的
    对象数组形态）。exchange_prize_id 是「兑换」奖池，不是领奖奖励，不并入。
    """
    p = _package()
    for k in _QUEST_REWARD_INT_KEYS:
        try:
            p[k] = int(row.get(k) or 0)
        except (TypeError, ValueError):
            p[k] = 0
    gid = _career_int(row.get("gun_id"))
    if gid > 0:
        p["gun_id"] = [gid]
    items = str(row.get("item_ids") or "").strip()
    if items and items != "0":
        p["item_ids"] = items
    prize_id = _career_int(row.get("prize_id"))
    if prize_id > 0:
        _merge_package(p, _prize_package(prize_id))
    return p


def _quest_claim_ids(req, *keys):
    """请求里的待领任务 id 列表（宽解析）。

    客户端本版本两个 Request 方法的请求体严格是单键
    {"daily_quest_id": int} / {"weekly_quest_id": int}（见
    index_accomplish_daily_quest 的取证注释）；keys 是调用方按类别给的
    别名清单（daily 不认 weekly 的键，反之亦然）。同时吃 quest_ids 这种
    通用别名、逗号串，以及 req 本身是裸数组/裸串的变体。去重保序。
    """
    sources = []
    if isinstance(req, dict):
        for key in keys:
            if req.get(key) is not None:
                sources.append(req.get(key))
    elif isinstance(req, (list, tuple, str)):
        sources.append(req)
    ids = []
    for raw in sources:
        if isinstance(raw, (list, tuple)):
            for item in raw:
                if isinstance(item, dict):
                    item = (item.get("id") or item.get("quest_id")
                            or item.get("identity"))
                qid = _career_int(item)
                if qid > 0 and qid not in ids:
                    ids.append(qid)
        elif isinstance(raw, str):
            for part in raw.split(","):
                qid = _career_int(part.strip())
                if qid > 0 and qid not in ids:
                    ids.append(qid)
        else:
            qid = _career_int(raw)
            if qid > 0 and qid not in ids:
                ids.append(qid)
    return ids


# ------------------------------------------------------------ 每日任务抽签
# 5188 Cmd.StcDaily 共 21 行，mission_type 分 1..6 组。官方
# game_config_info.daily_extract = "1:2,2:1,3:1,4:1,5:1,6:2"（每组抽
# 2/1/1/1/1/2 = 8 条），daily_progress = "6:8317"（完成 6 条领每日奖）。
# 以前把 5188 全 21 个 identity 一次性塞进 daily_quest_list，客户端就显示
# 21 条；这里按「玩家 + 北京自然日」确定性抽 8 条，并把每个位置的「已刷新
# 次数」落盘，让 Index/Quest 与 Index/refreshDailyQuest 共用同一份列表。
# 刷新计数语义见协议分析：get_CanRefresh 判 RefreshCount < task_refresh
# （config=1），初始 0 → 刷新后 1，即计数是「已刷新次数」，不是剩余次数。
DAILY_QUEST_STATE_FILE = os.path.join(BASE, "data", "daily_quest_state.json")
_DAILY_LOCK = threading.RLock()


def _daily_pool_rows():
    """5188 全池 → [{"id": int, "mission_type": int}]（只留 id>0，按 id 升序）。"""
    rows = []
    for row in _stc_zip_rows(5188):
        if not isinstance(row, dict):
            continue
        qid = _career_int(row.get("identity"))
        if qid > 0:
            rows.append({
                "id": qid,
                "mission_type": _career_int(row.get("mission_type")),
            })
    rows.sort(key=lambda r: r["id"])
    return rows


def _daily_quotas():
    """daily_extract → {mission_type: 每组抽取数}（按该组池内行数 clamp）。

    解析失败或总和 <= 0 时回官方默认 {1:2,2:1,3:1,4:1,5:1,6:2}。只保留
    池里真实存在的组；组内 quota 不超过该组行数。
    """
    quotas = {}
    try:
        raw = _game_config_str("daily_extract", "1:2,2:1,3:1,4:1,5:1,6:2")
        for chunk in str(raw).split(","):
            group, sep, quota = chunk.strip().partition(":")
            if not sep:
                raise ValueError(chunk)
            quotas[int(group)] = int(quota)
    except (TypeError, ValueError):
        quotas = {}
    if sum(quotas.values()) <= 0:
        quotas = {1: 2, 2: 1, 3: 1, 4: 1, 5: 1, 6: 2}
    sizes = {}
    for row in _daily_pool_rows():
        mtype = row["mission_type"]
        sizes[mtype] = sizes.get(mtype, 0) + 1
    out = {}
    for group, quota in quotas.items():
        size = sizes.get(group, 0)
        if size > 0:
            out[group] = max(0, min(int(quota), size))
    return out


def _daily_roll(uid, day_start):
    """按「玩家 + 游戏日」确定性抽 8 条每日任务（同一 uid 同日结果稳定）。

    rng 种子 = (day_start // 86400) * 1000003 + (uid 为数字时取 int(uid)，
    否则 0)；每组 shuffle 后取 quota 条，不足 8 条时从剩余池补足（池不足
    8 条就全取）；最终按 id 升序。
    """
    rows = _daily_pool_rows()
    quotas = _daily_quotas()
    seed = (int(day_start) // 86400) * 1000003
    seed += int(uid) if str(uid).isdigit() else 0
    rng = random.Random(seed)
    groups = {}
    for row in rows:
        groups.setdefault(row["mission_type"], []).append(row["id"])
    chosen = []
    for group in sorted(groups):
        ids = list(groups[group])
        rng.shuffle(ids)
        chosen.extend(ids[:quotas.get(group, 0)])
    if len(chosen) < 8:
        used = set(chosen)
        rest = [row["id"] for row in rows if row["id"] not in used]
        rng.shuffle(rest)
        chosen.extend(rest[:8 - len(chosen)])
    chosen = sorted(set(chosen))
    return {"day": int(day_start), "list": chosen,
            "counts": [0] * len(chosen), "refreshed": []}


def _daily_state_load():
    """data/daily_quest_state.json → {str(uid): rec}（坏 JSON 当空）。"""
    try:
        with open(DAILY_QUEST_STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _daily_state_save(data):
    """原子写每日状态（临时文件 + os.replace）；写失败不抛。"""
    if not isinstance(data, dict):
        return False
    tmp = DAILY_QUEST_STATE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, DAILY_QUEST_STATE_FILE)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _daily_state_get(uid):
    """该玩家当天的每日任务记录（跨日重抽；首次/跨日落盘，写失败也回内存结果）。

    复用条件 = rec["day"] 等于当前北京日切点、list 恰好是当天应抽的条数、
    无重复且 id 全在 5188 池内；任一条不满足就按 _daily_roll 重抽并用新
    记录覆盖保存。这样既保留刷新替换后的 id，又能自动修掉旧格式（一次塞
    21 条）或坏文件里 0/负 id 的记录，避免客户端按 id 查静态表越界。
    counts 不足时补 0、超长时截断，保证它与 list 等长（客户端按下标取，
    越界会抛 IndexOutOfRangeException）。
    """
    day = int(_bj_day_start(state.now()))
    key = str(uid)
    with _DAILY_LOCK:
        data = _daily_state_load()
        rec = data.get(key)
        pool = {row["id"] for row in _daily_pool_rows()}
        target = len(_daily_roll(uid, day)["list"])
        if isinstance(rec, dict) and _career_int(rec.get("day")) == day:
            raw_ids = rec.get("list")
            ids = ([_career_int(x) for x in raw_ids]
                   if isinstance(raw_ids, list) else [])
            if (len(ids) == target and len(set(ids)) == len(ids)
                    and set(ids) <= pool):
                raw_counts = rec.get("counts")
                counts = ([_career_int(x) for x in raw_counts]
                          if isinstance(raw_counts, list) else [])
                counts = (counts + [0] * len(ids))[:len(ids)]
                raw_refreshed = rec.get("refreshed")
                refreshed = [x for x in (raw_refreshed
                                         if isinstance(raw_refreshed, list) else [])
                             if isinstance(x, dict)]
                return {"day": day, "list": ids, "counts": counts,
                        "refreshed": refreshed}
        rec = _daily_roll(uid, day)
        data[key] = rec
        _daily_state_save(data)
        return rec


def _daily_apply_refresh(rec, quest_id, new_quest_id, no_fresh=False):
    """把 rec 里的 quest_id 原位换成一条未用任务 → (新 rec, 是否变更)。

    纯函数：只读 5188 静态池，不读写状态文件，也不修改入参 rec。
    候选顺序：请求里的 new_quest_id（在池且未用）→ 同 mission_type 的未用
    id（按 id 升序）→ 任意未用 id → 都没有则不变更。被刷新位置计数 +1
    （协议结论：refresh_count 是「已刷新次数」，客户端不本地 +1）。
    """
    ids = [_career_int(x) for x in (rec.get("list") or [])]
    counts = [_career_int(x) for x in (rec.get("counts") or [])]
    counts = (counts + [0] * len(ids))[:len(ids)]
    qid = _career_int(quest_id)
    if qid not in ids:
        return rec, False
    idx = ids.index(qid)
    pool = _daily_pool_rows()
    used = set(ids)
    by_id = {row["id"]: row for row in pool}
    cand = 0
    nid = _career_int(new_quest_id)
    if nid in by_id and nid not in used:
        cand = nid
    if not cand:
        mtype = by_id.get(qid, {}).get("mission_type")
        same = [row["id"] for row in pool
                if row["mission_type"] == mtype and row["id"] not in used]
        if same:
            cand = same[0]
    if not cand:
        rest = [row["id"] for row in pool if row["id"] not in used]
        if not rest:
            return rec, False
        cand = rest[0]
    out = dict(rec)
    out["day"] = _career_int(rec.get("day"))
    out["list"] = ids[:idx] + [cand] + ids[idx + 1:]
    out["counts"] = list(counts)
    out["counts"][idx] += 1
    refreshed = [dict(x) for x in (rec.get("refreshed") or [])
                 if isinstance(x, dict)]
    refreshed.append({"from": qid, "to": cand, "noFresh": bool(no_fresh)})
    out["refreshed"] = refreshed
    return out, True


def _daily_block(d, rec, end_time):
    """Index/Quest 的 daily：DailyQuestOverallInfo 结构（当天抽中的 8 条）。

    DailyQuestOverallInfo::.ctor（VA 0x2ebef88）无条件 get_String 读
    refresh_count / daily_quest_pool / daily_quest_list /
    accomplish_quest_list，再 get_Int 读 end_time。get_DailyArr（0x2ebff9c）
    对 `daily_quest_list` 做 Split(',') + Int32::Parse，**空串必抛
    FormatException**，所以列表为空时兜底 "0"。
    - refresh_count：CSV 字符串，元素数必须等于 daily_quest_list（客户端
      InitRefreshList 按 Split(',') + Int32.Parse 建索引数组）。注意它与
      **刷新响应**里的 refresh_count（JSON int 数组）形状不同，见
      index_refresh_daily_quest。
    - daily_quest_pool：5188 全池（21 个 identity）。
    - accomplish_quest_list 是**已领取**的 identity 逗号串（本周期账本
      data/quest_claim_ledger.json，见 _quest_claimed_ids），不是「已达标」：
      客户端 get_IsReceived → CheckQuestAccomplish 就是拿 id 去这个集合
      HashSet.Contains（Daily 0x2ebee58 / Weekly 0x34bd530），填达标 id 会让
      任务直接显示成「已领取」而拿不到奖。
    - progress 的键必须用表里的 **type**（win_normal 等）∪ 官方 41 键，不是
      identity：实机 r21 用 identity 作键 → WeekQuestInfo.get_IsAccomplished
      KeyNotFoundException（logcat:4475）。
    """
    pool = [row["id"] for row in _daily_pool_rows()]
    ids = [_career_int(x) for x in (rec.get("list") or [])]
    counts = [_career_int(x) for x in (rec.get("counts") or [])]
    counts = (counts + [0] * len(ids))[:len(ids)]
    keys = _quest_type_keys(5188)
    for key in _WEEKLY_PROGRESS_KEYS:
        if key not in keys:
            keys.append(key)
    daily_prog, _ = _quest_progress_view(d)
    # daily_complete 是派生值（官方口径：已达标任务条数，见
    # _quest_complete_count），不落账本；只统计当天抽中的这 8 条。
    done_n = _quest_complete_count(5188, daily_prog, only_ids=ids)
    claimed = _quest_claimed_ids("daily")
    return {"refresh_count": ",".join(str(c) for c in counts) or "0",
            "daily_quest_pool": ",".join(str(i) for i in pool) or "0",
            "daily_quest_list": ",".join(str(i) for i in ids) or "0",
            # 只认当天抽中的这 8 条：池里其余任务没在列表上，标成已领会让
            # 客户端去显示一条它没拿到的任务。
            "accomplish_quest_list": _quest_accomplish_csv(
                [qid for qid in ids if qid in claimed]),
            "end_time": int(end_time),
            "progress": _quest_progress_out(keys, daily_prog,
                                            "daily_complete", done_n)}


def _weekly_row(d, uid, end_time):
    """Index/home 的 weekly：WeeklyQuestOverallInfo 数据库行（官方样本同形）。

    home 的 weekly 与 Index/Quest 的 weekly 不是同一个结构：home 走
    WeeklyQuestOverallInfo::Update（0x34bdf4c），连续 get_String 读
    id / user_id / refresh_count / weekly_quest_list / accomplish_quest_list /
    locked_quest_list / end_time / weekly_accumulation，再 Contains("progress")
    读进度字典。官方实抓样本（samples.json:248196）的端字段全是字符串
    （end_time 也是 "1790524800"）。`weekly:{}` 会让 Badge.UpdateBadge 链
    拿不到行 → 空引用（crashlog 7342 同源）。

    `progress` 的键按官方样本用 type（41 键全集，见 _WEEKLY_PROGRESS_KEYS），
    值取 l1 的 quest_progress 账本（_quest_progress_view，跨周即视为 0），
    weekly_complete 由当前进度现算。以前用 identity 1..11 作键 → 实机
    KeyNotFoundException（r21 logcat:4475：WeekQuestInfo.get_IsAccomplished）。
    """
    ids = _quest_id_list(5189)
    csv = ",".join(str(i) for i in ids)
    _, weekly_prog = _quest_progress_view(d)
    claimed = _quest_claimed_ids("weekly")
    return {
        "id": "0",
        "user_id": str(state.ui(d).get("user_id") or uid or ""),
        "refresh_count": "0",
        "weekly_quest_list": csv,
        # 已领取的 identity（data/quest_claim_ledger.json 的 weekly 桶）。
        # 客户端 get_IsReceived → CheckQuestAccomplish 拿 id 在这个集合里
        # HashSet.Contains（WeekQuestInfo 0x34bd490 → 0x34bd530），所以这里
        # 只能放**已领**的 id；空集合兜底 "0"（客户端 Split(',') 后
        # Int32.Parse，空串抛 FormatException，见 _quest_accomplish_csv）。
        "accomplish_quest_list": _quest_accomplish_csv(
            [qid for qid in ids if qid in claimed]),
        "locked_quest_list": str(ids[-1]) if ids else "0",
        "end_time": str(int(end_time)),
        "weekly_accumulation": str(_weekly_accum_value(d)),
        "progress": _quest_progress_out(
            _WEEKLY_PROGRESS_KEYS, weekly_prog, "weekly_complete",
            _quest_complete_count(5189, weekly_prog,
                                  skip_type="weekly_complete")),
    }


def _weekly_block(d, uid, end_time):
    """Index/Quest 的 weekly：WeeklyQuestOverallInfo 形状（固定 11 键）。

    客户端 DailyWeekQuestCtrl.InitData（VA 0x2ec2c7c）读的是
    weekly_quest_list / weekly_quest_pool / locked_quest_list /
    weekly_accumulation。以前 index 的 weekly 复用 _quest_block，只发
    daily_quest_list / daily_quest_pool（daily 形状）→ 列表取不到 → InitData
    空引用（logcat 0x2ec2c7c）。所以这里必须是 weekly 形状，不能带 daily_*。

    除 progress / weekly_progress 外全部是字符串（客户端 get_String；
    end_time 也按官方样本用字符串）。两个列表都填 5189 的真实 identity，
    locked_quest_list 取最后一个 id；accomplish_quest_list 填本周期**已领取**
    的 identity（账本 data/quest_claim_ledger.json 的 weekly 桶，客户端
    get_IsReceived 拿它判「已领取」）。progress 是官方 41 键全集，
    weekly_progress 是同一份字典的兼容别名。`refresh_count` 必须与
    weekly_quest_list 等长（客户端按下标取，见 _refresh_count_csv）。
    """
    ids = _quest_id_list(5189)
    csv = ",".join(str(i) for i in ids)
    _, weekly_prog = _quest_progress_view(d)
    claimed = _quest_claimed_ids("weekly")
    progress = _quest_progress_out(
        _WEEKLY_PROGRESS_KEYS, weekly_prog, "weekly_complete",
        _quest_complete_count(5189, weekly_prog, skip_type="weekly_complete"))
    return {
        "id": "0",
        "user_id": str(state.ui(d).get("user_id") or uid or ""),
        "refresh_count": _refresh_count_csv(ids),
        "weekly_quest_pool": csv,
        "weekly_quest_list": csv,
        # 与 _weekly_row 同口径：本周期已领的 identity 逗号串，空集合兜底
        # "0"（客户端 Split(',') 后 Int32.Parse，空串抛 FormatException）。
        "accomplish_quest_list": _quest_accomplish_csv(
            [qid for qid in ids if qid in claimed]),
        "locked_quest_list": str(ids[-1]) if ids else "0",
        "end_time": str(int(end_time)),
        "weekly_accumulation": str(_weekly_accum_value(d)),
        "progress": progress,
        "weekly_progress": progress,
    }


@handler("Index/Quest")
def index_quest(uid, req):
    """任务面板（RequestGetQuests → DailyQuestOverallInfo / WeeklyQuestOverallInfo）。

    反汇编实证（方法体在磁盘上加密 → 从 /proc/<pid>/mem 按页 dump 再反汇编：
    SuccessJsonHandleData VA 0x2e8fd94、DailyQuestOverallInfo::.ctor VA 0x2ebef88）：
      - 必填键 = daily / weekly / career / accomplish_quest_ids（均无 Contains
        保护）。以前落未注册兜底 → `json["daily"]` 取到 null → ctor 里对 null
        取键 → InvalidOperationException "Instance of JsonData is not a
        dictionary"（2026-10-09 实机 logcat）。
      - daily/weekly = DailyQuestOverallInfo；四个列表字段按 get_String 读，
        `daily_quest_list` 由 get_DailyArr 做 Split+Int32.Parse，空串会抛
        FormatException。
      - career = type → 共享计数或 qid-count 列表（均为字符串）。
      - career_quest_grade = **数组** [{grade_id:int,
        accomplish_quest_ids:"逗号串"}]（0x2e90e8c Contains → 0x2e90ec8
        get_Count → 0x2e90f0c get_Item(int)）。
    """
    d, counts, _ = _career_snapshot()
    day_end, week_end = _quest_period_ends(state.now())
    return {"daily": _daily_block(d, _daily_state_get(uid), day_end),
            "weekly": _weekly_block(d, uid, week_end),
            "career": _career_counts(counts),
            "career_quest_grade": _career_grade_list(d),
            "accomplish_quest_ids": _career_accomplish_csv(d),
            "user_id": str(state.ui(d).get("user_id") or uid or "")}


@handler("Index/refreshDailyQuest")
def index_refresh_daily_quest(uid, req):
    """每日任务刷新（RequestRefreshDailyQuests → DailyQuestOverallInfo）。

    客户端 DailyRefersh（VA 0x37e04d4）先查 get_CanRefresh
    （RefreshCount < task_refresh=1），通过后才发请求，请求体只有
    {"daily_quest_id": <当前 DailyQuestInfo.id>}。响应由
    SuccessJsonHandleData（VA 0x281d280）按顶层键处理：
      - refresh_error：存在性判断，命中就弹提示并隐藏刷新按钮（同一位置
        的已用次数达到 task_refresh 时由本实现返回）；
      - refresh_count：**JSON int 数组**，交给 UpdateRefresh
        （get_Count/get_Item(int)/get_Int/new int[Count]）；必须与
        daily_quest_list 等长同序，否则 get_RefreshCount 越界抛异常；
      - daily_quest_list：刷新后的 id 数组（客户端取「第一个不在旧表里的
        id」作为新任务 id，没有则保持 0）；
      - weekly_progress / weekly：可选，客户端 Contains 保护。
    刷新按协议是「已用次数」语义：被刷新位置 +1，新任务位置保持 0；
    请求里的 new_quest_id 本客户端不发送，但若服务端/其它客户端给了就优先用。
    同一位置的上限是 game_config task_refresh（默认 1）：已用次数达到上限时
    不替换、不 +1，原样返回当前 block 并置 refresh_error（协议 note 4：
    客户端据此提示并隐藏刷新按钮）。双击/重放/其它客户端因此是幂等的。
    """
    qid = _career_int(req.get("quest_id"))
    if qid <= 0:
        # 客户端真实请求键是 daily_quest_id（DailyRefersh 0x0281d17c）。
        qid = _career_int(req.get("daily_quest_id"))
    nid = _career_int(req.get("new_quest_id"))
    no_fresh = bool(req.get("noFresh"))
    day_end = _quest_period_ends(state.now())[0]
    with _DAILY_LOCK:
        rec = _daily_state_get(uid)
        ids = [_career_int(x) for x in (rec.get("list") or [])]
        counts = [_career_int(x) for x in (rec.get("counts") or [])]
        counts = (counts + [0] * len(ids))[:len(ids)]
        limit = max(1, _career_int(_game_config_str("task_refresh", "1"), 1))
        idx = ids.index(qid) if qid in ids else -1
        over_limit = idx >= 0 and counts[idx] >= limit
        if over_limit:
            changed = False
        else:
            rec, changed = _daily_apply_refresh(rec, qid, nid, no_fresh)
        if changed:
            data = _daily_state_load()
            data[str(uid)] = rec
            _daily_state_save(data)
        block = _daily_block(state.load(), rec, day_end)
        counts = [_career_int(x) for x in (rec.get("counts") or [])]
    resp = index_quest(uid, {})
    resp["daily"] = block
    for key, value in block.items():
        resp[key] = value
    # 刷新响应的顶层 refresh_count / daily_quest_list 都是 **JSON int 数组**
    # （SuccessJsonHandleData 0x281d280：get_Count / get_Item(int) / get_Int，
    # UpdateRefresh 再 new int[Count]），与 Index/Home 的 daily 行里
    # Split(',') 的 CSV 字符串不是同一种形状，不能混用（协议分析注释 1/5）。
    resp["refresh_count"] = (counts + [0] * len(ids))[:len(ids)]
    resp["daily_quest_list"] = [_career_int(x)
                                for x in (rec.get("list") or [])]
    if over_limit:
        resp["refresh_error"] = 1
    return resp


@handler("Index/refreshWeeklyQuest")
def index_refresh_weekly_quest(uid, req):
    """每周任务刷新：客户端本版本不发，仅回当前 weekly 块（不改任何状态）。"""
    d = state.load()
    block = _weekly_block(d, uid, _quest_period_ends(state.now())[1])
    out = {"weekly": block}
    out.update(block)
    return out


@handler("Index/listTodo")
def index_list_todo(uid, req):
    """游戏指引/待办（RequestGameTourGuidInfo::SuccessJsonHandleData
    VA 0x2e878fc）。

    契约（REPORT listTodoKeys）：顶层键全部有 Contains 保护，不是严格必填；
    但 TourGuidInfo.CheckCareerQuestCanShow() 会直接消费 career_quest_grade。
    以前未注册 → 客户端拿到 {"gfserver_unhandled":...} → 对应 JsonData 缺失
    → NRE（crashlog 10838-10860：GameTourGuidCtrl.InitDailyData）。
    这里回最小合法骨架：career_quest_grade 与 Index/Quest 同形（数组），
    其余容器给空数组 / 带 int 子键的空对象（Count<1 时客户端整段跳过）。
    """
    d, _, _ = _career_snapshot()
    return {
        "accomplish_quest_ids": _career_accomplish_csv(d),
        "event_prize_level": [],
        "theater": {"ap": 0},
        "bingo": {"task_num": 0},
        "carnival": {"task_num": 0},
        "chess": {"ticket_daily_num": 0, "ticket_daily_refresh_time": 0},
        "career_quest_grade": _career_grade_list(d),
        "gasha": [],
        "sangvis_gasha": [],
    }


@handler("Index/QuickGetQuestsResourceInMails")
def quick_get_quests_resource_in_mails(uid, req):
    """只接受 506 生涯整档领取，不允许用旧列表字段或缺省档号扩大范围。"""
    grade = req.get("param")
    if (str(req.get("type")) != "21" or not re.fullmatch(r"[1-9][0-9]{0,8}", str(grade))
            or int(grade) not in {g["id"] for g in _career_grade_rows()}
            or any(k in req for k in ("career_ids", "career_quest_ids", "quest_ids", "grade_id"))):
        return {"career_mail_ids": []}
    with state._lock:
        d = state.load()
        mails = list(mails_content(for_update=True))
        result = _career_claim(d, mails, grade=int(grade))
        if result["career_mail_ids"]:
            state.save(d, "Index/QuickGetQuestsResourceInMails grade=%s" % grade)
            _career_save_mails(d, mails, paid_only=True)
        return result


# ---------------------------------------------------------------- 图鉴/任务/活动

@handler("Manual/ReadList")
def manual_read_list(uid, req):
    """人形手册已读列表（C# handler 读 tutorial_guide_id）。"""
    return {"tutorial_guide_id": []}


@handler("Index/achievement")
def achievement(uid, req):
    """成就进度（官方协议=一条182键进度记录，不是空列表）。

    2026-12-20 实机取证：官方 Android 处理器是
    RequestUpdateAchievement.SuccessJsonHandleData；官方 PC 内存中的真实
    响应含 id/user_id、156种条件计数、accomplish_achievement_ids。
    这里返回持久化的真实进度；回主界面时已强制同步并生成待领取奖励邮件。
    """
    import achievement_system as _ach
    return _ach.sync(uid, "Index/achievement")


@handler("Index/getEventInfo")
def get_event_info(uid, req):
    """活动积分档位（银染显影等常驻活动页）。

    【2026-10-24 重写根因】旧实现回 dict{event_info/event_list/list}（848 行
    event_info 原样铺开），客户端 RequestActivityEventPrize::
    SuccessJsonHandleData（VA 0x336faa0）对**响应根**做数组迭代，逐项
    new OPSEventPrizeData(json)（ctor 0x358e53c，运行时 dump 复核）：
      · get_Item(json, 'event_id')  → ToInt → 字段+0x10（slot 0x7a43568
        运行时解析 = 'event_id'）
      · get_Item(json, 'num')       → ToInt → 字段+0x20（slot 0x7a06e28
        运行时解析 = 'num'）
      · get_Item(json, 'has_get_prize') → ToString → Split(',') → int.Parse
        逐项 List.Add（字段+0x28；slot 0x7a2f7f0 = 'has_get_prize'，
        0x2c=',' 拆分在 0x358e6f0-0x358e790 实证）
    根不是数组 → LitJson EnsureDictionary 抛
    「Instance of JsonData is not a dictionary」→ 活动面板卡死
    （crashlog 15 次实锤）。本实现回**纯数组**，行键严格三件套。

    数据源 stc("5123")（Cmd.StcEvent_prize_level，从 gfport tables2/5123.json
    落盘）：常驻行（permanent_type=1 且 id>=10001）+ 当期未过期行；
    event_id 全部取自客户端 5123 表（客户端按 id 查本地表，表外 id 会导致
    取行 NRE）。num = **当前累计分**（客户端 OPSEventPrizeData.Num 当
    「当前积分」显示并作为领取门禁；旧实现回档位数，10016 显示成 8）；
    has_get_prize = 已领 prizeId 逗号串（存 L1 键 event_prize_got，见
    get_event_prize）。累计分口径与领奖校验共用 _event_cum_score。
    """
    d = l1()
    got = d.get("event_prize_got") or {}
    rows = []
    for r in _event_active_rows():
        try:
            rid = int(r.get("id"))
        except (TypeError, ValueError):
            continue
        tiers = _event_tiers(r.get("condition"))
        claimed = [p for _s, p in tiers
                   if p in _int_list(got.get(str(rid)))]
        rows.append({
            "event_id": rid,
            "num": _event_cum_score(d, rid),
            "has_get_prize": ",".join(str(p) for p in claimed),
        })
    return rows


def _int_list(value):
    """任意口径（list/逗号串）→ [int,…]（保序去重交给调用方）。"""
    out = []
    if isinstance(value, (list, tuple)):
        for v in value:
            try:
                out.append(int(v))
            except (TypeError, ValueError):
                pass
    else:
        out = _int_csv(value)
    return out


def _ev_5123_rows():
    """5123（Cmd.StcEvent_prize_level）行 → [列名→值 dict,…]；无表回 []。

    stc("5123") 与 gfport tables2/5123.json 同容器格式（columns/rows），
    只读不改；列名索引避免按列序硬编码。"""
    try:
        t = stc("5123")
    except (OSError, ValueError):
        return []
    if isinstance(t, dict):
        cols = t.get("columns") or []
        raw = t.get("rows") or []
    else:                       # 兼容投影成行 dict 列表的口径
        cols = None
        raw = t
    out = []
    for r in raw:
        if cols is not None:
            out.append({c: r[i] for i, c in enumerate(cols) if i < len(r)})
        elif isinstance(r, dict):
            out.append(dict(r))
    return out


def _event_tiers(condition):
    """'20000:40593;32000:40594;…' → [(累计分阈值, prizeId),…]（保持表序）。"""
    tiers = []
    for part in str(condition or "").split(";"):
        part = part.strip()
        if not part or ":" not in part:
            continue
        score, prize = part.split(":", 1)
        s, p = score.strip(), prize.strip()
        if s.isdigit() and p.isdigit():
            tiers.append((int(s), int(p)))
    return tiers


def _event_row_by_id(event_id):
    for r in _ev_5123_rows():
        try:
            if int(r.get("id")) == int(event_id):
                return r
        except (TypeError, ValueError):
            continue
    return None


def _cn_epoch(text):
    """'2026-02-02 00:00:00'（北京时间）→ epoch 秒；坏格式回 None。"""
    try:
        st = time.strptime(str(text or "").strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return calendar.timegm(st) - 8 * 3600


def _event_active_rows(now=None):
    """5123 里当前应下发的活动行：常驻行（permanent_type=1 且 id>=10001，
    即 10001..10016）+ 当期未过期行（start<=now<end，北京时间口径），
    并遵循 event_control 手动开关覆盖。"""
    ts = state.now() if now is None else int(now)
    try:
        import event_control
    except Exception:
        event_control = None
    out = []
    for r in _ev_5123_rows():
        try:
            rid = int(r.get("id"))
        except (TypeError, ValueError):
            continue
        ov = event_control.prize_override(rid) if event_control else None
        if ov == "off":
            continue
        if ov == "on":
            out.append(r)
            continue
        if str(r.get("permanent_type") or "0") == "1" and rid >= 10001:
            out.append(r)
            continue
        st, et = _cn_epoch(r.get("start_time")), _cn_epoch(r.get("end_time"))
        if st is not None and et is not None and st <= ts < et:
            out.append(r)
    return out


# 积分关卡未接入前的兜底累计分：足够高 = 全档可领（活动奖励不因缺积分源锁死）。
# 积分关卡片区（2026-10-24）已接入真实口径（见 _event_cum_score）：玩家打过
# 该活动任一积分关（mission_with_user_info.type5_score 有正分）后按真实累计
# 分校验档位；从未玩过时仍回本兜底，保持活动面板不锁死（不回退既有验收）。
_EVENT_SCORE_OPEN = 1 << 30


def _event_mission_ids(event_id):
    """活动 → 绑定积分关 mission 列表（5123.value 逗号分隔 mission id）。"""
    row = _event_row_by_id(event_id)
    if not row:
        return []
    return _int_list(row.get("value"))


def _event_cum_score(d, event_id):
    """活动累计分（积分关卡片区口径，2026-10-24 接入）。

    优先级：
      1. L1 event_prize_score[event_id] 显式值（外部注入/旧口径兼容）；
      2. Σ 5123.value 绑定 mission 的 mission_with_user_info.type5_score
         （11988 → event 10016：value='11988'；多关活动如 10011
         value='11002,…,11010' 求和）。**只有任一绑定 mission 有正分**
         （= 玩家真打过该活动的积分关）才启用真实口径；
      3. 否则回 _EVENT_SCORE_OPEN（未玩过不锁死档位——活动面板既有兜底，
         不得回退）。
    getEventPrize/getEventAllPrize 的档位校验都走这里，不各自取分。"""
    sc = d.get("event_prize_score") or {}
    v = sc.get(str(event_id))
    if v is not None:
        try:
            return int(v)
        except (TypeError, ValueError):
            pass
    rows = {}
    for r in d.get("mission_with_user_info") or []:
        if isinstance(r, dict):
            rows[str(r.get("mission_id"))] = r
    total = 0
    played = False
    for mid in _event_mission_ids(event_id):
        r = rows.get(str(mid))
        if not r:
            continue
        s = max(0, _mi_int(r, "type5_score", 0))
        if s > 0:
            played = True
        total += s
    if played:
        return total
    return _EVENT_SCORE_OPEN


def _resolve_event_tier(tiers, value):
    """客户端领奖参数 → (阈值, prizeId) 或 None。

    RequestActivityGetPrize::.ctor（0x337018c 运行时 dump）body =
    {'event_id': int, 'prize_index': int}（键名 slot 0x7aba568 静态解析 =
    'prize_index'）；调用侧 GetPrize（0x3425824）先用该值对着
    has_get_prize 解析出的 int 列表做 Contains 判重 ⇒ 语义是 prizeId。
    为兼容未实测的序号口径，解析顺序：prizeId 精确匹配 → 0 基序号 →
    1 基序号（5123 的 prizeId 均 ≥4 位，与档序 0..12 无重叠）。"""
    if not tiers:
        return None
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    for s, p in tiers:
        if p == v:
            return (s, p)
    if 0 <= v < len(tiers):
        return tiers[v]
    if 1 <= v <= len(tiers):
        return tiers[v - 1]
    return None


@handler("Index/getEventPrize")
def get_event_prize(uid, req):
    """领单档活动奖励。body = {event_id, prize_index}（键名见
    _resolve_event_tier；'order' 别名兜底）。

    校验：event_id 存在于 5123；prize_index 解析到具体档；该档未领过
    （L1 event_prize_got[event_id] 列表，幂等拒绝重复领取）；累计分
    （_event_cum_score）达到该档阈值。通过后发 _prize_package(prizeId)
    并 _grant_package 落账，回 {'package': <Package>}（客户端
    RequestActivityGetPrize::SuccessJsonHandleData 0x3370458 先
    get_Item('package') 再 Package::GetPackage 0x2793904，slot 0x7ada120
    静态解析 = 'package'）。拒绝时回空 Package（不崩溃、不弹奖）。"""
    try:
        eid = int(req.get("event_id") or 0)
    except (TypeError, ValueError):
        eid = 0
    row = _event_row_by_id(eid)
    if row is None:
        state.log_note("Index/getEventPrize 未知 event_id=%s（不在 5123）" % eid)
        return {"package": _package()}
    tiers = _event_tiers(row.get("condition"))
    tier = _resolve_event_tier(tiers, req.get("prize_index",
                                              req.get("order")))
    if tier is None:
        state.log_note("Index/getEventPrize event_id=%s prize_index=%r 无法解析档位"
                       % (eid, req.get("prize_index", req.get("order"))))
        return {"package": _package()}
    threshold, prize_id = tier

    def apply(d):
        got = d.setdefault("event_prize_got", {})
        claimed = _int_list(got.get(str(eid)))
        if prize_id in claimed:
            return "dup"
        if _event_cum_score(d, eid) < threshold:
            return "score"
        pkg = _prize_package(prize_id)
        _grant_package(d, pkg)
        claimed.append(prize_id)
        got[str(eid)] = claimed
        return pkg

    res = state.mutate(apply, "Index/getEventPrize event_id=%s prize=%s"
                       % (eid, prize_id))
    if isinstance(res, dict):
        state.log_note("Index/getEventPrize event_id=%s prize=%s -> %s"
                       % (eid, prize_id, json.dumps(res, ensure_ascii=False)))
        return {"package": res}
    state.log_note("Index/getEventPrize event_id=%s prize=%s 拒绝(%s)"
                   % (eid, prize_id, res))
    return {"package": _package()}


@handler("Index/getEventAllPrize")
def get_event_all_prize(uid, req):
    """一键领全部可领档。body = {event_id}（RequestActivityGetAllPrize::
    .ctor 0x336fda0 运行时 dump：单键 'event_id'，slot 0x7a43568）。

    逐档按 getEventPrize 同口径校验（未领 + 累计分达标），逐档发
    _prize_package 并落账、合并；响应根就是合并后的 <Package>（客户端
    SuccessJsonHandleData 0x3370004 直接对根做 Package::GetPackage，
    不取键）。无可领档时回空 Package（形状合法）。"""
    try:
        eid = int(req.get("event_id") or 0)
    except (TypeError, ValueError):
        eid = 0
    row = _event_row_by_id(eid)
    if row is None:
        state.log_note("Index/getEventAllPrize 未知 event_id=%s（不在 5123）" % eid)
        return _package()
    tiers = _event_tiers(row.get("condition"))

    def apply(d):
        got = d.setdefault("event_prize_got", {})
        claimed = _int_list(got.get(str(eid)))
        score = _event_cum_score(d, eid)
        merged = _package()
        taken = []
        for threshold, prize_id in tiers:
            if prize_id in claimed or score < threshold:
                continue
            pkg = _prize_package(prize_id)
            _merge_package(merged, pkg)
            _grant_package(d, pkg)
            claimed.append(prize_id)
            taken.append(prize_id)
        if taken:
            got[str(eid)] = claimed
        return merged, taken

    merged, taken = state.mutate(apply, "Index/getEventAllPrize event_id=%s" % eid)
    state.log_note("Index/getEventAllPrize event_id=%s 领取 %s 档 -> %s"
                   % (eid, len(taken), json.dumps(merged, ensure_ascii=False)))
    return merged


@handler("Index/carnival")
def carnival(uid, req):
    """嘉年华活动（静态表 carnival_info，3 行：id 8/9/10）。

    banner 字段是 CDN 上的文件名（当前期 id=10 → 8f76e5f3db287dd0_draw_260206002.jpg，
    已放进 data/cdn/，走 /activity/ 路由）。键名同样多别名铺开。
    """
    rows = []
    try:
        for r in stc("carnival_info"):
            rows.append({k: r[k] for k in r})
    except Exception:
        rows = []
    try:
        import event_control
        rows = event_control.apply_carnival_rows(rows, now=state.now())
    except Exception:
        pass
    return {"carnival_info": rows, "carnival_list": rows, "list": rows}


@handler("Mission/drawEvent")
def mission_draw_event(uid, req):
    """任务活动抽奖。响应根是数组（RequestNormalEventDraw.SuccessJsonHandleData
    对根做 get_Item(int) 迭代，项键 = draw_event_id/draw_num/draw_endtime；
    回 dict 会让 LitJson 抛 "not a dictionary" 卡住请求线程）。"""
    return []


def _event_draw_groups(req):
    """Mission/eventDraw 请求里的 mission_group_id → [int,…]（保序去重）。

    实抓 body `{"mission_group_id":[]}`（requests.log:176463/176493）：
    空数组 = 客户端要当前活动/任务的 group 数据。若请求没给，就从当前
    部署任务（`Mission/combinationInfo` 写 _BATTLE.deploy_mission_id，
    startMission 写 mission_id）的 5016.mission_group_id 兜底。
    """
    raw = (req or {}).get("mission_group_id")
    if isinstance(raw, (list, tuple)):
        values = raw
    elif raw in (None, "", []):
        values = []
    else:
        values = [raw]
    groups = []
    for v in values:
        try:
            g = int(v)
        except (TypeError, ValueError):
            continue
        if g > 0 and g not in groups:
            groups.append(g)
    if not groups:
        mid = int(_BATTLE.get("deploy_mission_id")
                  or _BATTLE.get("mission_id") or 0)
        if mid:
            g = _mi_int(_mission_row(mid) or {}, "mission_group_id")
            if g > 0:
                groups.append(g)
    return groups


@handler("Mission/eventDraw")
def mission_event_draw(uid, req):
    """任务活动抽奖/重置计数（OPS 面板打开就会调；实抓 body
    {"mission_group_id":[]}，requests.log:176463/176493/166255）。

    客户端 `RequestDrawEvent::SuccessJsonHandleData`（0x2b0dccc，keyscan
    95059 复核）读**根级**键：
      · `draw_info`（数组）——元素只读 draw_event_id/draw_num/draw_endtime；
      · `mission_group_today_reset_num`（根级数组）——元素读
        mission_group_id/num；`mission_group_id` **不是** draw_info 元素字段；
      · `tomorrow_unix` / `after_days`（根级 int）；
      · `item_limit_with_user`（数组，元素 item_id/daily_get/quota/
        event_get/daily_clear_time）、`mission_entrance`（对象，值读
        mission_entrance_package_id/content/next_k）——都带 Contains 守卫，
        缺键不崩，最小 payload 可以不带。
    所有键都有 Contains 保护，但旧实现只回 `{"draw_info":[]}` 会丢
    `mission_group_today_reset_num` 的重置计数（ASSET_DIFF §4.3）。

    本实现：
      · `draw_info` 保持空数组（5016 的 draw_event_s_id 对 11913 等剧情点
        为 0；没有官方抽取数据，不伪造 draw_event_id）；
      · `mission_group_today_reset_num` 按当前任务/请求 group 给一行
        `{mission_group_id, num:0}`（契约要求至少一行）；
      · `tomorrow_unix` = 下一个北京零点，`after_days` = 0；
      · `item_limit_with_user` = []，`mission_entrance` = {}（空壳，值格式
        仍 unconfirmed，见 ASSET_DIFF §4.3/§9）。
    """
    groups = _event_draw_groups(req)
    now = state.now()
    return {
        "draw_info": [],
        "mission_group_today_reset_num": [
            {"mission_group_id": g, "num": 0} for g in groups],
        "tomorrow_unix": _bj_day_start(now) + 86400,
        "after_days": 0,
        "item_limit_with_user": [],
        "mission_entrance": {},
    }


# ================================================================ M17 基础体验
# 设置保存 / 看板娘配置 / 名片购买 / 基地管理写端点

@handler("Index/gameSetting")
def game_setting(uid, req):
    """设置保存。请求 {"settings":{...}}（实抓 887B，嵌套对象）；l1 的
    user_game_setting.settings 存 **JSON 串**（登录链上行的就是串）。

    响应必须明文 `[]`（PLAIN_ACK）：反汇编 ConfigData::
    RequestSetGameSettingHandler = WWW.text → ConnectionController::CheckONE
    → 成功回调并清空；`{"gfserver_unhandled":...}` 过不了 CheckONE →
    改任何设置都弹错（crashlog 16 次 JsonData not dictionary 同源）。"""
    st = req.get("settings")
    if isinstance(st, (dict, list)):
        st = json.dumps(st, ensure_ascii=False, separators=(",", ":"))
    if isinstance(st, str) and st:
        def apply(d):
            ug = d.setdefault("user_game_setting", {})
            ug["uid"] = str(state.ui(d).get("user_id") or ug.get("uid") or "")
            ug["settings"] = st
        state.mutate(apply, "Index/gameSetting len=%d" % len(st))
    return []


_ADJ_KEYS = ("index", "target_type", "target_id", "skin_id",
             "is_sexy", "mod", "background", "adjutant_skin")


@handler("Index/adjutant")
def adjutant_set(uid, req):
    """看板娘配置保存。请求 {"adjutant_multi": "single|i|t|id|skin|sexy|mod|"
    "bg|askin,...,combined|..."}（实抓；客户端进主界面就会全量上传）。
    落 l1.user_adjutant_multi（值全字符串）；响应明文 []。"""
    single, combined = [], []
    for part in str(req.get("adjutant_multi") or "").split(","):
        f = part.split("|")
        if len(f) != 9 or f[0] not in ("single", "combined"):
            continue
        row = dict(zip(_ADJ_KEYS, f[1:]))
        (combined if f[0] == "combined" else single).append(row)

    def apply(d):
        d["user_adjutant_multi"] = {"single": single, "combined": combined}

    if single or combined:
        state.mutate(apply, "Index/adjutant s=%d c=%d"
                     % (len(single), len(combined)))
    return []


@handler("Friend/cosmeticBuy")
def cosmetic_buy(uid, req):
    """名片/外观购买。请求 {"id":1142,"type":2}（实抓；反汇编
    RequestBuyFriendCosmetic::Request 只写 id/type 两键）。

    价格端被反作弊封死（FriendCosmetic::InitData/get_SaleWithGem 方法体
    密文，250 张编号 STC 也未定位到 friend_cosmetic 表），无法可靠扣费
    —— 先落购买记录并回 user_info（客户端 OnBuyFinished 只弹 MessageBox，
    数据走通用 L1 应用层），不盲扣避免错扣。"""
    cid = str(req.get("id") or 0)
    ptype = str(req.get("type") or 0)

    def apply(d):
        rec = d.setdefault("user_record", {})
        owned = [x for x in str(rec.get("cosmetic_ids") or "").split(",") if x]
        if cid not in owned:
            owned.append(cid)
        rec["cosmetic_ids"] = ",".join(owned)
        rec["cosmetic_buy_last"] = "%s|%s|%d" % (cid, ptype, state.now())

    state.mutate(apply, "Friend/cosmeticBuy id=%s type=%s" % (cid, ptype))
    d = state.load()
    return {"user_info": state.ui(d)}


@handler("Dorm/Medal")
def dorm_medal(uid, req):
    """勋章展示数据（实抓请求 {"uid":...}，玩家详情/基地管理勋章墙）。
    回 L1 勋章两块（medal_with_user_info + user_friend_info.medal）。"""
    d = l1()
    return {"medal_with_user_info": d.get("medal_with_user_info", []),
            "user_friend_info": d.get("user_friend_info", {})}


@handler("Dorm/share")
def dorm_plain_ack(uid, req):
    """基地写端点（分享）。客户端 fire-and-forget，明文 [] 即可。"""
    return []


@handler("Dorm/changeSkin")
def dorm_change_skin(uid, req):
    """人形换装（RequestChangeSkin → Dorm/changeSkin）。

    请求 {"gun_with_user_id": <string>, "skin_id": <int>}：
      · RequestChangeSkin::Request(0x27e851c-0x27e8648) 写两个键 ——
        槽 0x7a2a2a8='gun_with_user_id'（[this+0x38]，字符串）、
        槽 0x7b57c18='skin_id'（[this+0x40]，int）；
      · URL = RequestUrls 表 static+0x2d8 = 'Dorm/changeSkin'
        （tools/_simrecon_requrls_map.out:90）；
      · skin_id=0 = 脱下：GunStateController::ChangeGunSkinRequest
        (0x2ca3478-0x2ca34b4) 在 currentSelectSkinId<0 时写 0，否则写
        currentSkinInfo+0x14（5048 皮肤 id）。
    响应必须是明文 []：RequestChangeSkin::SuccessHandleData(0x27e8780) 取
    WWW.text → ConnectionController::CheckONE（校验解密结果=="[]"），
    Dorm/changeSkin 已在 gfserver.PLAIN_ACK_ROUTES。

    服务端必须把 gun_with_user_info[row].skin 落 L1：客户端换装是本地
    预览/显示，重登读 L1 的 gun.skin，不落库就回退（round1 group3 实机：
    点『幻影尖兵』预览生效但 L1 gun.skin 仍 5701）。未拥有的 skin id 拒绝
    落库（客户端只会列已拥有；默认装扮也在 skin_with_user_info 里）。
    """
    try:
        gun_key = str(req.get("gun_with_user_id") or "")
        skin_id = int(req.get("skin_id") or 0)
    except (TypeError, ValueError):
        return []
    if not gun_key:
        return []

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            return None
        if skin_id > 0:
            skins = d.get("skin_with_user_info")
            if not isinstance(skins, dict) or str(skin_id) not in skins:
                return None
        gun["skin"] = str(skin_id)
        return gun

    out = state.mutate(apply, "Dorm/changeSkin gun=%s skin=%d"
                       % (gun_key, skin_id))
    if out is None:
        state.log_note("Dorm/changeSkin 拒绝 gun=%s skin=%d（枪不存在或皮肤未拥有）"
                       % (gun_key, skin_id))
    return []


# 数据监测枢纽（情报中心房间）产量/上限口径——**等级相关，从玩家自己的
# outhouse_establish_info 行现算**（2026-10-12 复核反汇编，客户端同源）：
#   · Data::GetPrimaryDataCellRecoverySpeed/Max（0x21b9b80/0x21b9eac）读 type=501 行：
#     parameter_1 = 每周期产量「原始,纯净」，parameter_2 = 枢纽暂存上限「原始,纯净」
#     （stc furniture_establish_info：lv0 '10,0'/'90,0' … lv10 '50,20'/'450,180'）；
#   · Data::GetPrimaryDataCellStorageMax（0x21ba36c）读 type=503 行：
#     parameter_1 = 仓库上限「原始,纯净」（本档 '4000,1600'）。
# 下面两个常量只作「读不到行」时的兜底（本档 lv10 的值）。
DATA_CELL_RAW = (14, 50, 450, 4000)    # item_id, 每周期产量, 枢纽暂存上限, 仓库上限
DATA_CELL_PURE = (15, 20, 180, 1600)
# 周期 = ceil(datacell_change_unit_time × (100 - function skill 缩减)/100)：
#   · 基值 datacell_change_unit_time=28800 在 stc game_config_info（客户端
#     Data::DataCellChangeUnitTime 0x21b9a94 的公式，2026-10-12 复核）；
#   · 缩减来自账号的功能技能（客户端现算），服务端暂无可靠来源 → 兜底用本档实测的
#     8%（28800×0.92=26496 ≈ 7.36h，与房间面板文案一致）。功能技能变化时**需要**
#     在这里同步（TODO：把缩减来源做成可选配置，见文档第九轮补记）。
DATA_CELL_UNIT_BASE = 28800
DATA_CELL_REDUCTION_PCT = 8
# 派生兜底值（= ceil(28800×0.92) = 26496 = 7.36h）：读不到 stc 时用它。
DATA_CELL_UNIT_SEC = -(-DATA_CELL_UNIT_BASE * (100 - DATA_CELL_REDUCTION_PCT) // 100)


def _datacell_cfg(l1):
    """返回 ((item,per,cap,store)原始, (… )纯净, 周期秒)。行读不到/解析失败用常量兜底。"""
    raw = list(DATA_CELL_RAW)
    pure = list(DATA_CELL_PURE)
    for r in l1.get("outhouse_establish_info") or []:
        t = str(r.get("establish_type") or "")
        try:
            if t == "501":
                p1 = [int(x) for x in str(r.get("parameter_1") or "").split(",")]
                p2 = [int(x) for x in str(r.get("parameter_2") or "").split(",")]
                if len(p1) == 2 and p1[0] > 0:
                    raw[1], pure[1] = p1[0], p1[1]
                if len(p2) == 2 and p2[0] > 0:
                    raw[2], pure[2] = p2[0], p2[1]
            elif t == "503":
                p1 = [int(x) for x in str(r.get("parameter_1") or "").split(",")]
                if len(p1) == 2 and p1[0] > 0:
                    raw[3], pure[3] = p1[0], p1[1]
        except (TypeError, ValueError):
            continue
    base = DATA_CELL_UNIT_BASE
    try:
        for row in stc("game_config_info"):
            if str(row.get("parameter_name")) == "datacell_change_unit_time":
                base = int(row.get("parameter_value") or 0) or base
                break
    except (OSError, ValueError, AttributeError):
        pass
    unit = -(-base * (100 - DATA_CELL_REDUCTION_PCT) // 100)     # ceil
    return tuple(raw), tuple(pure), max(1, unit)


# 情报中心时钟镜像（G 组）：客户端画「数据监测枢纽」条的时钟是
# user_record.last_datacell_change_time（UserRecord::.ctor 0x3784b14 从该键写入
# UserRecord+0x44，实机 memread 实证 0x6AB8867A=1790477946）；服务端权威时钟是
# item14/15 的 last_recover_time。两者必须同刻，否则界面显示「即可收」不成立。
def _datacell_clock(d):
    """服务端权威时钟 = item14 的 last_recover_time（无该行回 None）。"""
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == "14":
            try:
                return int(it.get("last_recover_time") or 0)
            except (TypeError, ValueError):
                return None
    return None


def settle_datacell_now():
    """登录基准对齐（幂等，无差异不写盘）：把 user_record.last_datacell_change_time
    写成 item14 的 last_recover_time。缺少该键/为 0/陈旧都能被这一条纠正，
    用户首登就不会再看到假的 450/180。"""
    ts = _datacell_clock(l1())
    if ts is None or ts <= 0:
        return 0
    ur = l1().get("user_record") or {}
    if str(ur.get("last_datacell_change_time") or 0) == str(ts):
        return 0

    def apply(d):
        t2 = _datacell_clock(d)
        if t2 is None or t2 <= 0:
            return 0
        d.setdefault("user_record", {})["last_datacell_change_time"] = str(t2)
        return 1

    return state.mutate(apply, "settleDatacell: 情报中心时钟对齐 item14")


@handler("Dorm/get_data_cell")
def dorm_get_data_cell(uid, req):
    """收取数据监测枢纽产出的数据样本（情报中心房间「450/450、180/180」条）。

    响应键 = RequestDormGetDataCell.SuccessJsonHandleData（VA 0x2b0c338，反汇编实测）：
      base_cell / senior_cell         → 本次收取量（int）
      surplus_datacell.base / .senior → **枢纽缓冲的剩余量**（int，不是仓库总量）
    客户端拿到后自己建 Package/ItemPackage（item 14/15，数量=base_cell/senior_cell）
    作「获得」弹窗，并把 surplus 写进本地 DataCell 缓存（GameData+0xd8 的
    +0x48/+0x4c）——房间条 = min(缓存 + 产量×整周期, 暂存上限)。早期「响应必须是
    邮件奖励包行」的说法是误判，勿再按那个改。

    结算模型（与客户端同构，2026-10-12 复核 G-S6）：
      have = min(暂存上限, 缓冲 + 产量×floor((now-ts)/周期))；取走 min(have, 仓库余量)；
      缓冲 = have - 取走，并写回 L1 `surplus_datacell_info`（官方档同名字段；客户端
      登录初始化也会读它——实机侧待验，见文档）；时钟只在「整周期已折进缓冲」时推进
      base+cycles×周期（保留相位），仓库装不下时**不推进**、缓冲留在枢纽里。
      旧档/首见行（last_recover_time<=0）按枢纽已满处理（实机实证 450/180）。"""
    now = state.now()

    def apply(d):
        (iid_r, per_r, cap_r, store_r), (iid_p, per_p, cap_p, store_p), unit = \
            _datacell_cfg(d)
        buf = d.get("surplus_datacell_info")
        if not isinstance(buf, dict):
            buf = d["surplus_datacell_info"] = {
                "user_id": state.ui(d).get("id"), "base": 0, "senior": 0}
        elif str(buf.get("user_id") or "") != str(state.ui(d).get("id")):
            # 官方档残留的 user_id 与本地移植账号不同，顺手归一（客户端按账号读该块）
            buf["user_id"] = state.ui(d).get("id")
        items = d.setdefault("item_with_user_info", [])
        by_id = {str(it.get("item_id")): it for it in items}
        gain = {}
        surplus = {}
        for iid, per, cap, store, bkey in (
                (iid_r, per_r, cap_r, store_r, "base"),
                (iid_p, per_p, cap_p, store_p, "senior")):
            row = by_id.get(str(iid))
            if row is None:
                row = {"item_id": str(iid), "number": "0", "last_recover_time": "0"}
                items.append(row)
                by_id[str(iid)] = row
            try:
                base = int(row.get("last_recover_time") or 0)
            except (TypeError, ValueError):
                base = 0
            if base <= 0:
                cycles, have = 0, cap          # 旧档/首见：枢纽按满处理
            else:
                cycles = max(0, (now - base) // unit)
                try:
                    cached = int(buf.get(bkey) or 0)
                except (TypeError, ValueError):
                    cached = 0
                have = min(cap, cached + cycles * per)
            try:
                cur = int(row.get("number") or 0)
            except (TypeError, ValueError):
                cur = 0
            got = max(0, min(have, store - cur))
            if got > 0:
                row["number"] = str(cur + got)
                gain[str(iid)] = got
            left = have - got
            buf[bkey] = left
            if left > 0:
                surplus[str(iid)] = left
            # 时钟：把已折进缓冲的整周期记账掉（相位保留）——**必须推进**，否则
            # 客户端会用「缓冲 + 同一批周期」重复计算（刚收完条又满、可反复点）。
            # 旧档/首见行（base<=0）拿到货才起表，拿不到就保持 0（下次仍按满处理）。
            if base <= 0:
                if got > 0:
                    row["last_recover_time"] = str(now)
            else:
                row["last_recover_time"] = str(base + cycles * unit)
        # G 组（2026-10-14 实机探针定案）：把服务端权威时钟**镜像**进客户端真正
        # 读的那个字段 user_record.last_datacell_change_time（客户端画条用
        # UserRecord+0x44，登录时由 GameData::ReadUserInfo 从该键写入；服务端此前
        # 从不写它 → 客户端拿官方档陈旧值算出「条满 450/450」，而服务端按 item14/15
        # 的 last_recover_time 只肯给 50/20 —— 三组对照实验把因果钉死）。
        # 两条时钟必须同刻；item14 与 item15 的 last_recover_time 保持相等
        # （客户端只有一个时钟字段）。
        ts = _datacell_clock(d)
        if ts is not None and ts > 0:
            d.setdefault("user_record", {})["last_datacell_change_time"] = str(ts)
        # 注意：本端点收的是**数据样本**（item 14/15），不是电池，所以
        # 不记 battery_collect —— 电池收集在 Dorm/get_build_coin（item 506，
        # carnival_goto_page_info 的 battery_collect → Dorm-0 / bingo 的
        # get_build_coin「累计获得电池」）。2026-11-19 复核时从本函数移到那里。
        return gain, surplus

    gain, surplus = state.mutate(apply, "Dorm/get_data_cell 收取数据样本")
    d = state.load()
    if gain:
        state.log_note("Dorm/get_data_cell 收取 %s" % gain)
    # 响应键 = RequestDormGetDataCell.SuccessJsonHandleData（VA 0x2b0c338）实测：
    #   base_cell / senior_cell            → 本次收取量（int，进奖励弹窗）
    #   surplus_datacell.base / .senior    → **枢纽缓冲的剩余量**（int）
    # 注意 surplus 不是仓库总量：客户端把它存进本地 DataCell 缓存（GameData+0xd8
    # 的 +0x48/+0x4c），房间「450/450、180/180」条 = min(缓存 + 产量×周期, 上限)。
    # 回仓库总量会让条子永远满、可反复点（2026-10-12 实机复现）。仓库总量客户端
    # 自己按 base_cell 加到 item 14/15（UserInfo.get_primaryDataCell = GetItem(14)）。
    return {
        "base_cell": gain.get("14", 0),
        "senior_cell": gain.get("15", 0),
        "surplus_datacell": {"base": surplus.get("14", 0), "senior": surplus.get("15", 0)},
    }


@handler("Friend/mallByType9")
@handler("Friend/mall")
def friend_mall(uid, req):
    """友情商店（商城→友情商店）商品列表。

    响应键 = `mall_list`（反汇编 RequestGetFriendLimitGood::SuccessJsonHandleData
    读到 'mall_list' + 日志串「友情限时商店商品有{0}个」，2026-10-08）；逐项
    `new FriendMallGood(JsonData)`，键 = id/name/description/cost/quota/
    user_quota/daily_quota/user_daily_quota/quota_clear_time。

    商品目录原版是**服务端下发**的：STC 里没有对应表（`mall_info` 里 type=9 的
    311 行是 event_code=dailyGiftbag 的钻石礼包，不是友情商店），也没有抓包样本，
    所以先回空列表。空列表是合法响应（=「没有商品」）；**不能**回未注册兜底
    `{"gfserver_unhandled":…}`——那会让 FriendController.RequestFriendLimitGood
    空引用（crashlog 实证）。"""
    return {"mall_list": []}


@handler("Friend/buyMallByType9")
def friend_buy_mall_type9(uid, req):
    """友情商店购买（RequestBuyFriendMallGood → Friend/buyMallByType9）。

    信封：json（走 SuccessJsonHandleData 解析，**不是**明文 ack）。

    请求键：只有 `id`（int）。反汇编 RequestBuyFriendMallGood.Request
    VA=0x27e501c（symmap.tsv:23656-23657 新版 VA）：0x27e50c0 adrp 0x7b19000
    + 0x27e50c4 ldr x8,[x8,#0x470] → 'id' → 0x27e50d4
    JsonWriter::WritePropertyName('id') → 0x27e5108 Write(int) → 0x27e5124
    WriteObjectEnd；全函数只有这一个键，没有 num。

    响应键：只有 `package`。SuccessJsonHandleData VA=0x27e525c：0x27e52f4
    adrp 0x7ada000 + 0x27e52f8 ldr x8,[x8,#0x120] → 'package' → 0x27e5308
    JsonData::get_Item('package') → 0x27e536c Package::GetPackage(0x2793904)；
    其后 0x27e53d0 Data::SetFriendPoint(-price) 与 0x27e5414 / 0x27e545c 两处
    quota 递减（都在服务端成功后客户端本地执行）。

    本端点**不做真扣真发**：price 与 quota 都来自同一份商品目录，而目录端
    Friend/mallByType9（server/handlers.py:27645-27660）恒回
    {"mall_list": []}——`mall_info` 里 type=9 的 311 行是
    event_code=dailyGiftbag 的钻石礼包（server/data/stc/mall_info_full.json
    实测，非友情商店），也没有抓包样本。没有目录就没有 price 可扣
    （SetFriendPoint(-price)）、没有 item 可发，凭空定一个价格只会扣错友情点
    508。

    故按最小安全骨架回**结构合法的空 Package**（_package()，
    server/handlers.py:4830，与 14468/14475/14499 的 `{"package": _package()}`
    同口径）：客户端 Package::GetPackage 能正常解包、不抛
    "The JsonData instance has to be initialized first"，界面落到「购买失败」
    分支。响应键 `package` 已实证；值语义（买哪件、扣多少、减哪条 quota）
    因目录缺失**契约未实证，实机验证后再定形**——拿到 id→item/cost/quota
    的商品目录后再补 SetFriendPoint 扣费与 quota 递减。
    """
    gid = _fi_int(req.get("id"), 0)
    state.log_note("Friend/buyMallByType9 拒绝购买 id=%s"
                   "（无友情商店商品目录，回空 package）" % gid)
    return {"package": _package()}

