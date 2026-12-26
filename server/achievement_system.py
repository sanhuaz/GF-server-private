"""官方口径的成就数据层。

协议来源（不是猜的）：
  * 官方 Android 客户端 ``RequestUpdateAchievement.SuccessJsonHandleData``
    消费 ``Index/achievement`` 的响应；
  * 2026-12-20 从官方 PC 客户端运行内存中取到真实响应：
    根对象不是 ``achievement_list``，而是一条进度记录，含 ``id/user_id``、
    156 种条件计数与逗号分隔的 ``accomplish_achievement_ids``；
  * 该样本 accomplish 的 22 个 ID 与 ``计数>=target`` 的全部 5069 行完全一致。

状态写在 L1 顶层 ``achievement_progress``。它是独立记录，不往既有官方字段里
硬塞新语义；Index/index 多带这一键客户端会忽略。奖励发放标记写
``_achievement_meta.rewarded_ids``，保证删掉已领奖励邮件后也不会重复发。
"""
from __future__ import annotations

import copy
import state
from handlers_impl.common import _stc_zip_rows

PROGRESS_KEY = "achievement_progress"
META_KEY = "_achievement_meta"
# 同版本进度对象还保留 23 个已移出 5069 的字段。只保存字段名，不导入任何玩家数据。
_COMPAT_FIELDS = (
    "buy_assign_dye", "buy_commander_uniform", "buy_random_dye",
    "c_mission_win_all_kill", "chess_num_death", "chess_score", "coffeeshop_pv",
    "fairy_mind_update", "favor100_sangvis", "get_commander_uniform",
    "get_vehicle_component", "s_win_3_team", "s_win_4_team", "soul_bond_sangvis",
    "special_bonus", "squad_change_data_times", "squad_chip_retire_times",
    "squad_get_secret_data", "squad_get_type2_unit", "squad_get_type3_unit",
    "squad_train_time", "use_dye", "vehicle_dress",
)
# 5069 的 28 列。第 15..16 列是本地化 title/content code；其余奖励字段语义
# 由官方 1-1 后样本反证：第 8..10 列确认为 core/gem/gun_id（不是 gem_pay）。
C_ID, C_COND, C_TARGET = 0, 1, 2
C_USER_EXP, C_MP, C_AMMO, C_MRE, C_PART = 3, 4, 5, 6, 7
C_CORE, C_GEM, C_GUN_ID = 8, 9, 10
# 5069 常规道具在 11 列。48、55、69 的契约合计 4×2、1×1、3×1，
# 和新号第一次建造消耗 1 张契约后的背包一致。保留原 14 列额外道具。
C_ITEM_IDS, C_EXTRA_ITEMS = 11, 14
C_TITLE, C_CONTENT, C_ICON = 15, 16, 23


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError, OverflowError):
        return default


def _table():
    rows = _stc_zip_rows(5069)
    if not rows or any(len(r) != 28 for r in rows):
        raise ValueError("成就表 5069 不可用")
    return rows


_ENEMY_COUNTS = (None, {})


def _enemy_team_unit_count(team_id):
    """5003 初始编制。空点绝不能关联表内 team_id=0 的占位行。"""
    global _ENEMY_COUNTS
    if team_id <= 0:
        return 0
    rows = _stc_zip_rows(5003)
    source, counts = _ENEMY_COUNTS
    if rows is not source:  # 包更新时 _stc_zip_rows 按 mtime 换表
        counts = {}
        for r in rows:
            # enemy_team_id / number / batch。没有后续波次出场证据，不叠加重复编制。
            if len(r) >= 10 and r[1] > 0 and r[9] == 0:
                counts[r[1]] = counts.get(r[1], 0) + r[6]
        _ENEMY_COUNTS = rows, counts
    return counts.get(team_id, 1)


def _guns():
    rows = _stc_zip_rows(5005)
    if not rows:
        raise ValueError("人形表 5005 不可用")
    return {str(r[0]): {"type": r[9], "rank": r[10]} for r in rows}


def _blank_progress(uid):
    keys = {r[C_COND] for r in _table()}.union(_COMPAT_FIELDS)
    p = {k: ("" if k.startswith("c_") else "0") for k in sorted(keys)}
    p["id"] = str(436493 + (_int(uid) % 100000))
    p["user_id"] = str(uid)
    p["accomplish_achievement_ids"] = ""
    return p


def _ensure_progress(d, uid):
    """确保当前 L1 有该 UID 的进度对象；返回 (progress, created)。"""
    p = d.get(PROGRESS_KEY)
    defaults = _blank_progress(uid)
    created = False
    if not isinstance(p, dict) or not isinstance(p.get("accomplish_achievement_ids"), str):
        # 发布版禁止按 UID 或特定存档预设任何成就完成度。所有账号一视同仁：
        # 没有持久化进度就从零计数开始，由真实服务端事件/状态推导出来。
        p = d[PROGRESS_KEY] = defaults
        created = True
    else:
        # 兼容旧表缺少的字段，绝不覆盖已有进度。
        for k, default in defaults.items():
            if k not in p:
                p[k] = default
                created = True
    meta = d.setdefault(META_KEY, {})
    if not isinstance(meta.get("rewarded_ids"), list):
        meta["rewarded_ids"] = _ids(p)
        created = True
    return p, created


def _ids(p):
    return [x.strip() for x in str(p.get("accomplish_achievement_ids") or "").split(",")
            if x.strip()]


def snapshot_counters(d):
    """可由当前账号快照唯一推导的计数器（与 5069 条件同名）。

    官方样本校验：初始的 9 条人形行（同一 gun_id=9 两把）对应
    different_gun=8；其中手枪5把、冲锋枪2把、步枪1把，与官方进度完全一致。
    """
    out = {}
    guns = [g for g in (d.get("gun_with_user_info") or []) if isinstance(g, dict)]
    gi = _guns()
    by_gid = {}
    for g in guns:
        gid = str(g.get("gun_id") or "")
        if gid:
            by_gid[gid] = gi.get(gid) or {}
    out["different_gun"] = len(by_gid)
    type_count = {}
    ranks = []
    for gid, info in by_gid.items():
        typ = _int(info.get("type"))
        if typ:
            type_count[typ] = type_count.get(typ, 0) + 1
        ranks.append(_int(info.get("rank")))
    for typ in range(1, 7):
        out["different_type%d_gun" % typ] = type_count.get(typ, 0)
    # 5069 的 27..29 按文案区分首次获得的星级。
    for rank in (3, 4, 5):
        out["if_rank%d_gun" % rank] = 1 if rank in ranks else 0
    out["get_skill2"] = sum(1 for g in guns if _int(g.get("skill2")) > 0)
    # 客户端 favor 原始值 = 好感显示×10000；官方初始500000=50，未达成100。
    out["favor100_gun"] = sum(1 for g in guns if _int(g.get("favor")) >= 1000000)
    out["favor150_gun"] = sum(1 for g in guns if _int(g.get("favor")) >= 1500000)
    out["soul_bond_gun"] = sum(1 for g in guns if _int(g.get("soul_bond")) > 0)

    u = d.get("user_info") or {}
    for key in ("max_mp", "max_ammo", "max_mre", "max_part"):
        wallet = key[4:]
        out[key] = _int(u.get(wallet))
    out["maxdorm"] = len(d.get("dorm_build_coin") or {})
    uniforms = d.get("commander_uniform_info") or []
    out["get_uniform_num"] = len(uniforms) if isinstance(uniforms, (list, dict)) else 0
    classes = set()
    for row in (uniforms if isinstance(uniforms, list) else uniforms.values()):
        if isinstance(row, dict):
            uidv = str(row.get("commander_uniform_id") or "")
            if uidv:
                classes.add(uidv[:2])
    out["get_uniform_class_num"] = len(classes)
    for key, field in (("different_skin", "skin_with_user_info"),
                       ("different_fairy", "fairy_with_user_info"),
                       ("different_vehicle", "vehicle_with_user_info")):
        v = d.get(field)
        out[key] = len(v) if isinstance(v, (list, dict)) else 0
    eqs = d.get("equip_with_user_info") or []
    if isinstance(eqs, dict):
        eqs = list(eqs.values())
    # 184..186 分蓝、绿、金。_new_equip_row 只写 equip_id，星级取 5038 的第 3 列（零基）。
    rank_by_id = {_int(r[0]): _int(r[3]) for r in _stc_zip_rows(5038) if len(r) > 3} if eqs else {}
    equip_ranks = [_int(x.get("rank")) or rank_by_id.get(_int(x.get("equip_id")), 0)
                   for x in eqs if isinstance(x, dict)]
    for rank in (3, 4, 5):
        out["get_equip_rank%d" % rank] = equip_ranks.count(rank)
    return out


def _apply_increments(p, increments):
    changed = False
    for k, delta in (increments or {}).items():
        if not delta:
            continue
        old = _int(p.get(k))
        new = old + _int(delta)
        if new != old:
            p[k] = str(new)
            changed = True
    return changed


def _thresholds(p):
    done = []
    for r in _table():
        k, target = r[C_COND], _int(r[C_TARGET])
        if _int(p.get(k)) >= target:
            done.append(str(r[C_ID]))
    return done


def _new_mail(r, uid, now, nid):
    """按历史样本的成就邮件结构，数值全部来自 5069 行。"""
    return {
        "id": str(nid), "user_id": str(uid), "type": "2",
        "sub_id": str(r[C_ID]),
        "user_exp": str(_int(r[C_USER_EXP])),
        "mp": str(_int(r[C_MP])), "ammo": str(_int(r[C_AMMO])),
        "mre": str(_int(r[C_MRE])), "part": str(_int(r[C_PART])),
        "core": str(_int(r[C_CORE])), "gem": str(_int(r[C_GEM])),
        "gem_pay": "0",
        "gun_id": str(_int(r[C_GUN_ID])) if _int(r[C_GUN_ID]) else "0",
        "sangvis": "0", "fairy_ids": "",
        "item_ids": ",".join(str(r[i]) for i in (C_ITEM_IDS, C_EXTRA_ITEMS)
                             if r[i] and str(r[i]) != "0"),
        "equip_ids": "", "furniture": "", "gift": "", "coins": "",
        "skin": "0", "commander_uniform": "", "vehicle_component": "",
        "bp_pay": "0", "chip": "",
        "title": str(r[C_TITLE]), "content": str(r[C_CONTENT]),
        "code": "", "start_time": str(int(now)), "end_time": "2100000000",
        "if_read": "0", "if_received": "0", "remark": "", "if_locked": 0,
    }


def _sync(uid, trigger="", increments=None, save=True):
    """同步一次。返回 (progress, newly_completed_rows, saved)。"""
    with state._lock:  # 和 state.mutate 共用可重入锁，避免加载和保存间覆盖其他请求
        d = state.load()
        exp_fixed = False
        try:
            from handlers_impl.common import migrate_buggy_commander_experience
            exp_fixed = migrate_buggy_commander_experience(d)
        except Exception:
            state.log_note("commander exp migration failed")
        p, created = _ensure_progress(d, uid)
        meta = d.setdefault(META_KEY, {})
        changed = bool(created) or exp_fixed

        # 1) 事件增量（只在路由明确成功时由 after_request 传入）
        if _apply_increments(p, increments):
            changed = True

        # 2) 从持久状态派生的聚合值：只增不减（achievement progress 是历史最大值）
        for k, v in snapshot_counters(d).items():
            if v > _int(p.get(k)):
                p[k] = str(v)
                changed = True

        # 3) 历史通关场次：由 mission_with_user_info.win_counter 增量推导
        cur_wins = sum(max(0, _int(row.get("win_counter")))
                       for row in (d.get("mission_with_user_info") or [])
                       if isinstance(row, dict))
        seen_wins = _int(meta.get("mission_win_seen"))
        if "mission_win_seen" not in meta:
            # 已有官方进度账号迁移：把当前快照作为基线，不能再把历史胜利加一遍
            meta["mission_win_seen"] = cur_wins
            changed = True
        elif cur_wins > seen_wins:
            p["mission_win"] = str(_int(p.get("mission_win")) + cur_wins - seen_wins)
            meta["mission_win_seen"] = cur_wins
            changed = True
        elif cur_wins < seen_wins:
            # 新档/切号/结算重置：仅重置基线，不回退已完成计数
            meta["mission_win_seen"] = cur_wins
            changed = True

        # 3b) 任务行里可直接累计的勋章/最佳评级。官方进度记录也存在少量
        # 与导出存档不同的偏移（例如 medal1 官方2、导出任务行合计1），所以
        # 这里用「观察到的增量」加到持久进度，不能用当前合计覆盖历史值。
        # 迁移首轮只建立 seen 基线，绝不把存量进度再加一遍。
        missions = [r for r in (d.get("mission_with_user_info") or [])
                    if isinstance(r, dict)]
        played = [r for r in missions if _int(r.get("win_counter")) > 0]
        aggregates = {
            "mission_medal1": sum(_int(r.get("medal1")) for r in played),
            "mission_medal4": sum(_int(r.get("medal4")) for r in played),
            "mission_bestrank5": sum(
                1 for r in played if _int(r.get("bestrank")) >= 5),
        }
        seen_agg = meta.get("metric_seen")
        if not isinstance(seen_agg, dict):
            seen_agg = {}
            meta["metric_seen"] = seen_agg
            changed = True
        for key, cur in aggregates.items():
            if key not in seen_agg:
                seen_agg[key] = cur
                changed = True
            elif cur > _int(seen_agg.get(key)):
                p[key] = str(_int(p.get(key)) + cur - _int(seen_agg.get(key)))
                seen_agg[key] = cur
                changed = True
            elif cur < _int(seen_agg.get(key)):
                # 切档或任务重置：基线归零，历史成就计数不回退
                seen_agg[key] = cur
                changed = True

        # 4) 官方判定：所有目标达到阈值的定义即完成；完成 ID 累积不回退
        old_ids = _ids(p)
        old_set = set(old_ids)
        ordered = list(old_ids)
        added = []
        for rid in _thresholds(p):
            if rid not in old_set:
                ordered.append(rid)
                added.append(rid)
        if added:
            p["accomplish_achievement_ids"] = ",".join(ordered)
            changed = True

        # 5) 为每个「刚达到阈值且从未发过奖」的成就生成一封 type2 奖励邮件。
        #    已导入进度的既有完成项在 meta.rewarded_ids 中，绝不重复发。
        rewarded = meta.setdefault("rewarded_ids", [])
        rewarded_set = set(rewarded)
        reward_new = [rid for rid in ordered if rid not in rewarded_set]
        added_rows = []
        mails_added = []
        if added or reward_new:
            byid = {str(r[C_ID]): r for r in _table()}
            added_rows = [byid[rid] for rid in added]
        if reward_new:
            # lazy import：避免 handlers 包初始化与 achievement_system 循环
            from handlers_impl.common import mails_content, _save_mails
            mails = mails_content(for_update=True)
            maxid = 0
            present = set()
            for m in mails:
                maxid = max(maxid, _int(m.get("id")))
                if str(m.get("type")) == "2":
                    present.add(str(m.get("sub_id")))
            now = state.now()
            for rid in reward_new:
                if rid in present:  # 上次已写邮件但未落 rewarded 的崩溃恢复
                    rewarded.append(rid)
                    changed = True
                    continue
                r = byid.get(str(rid))
                if r is None:
                    rewarded.append(rid)
                    changed = True
                    continue
                maxid += 1
                mail = _new_mail(r, uid, now, maxid)
                mails.append(mail)
                mails_added.append(mail)
                rewarded.append(rid)
                changed = True
            if mails_added:
                _save_mails()

        if changed and save:
            state.save(d, "achievement sync %s %s%s" % (
                trigger, "+".join(added), " mails=%d" % len(mails_added) if mails_added else ""))
        return p, added_rows, bool(changed)


def sync(uid, trigger="", increments=None):
    """供业务 handler 调用：先记账再返回最新进度副本。"""
    p, added, _ = _sync(uid, trigger, increments)
    return copy.deepcopy(p)


def on_home(uid):
    """回主界面：强制结算待完成成就 -> 生成 type2 邮件。"""
    p, added, _ = _sync(uid, "Index/home")
    return p, added


def after_request(key, uid, req, resp):
    """统一请求后置钩子。只对明确的成功行为记增量，失败响应不记。

    这里覆盖的是当前服务端真正实现的玩法动作；静态聚合与历史最大值由
    snapshot_counters 负责。未实现玩法不会在这里凭空增加。
    """
    # 快速多造返回数组，失败槽位的 gun_id 为 0。
    if key == "Gun/developMultiGun" and isinstance(resp, list):
        n = sum(_int((r.get("gun_with_user_add") or {}).get("gun_id")) > 0
                for r in resp if isinstance(r, dict))
        if n:
            _sync(uid, key, {"develop_gun": n})
        return
    if not isinstance(resp, dict):
        return
    if (resp.get("result") is False or "_wish_error" in resp or "_combine_error" in resp
            or "__raw_text__" in resp or resp.get("status") in (0, "0")):
        return
    if key in ("Index/home", "Index/achievement", "Index/index"):
        return
    inc = {}
    if key == "Index/downloadSuccess":
        inc["download_success"] = 1
    if key in ("Automission/finishAutomission", "Automission/quickAutoMission",
               "Automission/quickAutomission"):
        n = _int(resp.get("success_number"))
        if n > 0:
            inc["auto_mission"] = n
    # 局内事件：这两类此前完全没接，导致新号即使真实打赢1-1也拿不到
    # 「消灭敌人/踩随机点」的早期成就与它们发放的人形。只在本次响应确实
    # 证实事件发生时记一次，失败/无事件响应不记。
    if key in ("Mission/battleFinish", "Mission/accountBattleFinish"):
        # 只读本次清敌前随响应暂存的属性，不信请求或整关结算的统计。
        delta = getattr(resp, "ach_enemy_die", 0)
        if delta:
            del resp.ach_enemy_die
            if "mission_lose_result" not in resp:
                inc["enemy_die"] = delta
    if key == "Mission/teamMove":
        # battle_settle 的随机地格分支在响应根上追加事件键：战斗随机点给
        # enemy_team_id，资源随机点给 mp/ammo/mre/part 之一；普通移动
        # 只有 ap/type5_score/spot_act_info（夜战另有 night_spots）。
        if any(k in resp for k in ("enemy_team_id", "mp", "ammo", "mre", "part")):
            inc["teammove_random"] = 1
    # 与任务账本一致，已扣费并开工就记数。官方首张建造单仍在计时，
    # 已达成 97 并领到 MP40。加速、领取或重试不应再记一次。
    if key == "Gun/developGun" and _int(resp.get("gun_id")) > 0:
        inc["develop_gun"] = 1
    elif key in ("Gun/developMultiGun", "Gun/developMulti", "Gun/wishGunDevelop"):
        rows = resp.get("develop_result" if key == "Gun/wishGunDevelop" else "gun_ids") or []
        n = sum(_int(r.get("id", r.get("gun_id")) if isinstance(r, dict) else r) > 0
                for r in rows)
        if n:
            inc["develop_gun"] = n
    # 装备制造：以领取响应中真实新增行为准（quick 同样不记，finish 才记）。
    if key in ("Equip/finishDevelop", "Equip/FinishDevelopEquip"):
        got = resp.get("equip_with_user_add_list") or []
        if isinstance(got, list) and got:
            inc["develop_equip"] = len(got)
    # 家具采购：响应 num 是本次成功完成抽数的数量；失败/余额不足不会返回它。
    if key in ("Dorm/gasha_draw", "Dorm/gashaDraw"):
        n = _int(resp.get("num"))
        if n > 0:
            inc["gasha_count"] = n
    # 其余能由快照/请求结果可靠归因的事件在下方逐类接入。没有可靠证据的
    # 条件不伪造增量；其进度保持，直到对应玩法接入或状态聚合可证明。
    # 即使本次没有显式事件增量，也要在成功操作后运行一次状态推导同步：
    # 领奖/建造等会改变库存，进而改变 different_gun 等快照计数；只在家
    # 首页同步会让中间状态滞后甚至漏掉连续的奖励→再达成链条。
    _sync(uid, key, inc)
